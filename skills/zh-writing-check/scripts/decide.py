#!/usr/bin/env python3
"""Editor step: Opus 5.5 reads each chunk, its English source, the glossary and ALL reviewers' issues (+ the
offline rule fixes) and decides which edits to keep. Then the script checks every edit mechanically.

Usage:
  python decide.py <check-out-dir> [--apply] [--target DIR] [--redecide] [--region R]

Without --apply: writes <dir>/decisions.json and a unified diff preview <dir>/changes.diff. Nothing is changed.
With --apply: reuses decisions.json if it exists (so you apply exactly what you saw; --redecide to ask again),
  backs up every file to <dir>/backup/ first, then writes the files.
--target DIR: apply to copies under DIR (same relative paths as the checked folder) instead of the originals.

An edit is applied only if
  - its old text occurs exactly once in the file (hard line breaks may differ),
  - it does not touch front matter, fenced code, image lines, HTML comments or reference-link lines,
  - every inline code / URL / link target / directive token inside it is kept unchanged and in order,
    and it adds none,
  - the numbers in it stay the same, it adds no line breaks, and it does not overlap another edit.
After all edits, the whole file's protected tokens must equal the original's, or the file is not written.
"""
import argparse
import collections
import concurrent.futures as cf
import difflib
import hashlib
import json
import pathlib
import re
import shutil
import sys
import unicodedata

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import common  # noqa: E402
from check import LEVELS  # noqa: E402
from mdmask import protected_spans, protected_tokens  # noqa: E402

EDITOR_PROMPT = """你是这份中文稿件的主编。几位审校（{names}）和一个离线规则检查（rules）对下面这段中文提了修改建议。
请逐条判断，只采纳真正让中文更清楚、更自然、更准确的修改；可以合并、改写建议，也可以加你自己发现的明显问题（少量）。

{level}

必须遵守：
- 术语表优先：术语表里规定的说法一律保留，违反术语表的要改回来。
- 有英文原文时，意思和原文保持一致，不增不减。
- 代码、命令、文件名、链接、URL、图片行、数字、指令语法（如 `::alert[...]{{...}}`、`:::expand{{...}}`）一律不动；
  old 里如果包含它们，new 里必须一字不差地保留。
- 拒绝：口味不同的改写、换近义词、为了“更文雅/更正式”的修改、把简单的话改复杂、把已经通顺的句子改成另一种通顺的说法。
- 格式约定：{space_rule}全角/半角标点按中文规范（中文里用全角标点）。格式类规则建议（rules）符合这些约定就采纳。
- 引用的原话（实测输出、日志、对话记录）只改错字，不润色。
- 保留原文标点样式（中文引号用“”，不要改成‘’），不要把段落改成列表，不要动 Markdown 格式。
- 只处理“审校建议”里涉及的地方和你发现的明显错误；如果给的是全文，其他审校批次的段落也会单独处理，同一处不要重复修改。
- old 必须是“中文文本”里逐字存在、且只出现一次的一段（8–120 字，换行可以照原样保留）；new 是替换后的文字。
  同一处只给一条修改，修改之间不要重叠。

只输出 JSON：{{"edits": [{{"old": "...", "new": "...", "from": "deepseek|qwen|opus|rules|editor（可以写多个，用逗号）", "why": "一句话"}}], "rejected": 被拒绝的建议条数}}
{glossary}{source}
# 中文文本{scope}
{zh}

# 审校建议（JSON）
{issues}
"""

FULL_FILE_CHARS = 16000
FORBIDDEN_KINDS = ("front-matter", "code-block", "image", "html-comment", "ref-link-def")


def validate(text, spans, old, new, taken):
    """Return (start, end, reason). reason is '' if the edit is safe."""
    if not old or old == new:
        return None, None, "empty or no change"
    hits = common.locate(old, text)
    if len(hits) != 1:
        return None, None, "old text not found" if not hits else f"old text occurs {len(hits)} times"
    s, e = hits[0]
    inner = []
    for ps, pe, kind in spans:
        if ps < e and s < pe:
            if any(k in kind for k in FORBIDDEN_KINDS):
                return s, e, f"touches {kind}"
            if ps < s or pe > e:
                return s, e, f"cuts through {kind}"
            inner.append(text[ps:pe])
    new_tokens = protected_tokens(new)
    if new_tokens != inner:
        # tokens may mask differently out of context: accept if every old token is kept in order and no new
        # code/URL/link/directive syntax appears
        pos = 0
        for t in inner:
            i = new.find(t, pos)
            if i < 0:
                return s, e, f"changes protected text {t[:40]!r}"
            pos = i + len(t)
        rest = new
        for t in inner:
            rest = rest.replace(t, "", 1)
        if re.search(r"`|\]\(|https?://|::|\{[^}]*=|<[A-Za-z/!]|!\[", rest):
            return s, e, "adds code / link / directive syntax"
    num = lambda x: collections.Counter(re.findall(r"\d+(?:[.,]\d+)*",  # noqa: E731
                                                   unicodedata.normalize("NFKC", re.sub(r"`[^`]*`", "", x))))
    if num(text[s:e]) != num(new):
        return s, e, "changes numbers"
    if new.count("\n") > text[s:e].count("\n"):
        return s, e, "adds line breaks"
    for ts, te in taken:
        if ts < e and s < te:
            return s, e, "overlaps another edit"
    return s, e, ""


def apply_edits(text, edits):
    spans = protected_spans(text)
    taken, ok = [], []
    for ed in edits:
        s, e, reason = validate(text, spans, ed.get("old", ""), ed.get("new", ""), taken)
        ed["status"] = "ok" if not reason else "skipped"
        if reason:
            ed["reason"] = reason
        else:
            taken.append((s, e)); ok.append((s, e, ed["new"])); ed["line"] = text.count("\n", 0, s) + 1
    new_text = text
    for s, e, rep in sorted(ok, reverse=True):
        new_text = new_text[:s] + rep + new_text[e:]
    if protected_tokens(new_text) != protected_tokens(text):  # belt and braces
        for ed in edits:
            if ed["status"] == "ok":
                ed["status"], ed["reason"] = "skipped", "file-level protected check failed"
        return text, edits
    return new_text, edits


def target_path(file, run_info, target):
    if not target:
        return pathlib.Path(file)
    f = pathlib.Path(file).resolve()
    for root in run_info["paths"]:
        try:
            return pathlib.Path(target).expanduser() / f.relative_to(pathlib.Path(root).resolve())
        except ValueError:
            continue
    return pathlib.Path(target).expanduser() / f.name


SPACE_RULES = {"require": "中文和英文、数字之间加一个空格（如“用 Agent 跑 10 轮”）。",
               "forbid": "中文和英文、数字之间不加空格。", "off": "中英文之间的空格保持原样。"}


def decide_chunk(rec, cis, text, en_text, glossary, level, region, space="require"):
    """One editor call for a group of chunks (a whole small file, or one chunk of a big file)."""
    cs, ce = rec["chunks"][cis[0]][0], rec["chunks"][cis[-1]][1]
    issues = {}
    for name, r in rec["reviews"].items():
        got = [{k: it.get(k) for k in ("quote", "fix", "type", "severity", "why")} for it in r["issues"]
               if it.get("chunk") in cis]
        if got:
            issues[name] = got
    rule_fixes = [{"quote": f["quote"], "fix": f["fix"], "type": f["name"], "why": f["msg"]}
                  for f in rec["rules"] if f.get("quote") and cs <= f["start"] < ce]
    if rule_fixes:
        issues["rules"] = rule_fixes
    if not issues:
        return cis, {"edits": [], "rejected": 0}, {"inputTokens": 0, "outputTokens": 0}, ""
    whole = cs == 0 and ce >= len(text)
    zh = text if whole else text[cs:ce]
    en = en_text if whole else common.en_for_chunk(en_text, text, (cs, ce, _section_idx(text, cs, ce)))
    prompt = EDITOR_PROMPT.format(space_rule=SPACE_RULES.get(space, ""),
                                  names=", ".join(n for n in issues if n != "rules"), level=LEVELS[level],
                                  glossary=f"\n# 术语表（优先级最高）\n{glossary}\n" if glossary else "",
                                  source=f"\n# 英文原文\n{en}\n" if en else "",
                                  zh=zh, scope="（全文）" if whole else "（文件中的一段）",
                                  issues=json.dumps(issues, ensure_ascii=False, indent=0))
    data, usage, err = common.converse(common.MODELS[common.EDITOR][0], prompt, region, max_tokens=16000)
    return cis, (data or {"edits": [], "rejected": 0}), usage, err


def _section_idx(text, cs, ce):
    return [i for i, (s, e) in enumerate(common.sections(text)) if cs <= s < ce] or [0]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("outdir")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--target", help="apply to copies under this folder")
    ap.add_argument("--redecide", action="store_true", help="ask the editor again even if decisions.json exists")
    ap.add_argument("--region")
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args(argv)
    out = pathlib.Path(a.outdir).expanduser()
    run_info = json.loads((out / "run.json").read_text(encoding="utf-8"))
    region = a.region or run_info.get("region", common.DEFAULT_REGION)
    glossary = common.read(run_info["glossary"]) if run_info.get("glossary") else ""
    records = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((out / "files").glob("*.json"))]
    dec_path = out / "decisions.json"

    if dec_path.exists() and not a.redecide:
        decisions = json.loads(dec_path.read_text(encoding="utf-8"))
        print(f"reusing {dec_path} (use --redecide to ask the editor again)")
    else:
        decisions = {"files": {}, "usage": {"inputTokens": 0, "outputTokens": 0}}
        jobs = []
        for rec in records:
            path = target_path(rec["file"], run_info, a.target)
            if not path.exists():
                continue
            text = common.read(path)
            if hashlib.sha256(text.encode()).hexdigest() != rec["sha256"]:
                print(f"warning: {path} differs from the checked text; re-run check.py for best results")
            en = common.read(rec["source"]) if rec.get("source") else ""
            n = len(rec["chunks"])
            groups = [list(range(n))] if len(text) <= FULL_FILE_CHARS else [[i] for i in range(n)]
            for cis in groups:
                jobs.append((rec, cis, text, en))
        with cf.ThreadPoolExecutor(a.workers) as ex:
            futs = [ex.submit(decide_chunk, rec, ci, text, en, glossary, run_info["level"], region,
                              run_info.get("space", "require"))
                    for rec, ci, text, en in jobs]
            for (rec, _, _, _), fut in zip(jobs, futs):
                cis, data, usage, err = fut.result()
                ci = cis[0]
                d = decisions["files"].setdefault(rec["file"], {"edits": [], "rejected": 0, "errors": []})
                for ed in data.get("edits", []):
                    if isinstance(ed, dict):
                        d["edits"].append({"old": str(ed.get("old", "")), "new": str(ed.get("new", "")),
                                           "from": ed.get("from", ""), "why": ed.get("why", ""), "chunk": ci})
                try:
                    d["rejected"] += int(data.get("rejected") or 0)
                except (TypeError, ValueError):
                    pass
                if err:
                    d["errors"].append(f"chunks {cis}: {err}")
                decisions["usage"]["inputTokens"] += usage["inputTokens"]
                decisions["usage"]["outputTokens"] += usage["outputTokens"]
        _, pin, pout = common.MODELS[common.EDITOR]
        decisions["usage"]["usd"] = common.cost(decisions["usage"], pin, pout)

    diff_parts, n_ok, n_skip = [], 0, 0
    backup = out / "backup"
    for rec in records:
        d = decisions["files"].get(rec["file"], {"edits": []})
        path = target_path(rec["file"], run_info, a.target)
        if not path.exists():
            print(f"{path}: missing, skipped"); continue
        text = common.read(path)
        if hashlib.sha256(text.encode()).hexdigest() != rec["sha256"]:
            print(f"note: {path} changed since the check; every edit is re-validated against the current text")
        new_text, edits = apply_edits(text, [dict(e) for e in d["edits"]])
        d["edits"] = edits
        ok = sum(e["status"] == "ok" for e in edits); n_ok += ok; n_skip += len(edits) - ok
        diff_parts.append("".join(difflib.unified_diff(text.splitlines(keepends=True), new_text.splitlines(keepends=True),
                                                       fromfile=f"a/{path}", tofile=f"b/{path}")))
        msg = f"{path}: {ok} edits ok, {len(edits) - ok} skipped, editor rejected {d.get('rejected', '?')}"
        if a.apply and ok:
            bpath = backup / re.sub(r"[^\w.-]+", "__", str(path.resolve()).lstrip("/"))
            bpath.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, bpath)
            path.write_text(new_text, encoding="utf-8")
            msg += f"  -> written (backup {bpath})"
        print(msg + (f"  errors: {d['errors']}" if d.get("errors") else ""))
    dec_path.write_text(json.dumps(decisions, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "changes.diff").write_text("\n".join(p for p in diff_parts if p), encoding="utf-8")
    u = decisions.get("usage", {})
    print(f"edits {'applied' if a.apply else 'ready'}: {n_ok}, skipped as unsafe/not found: {n_skip}; "
          f"editor cost ~${(u.get('usd') or 0):.3f}")
    print(f"preview: {out / 'changes.diff'}   decisions: {dec_path}")


if __name__ == "__main__":
    main()
