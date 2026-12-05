"""Shared bits: model registry + prices, Bedrock Converse with retries, chunking, quote matching."""
import json
import pathlib
import random
import re
import threading
import time

# name -> (model id, $ per 1M input tokens, $ per 1M output tokens). Prices are estimates for the
# cost line only; check https://aws.amazon.com/bedrock/pricing/ if they matter. Add more with
# --reviewers name=model-id (price then counts as unknown, shown as ?).
MODELS = {
    "deepseek": ("deepseek.v3.2", 0.62, 1.85),
    "qwen": ("qwen.qwen3-235b-a22b-2507-v1:0", 0.22, 0.88),
    "opus": ("jp.anthropic.claude-opus-5-5", 4.00, 20.00),
    # May be throttled by a daily quota - not in the default list, but usable by name:
    "kimi": ("moonshotai.kimi-k2.5", 0.60, 2.50),
    "glm": ("zai.glm-5", 0.60, 2.20),
}
DEFAULT_REVIEWERS = ["deepseek", "qwen", "opus"]
EDITOR = "opus"
DEFAULT_REGION = "ap-northeast-1"


def parse_reviewers(spec):
    out = {}
    for item in [x.strip() for x in (spec or ",".join(DEFAULT_REVIEWERS)).split(",") if x.strip()]:
        if "=" in item:
            name, mid = item.split("=", 1)
            out[name] = (mid, None, None)
        elif item in MODELS:
            out[item] = MODELS[item]
        else:
            raise SystemExit(f"unknown reviewer {item!r}; known: {', '.join(MODELS)} (or name=model-id)")
    return out


def est_tokens(text):
    """Rough token count: ~1 per CJK char, ~1 per 3.5 other chars."""
    cjk = len(re.findall(r"[一-鿿㐀-䶿　-〿＀-￯]", text))
    return int(cjk + (len(text) - cjk) / 3.5) + 1


def cost(usage, price_in, price_out):
    if price_in is None:
        return None
    return usage.get("inputTokens", 0) / 1e6 * price_in + usage.get("outputTokens", 0) / 1e6 * price_out


# ---------------------------------------------------------------- Bedrock

_clients, _lock = {}, threading.Lock()


def client(region):
    import boto3
    from botocore.config import Config
    with _lock:
        if region not in _clients:
            _clients[region] = boto3.client("bedrock-runtime", region_name=region,
                                            config=Config(read_timeout=600, connect_timeout=20,
                                                          retries={"max_attempts": 2, "mode": "standard"}))
        return _clients[region]


_RETRY = re.compile(r"Throttl|TooManyRequests|ServiceUnavailable|ModelNotReady|InternalServer|timed out|"
                    r"Read timeout|Connection|503|500|429", re.I)
_QUOTA = re.compile(r"per day|daily|quota", re.I)


def converse(model_id, prompt, region=DEFAULT_REGION, max_tokens=8000, attempts=7, want_json=True):
    """One user-turn call. Returns (parsed_json_or_text, usage, error). Never logs credentials."""
    usage_total = {"inputTokens": 0, "outputTokens": 0}
    err = ""
    for attempt in range(attempts):
        try:
            r = client(region).converse(modelId=model_id,
                                        messages=[{"role": "user", "content": [{"text": prompt}]}],
                                        inferenceConfig={"maxTokens": max_tokens})
            u = r.get("usage", {})
            usage_total["inputTokens"] += u.get("inputTokens", 0)
            usage_total["outputTokens"] += u.get("outputTokens", 0)
            text = "".join(b.get("text", "") for b in r["output"]["message"]["content"] if "text" in b)
            if not want_json:
                return text, usage_total, ""
            data = parse_json(text)
            if data is not None:
                return data, usage_total, ""
            err = "reply was not JSON: " + text[:200]
            prompt = prompt + "\n\n（上一次回复不是合法 JSON。这次只输出 JSON，不要别的文字。）"
        except Exception as e:  # noqa: BLE001 - boto errors vary; message never contains credentials
            err = f"{type(e).__name__}: {e}"[:300]
            if _QUOTA.search(err) and attempt >= 1:
                break  # daily quota: waiting minutes will not help
            if not _RETRY.search(err) and re.search(r"ValidationException|AccessDenied|ResourceNotFound|UnrecognizedClient", err):
                break  # will not succeed on retry (bad input, no access, model not enabled)
            time.sleep(min(90, 4 * 2 ** attempt) * (0.7 + 0.6 * random.random()))
    return None, usage_total, err


def parse_json(text):
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    s, e = text.find("{"), text.rfind("}")
    if s < 0 or e <= s:
        return None
    try:
        return json.loads(text[s:e + 1])
    except json.JSONDecodeError:
        try:  # common slip: trailing commas
            return json.loads(re.sub(r",\s*([}\]])", r"\1", text[s:e + 1]))
        except json.JSONDecodeError:
            return None


# ---------------------------------------------------------------- chunking

_HEADING = re.compile(r"^#{1,6}\s")
_FENCE = re.compile(r"^[ \t]*(```|~~~)")


def sections(text):
    """(start, end) of heading sections, never splitting a fenced block. Front matter joins section 0."""
    starts, pos, in_fence = [0], 0, False
    for line in text.splitlines(keepends=True):
        if _FENCE.match(line):
            in_fence = not in_fence
        elif not in_fence and _HEADING.match(line) and pos > 0:
            starts.append(pos)
        pos += len(line)
    starts = sorted(set(starts))
    return [(s, e) for s, e in zip(starts, starts[1:] + [len(text)]) if e > s]


def _split_big(text, s, e, max_chars):
    """Split one oversize section at blank lines outside fences."""
    cuts, pos, in_fence = [s], s, False
    for line in text[s:e].splitlines(keepends=True):
        if _FENCE.match(line):
            in_fence = not in_fence
        pos += len(line)
        if not in_fence and not line.strip() and pos - cuts[-1] >= max_chars * 0.6:
            cuts.append(pos)
    if cuts[-1] != e:
        cuts.append(e)
    return list(zip(cuts, cuts[1:]))


def chunks(text, max_chars=6000):
    """Group heading sections into chunks of <= max_chars. Returns list of (start, end, [section idx])."""
    secs = sections(text)
    out, cur = [], None
    for i, (s, e) in enumerate(secs):
        if e - s > max_chars:
            if cur:
                out.append(cur)
                cur = None
            for a, b in _split_big(text, s, e, max_chars):
                out.append((a, b, [i]))
            continue
        if cur and e - cur[0] <= max_chars:
            cur = (cur[0], e, cur[2] + [i])
        else:
            if cur:
                out.append(cur)
            cur = (s, e, [i])
    if cur:
        out.append(cur)
    return out


def en_for_chunk(en, zh_text, zh_chunk, max_en=24000):
    """The part of the English source that matches a zh chunk."""
    if not en:
        return ""
    en_secs, zh_secs = sections(en), sections(zh_text)
    if len(en_secs) == len(zh_secs):
        idx = zh_chunk[2]
        return en[en_secs[idx[0]][0]:en_secs[idx[-1]][1]]
    if len(en) <= max_en:
        return en
    a = zh_chunk[0] / max(1, len(zh_text))
    b = zh_chunk[1] / max(1, len(zh_text))
    s = max(0, int((a - 0.1) * len(en)))
    e = min(len(en), int((b + 0.1) * len(en)))
    return en[s:e]


# ---------------------------------------------------------------- quotes

def locate(quote, text):
    """Find quote in text. Exact first; then tolerant of hard line breaks / indentation the model dropped.
    Returns list of (start, end) matches in text."""
    if not quote:
        return []
    hits = [m.start() for m in re.finditer(re.escape(quote), text)]
    if hits:
        return [(h, h + len(quote)) for h in hits]
    q = re.sub(r"\s*\n\s*", "", quote)
    if len(q) < 4:
        return []
    pattern = r"(?:\s*\n[ \t]*)?".join(re.escape(c) for c in q)
    return [(m.start(), m.end()) for m in re.finditer(pattern, text)]


def read(path):
    return pathlib.Path(path).read_text(encoding="utf-8")
