#!/usr/bin/env python3
"""Turn a Workshop Studio content folder into a step plan (plan.json) for a participant dry run.

    python3 walk.py <workshop-root-or-content-dir> --locale zh --out plan.json [--chapters 05-setup,10-first-evolution]

Layout read: content/<chapter>/[<sub>/]index.<lang>.md with front matter `title` and `weight`.
Menu order = sort by (chapter weight, sub-page weight), parents before children.

Per page: title, Goal, Estimated time, cost alerts, Check-your-understanding questions, and numbered steps.
Per step: prose, Expected result text (plus ```text blocks that follow it), and the fenced code blocks, each
classified as one of:
  instance     run it in the participant shell
  repo         run it in the workshop repo checkout (e.g. `bash tools/package.sh`)
  server       long-running server: start in background, wait for the port, stop later
  port-forward laptop-side Session Manager port forward -> local equivalent: open the local port
  open-shell   laptop-side `aws ssm start-session` -> local equivalent: a fresh login shell
  session      only `sudo su - ec2-user` style lines -> the runner already is the participant user
  laptop-aws   laptop-side AWS CLI on the stack/bucket (create-stack, s3 cp, describe-stacks) -> MANUAL
  destructive  deletes cloud resources or files outside the lab -> never run without --allow-destructive
  browser      the page says open http://127.0.0.1:<port> -> screenshot it (add `clicks` for tabs)
  display      not a command (python/yaml/text excerpt, expected output)
Only stdlib is used.
"""
import argparse, json, re, sys
from pathlib import Path

L10N = {
    "goal": [r"\*\*Goal:?\*\*:?", r"\*\*目标[：:]?\*\*[：:]?"],
    "time": [r"\*\*Estimated time:?\*\*:?", r"\*\*预计时间[：:]?\*\*[：:]?"],
    "expected": [r"\*\*Expected result:?\*\*:?", r"\*\*预期结果[：:]?\*\*[：:]?"],
    "check": [r"^##\s+Check your understanding", r"^##\s+检查你的理解"],
}
SHELL_LANGS = {"bash", "sh", "shell", "zsh", "console"}
NEW_SHELL = re.compile(r"(再开一个\s*shell|打开(实验机的\s*)?shell|另开一个\s*shell|open (a|another|a second|a new) (shell|terminal session)|"
                       r"second shell|new shell)", re.I)
SESSION_LINE = re.compile(r"^\s*(sudo\s+su\s+-\s*\S*|sudo\s+-i\s*(-u\s*\S+)?|sudo\s+su\s*)\s*$")
BEDROCK = re.compile(r"run_bedrock\.py|oe_bedrock|bedrock-runtime|aws\s+bedrock|\.converse\(|invoke_model")
SERVER = re.compile(r"(--port[ =]\d+|uvicorn\b|flask\s+run|http\.server|streamlit\s+run|gradio|npm\s+(run\s+)?(dev|start)|visualizer\.py)")
DESTRUCTIVE = re.compile(r"(delete-stack|terminate-instances|delete-bucket|\bs3\s+(rm|rb)\b|\bdnf\s+remove\b|drop\s+table|"
                         r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*\s+(\S*[/~*]|\.\.))")
PLACEHOLDER = re.compile(r"<([a-zA-Z][\w -]{1,30})>")
MONEY = re.compile(r"(约|about|around|~|≈)?\s*\*{0,2}\$\s?(\d+(?:\.\d+)?)(?:\s?[–-]\s?\$?(\d+(?:\.\d+)?))?")


def any_match(key, text):
    return any(re.search(p, text) for p in L10N[key])


def strip_marker(key, text):
    for p in L10N[key]:
        text = re.sub(p, "", text)
    return text.strip()


def front_matter(src):
    meta, body = {}, src
    m = re.match(r"^---\n(.*?)\n---\n?", src, re.S)
    if m:
        body = src[m.end():]
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip().strip('"\'')
    return meta, body


def weight(meta):
    try:
        return float(meta.get("weight", 1e9))
    except ValueError:
        return 1e9


def pages_in_order(content, locale):
    """Depth-first, by weight, parents first."""
    out = []

    def walk(d, wpath):
        f = d / f"index.{locale}.md"
        if f.is_file() and d != content:
            meta, body = front_matter(f.read_text(encoding="utf-8"))
            out.append((d.relative_to(content).as_posix(), meta, body, wpath))
        kids = []
        for c in d.iterdir():
            if c.is_dir() and (c / f"index.{locale}.md").is_file():
                meta, _ = front_matter((c / f"index.{locale}.md").read_text(encoding="utf-8"))
                kids.append((weight(meta), c.name, c))
        for w, _, c in sorted(kids):
            walk(c, wpath + [w])

    walk(content, [])
    return out


def money(text):
    """All dollar amounts (range -> upper bound) and the 'approximate' ones in order."""
    amounts, approx = [], []
    for m in MONEY.finditer(text):
        v = float(m.group(3) or m.group(2))
        amounts.append(v)
        if m.group(1):
            approx.append(v)
    return amounts, approx


def classify(lang, code):
    """Return (kind, reason, extra) for one fenced block."""
    extra = {}
    if lang not in SHELL_LANGS:
        return ("display", f"```{lang or '(no language)'} block is an excerpt, not a command", extra)
    lines = code.splitlines()
    kept = [l for l in lines if not SESSION_LINE.match(l)]
    dropped = [l for l in lines if SESSION_LINE.match(l)]
    if dropped:
        extra["dropped_lines"] = dropped
    body = "\n".join(kept).strip()
    ph = sorted(set(PLACEHOLDER.findall(body)))
    if ph:
        extra["placeholders"] = ph
    if BEDROCK.search(body):
        extra["bedrock"] = True
    if not body:
        return ("session", "only switches user; the runner already is the participant user", extra)
    if "AWS-StartPortForwardingSession" in body:
        m = re.search(r'localPortNumber"?\s*:\s*\[?"?(\d+)', body)
        r = re.search(r'portNumber"?\s*:\s*\[?"?(\d+)', body)
        extra["local_port"] = int(m.group(1)) if m else None
        extra["remote_port"] = int(r.group(1)) if r else extra["local_port"]
        return ("port-forward", "laptop-side port forward; local target: the server already listens on this box", extra)
    if re.search(r"\baws\s+ssm\s+start-session\b", body):
        return ("open-shell", "laptop-side Session Manager shell; local target: start a fresh login shell", extra)
    if DESTRUCTIVE.search(body):
        return ("destructive", "deletes resources or files outside the lab folder", extra)
    if re.search(r"\baws\s+(cloudformation|s3|ec2|iam)\b", body):
        return ("laptop-aws", "laptop-side AWS CLI on the stack or bucket; needs real infra", extra)
    if re.search(r"(^|\s)(bash\s+)?tools/|static/infra/", body):
        return ("repo", "runs in the workshop repo checkout (laptop side)", extra)
    for i, l in enumerate(kept):
        if SERVER.search(l) and not l.strip().startswith(("pkill", "kill", "#", "curl")):
            m = re.search(r"--port[ =](\d+)", l)
            extra["port"] = int(m.group(1)) if m else 8080
            extra["server_line"] = l.strip()
            return ("server", "long-running server: start in background, check the port, stop at the end", extra)
    return ("instance", "runs in the participant shell", extra)


def parse_page(rel, meta, body, wpath, locale):
    page = {"id": rel, "path": rel, "title": meta.get("title", rel), "weight_path": wpath, "chapter": rel.split("/")[0],
            "goal": "", "est_text": "", "est_minutes": None, "cost_alerts": [], "alerts": [], "checks": [],
            "images": [], "steps": []}
    lines = body.splitlines()
    step = None
    section = ""
    in_check = False
    expand = []          # stack of expand headers
    pending = []         # prose since the last step (for new-shell detection and context)
    collecting_expected = False
    i = 0

    def new_step(label, text):
        nonlocal step
        step = {"id": f"{rel}#{len(page['steps']) + 1}", "label": label, "section": section, "text": text.strip(),
                "context": " ".join(x.strip() for x in pending)[-600:], "expected": "", "expected_blocks": [],
                "blocks": [], "optional": bool(expand), "expand": expand[-1] if expand else "", "new_shell": False}
        if NEW_SHELL.search(step["text"] + " " + step["context"]):
            step["new_shell"] = True
        page["steps"].append(step)
        pending.clear()

    while i < len(lines):
        line = lines[i]
        s = line.strip()
        # fenced code
        fm = re.match(r"^(\s*)(```+|~~~+)\s*([\w+-]*)", line)
        if fm:
            indent, fence, lang = len(fm.group(1)), fm.group(2), fm.group(3).lower()
            code = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith(fence):
                code.append(lines[i][indent:] if lines[i][:indent].strip() == "" else lines[i].lstrip())
                i += 1
            i += 1
            code = "\n".join(code).rstrip()
            if step is None:
                new_step("intro", "(commands before the first numbered step)")
            if collecting_expected and lang not in SHELL_LANGS:
                step["expected_blocks"].append({"lang": lang, "code": code})
                continue
            kind, reason, extra = classify(lang, code)
            blk = {"id": f"{step['id']}.b{len(step['blocks']) + 1}", "lang": lang, "code": code, "kind": kind,
                   "reason": reason, "optional": bool(expand), "expand": expand[-1] if expand else ""}
            blk.update(extra)
            step["blocks"].append(blk)
            continue
        # expand blocks
        em = re.match(r'^:::\s*expand\{header="([^"]*)"', s)
        if em:
            expand.append(em.group(1))
            pending.append(f"[expand: {em.group(1)}]")
            if step is not None:
                new_step("expand", f"[optional: {em.group(1)}]")
            collecting_expected = False
            i += 1
            continue
        # alerts
        am = re.match(r'^::alert\[(.*)\]\{(.*)\}\s*$', s)
        bm = re.match(r'^:::\s*alert\{(.*)\}', s)
        if am or bm:
            if am:
                text, attrs = am.group(1), am.group(2)
            else:
                attrs, buf = bm.group(1), []
                i += 1
                while i < len(lines) and lines[i].strip() != ":::":
                    buf.append(lines[i].strip()); i += 1
                text = " ".join(buf)
            typ = (re.search(r'type="(\w+)"', attrs) or [None, "info"])[1]
            hdr = (re.search(r'header="([^"]*)"', attrs) or [None, ""])[1]
            a = {"type": typ, "header": hdr, "text": text}
            page["alerts"].append(a)
            if "$" in text:
                a["amounts"], a["approx"] = money(text)
                if typ == "warning" or re.search(r"费用|cost", hdr, re.I):
                    page["cost_alerts"].append(a)
            i += 1
            continue
        if s == ":::":
            if expand:
                expand.pop()
                pending.append("[end expand]")
                if step is not None and step["optional"]:
                    step = None  # text after an expand belongs to a new (non-optional) context
                    collecting_expected = False
            i += 1
            continue
        # headings
        hm = re.match(r"^(#{2,4})\s+(.*)", s)
        if hm:
            section = hm.group(2)
            in_check = any_match("check", s)
            collecting_expected = False
            step = None if not expand else step
            i += 1
            continue
        if in_check:
            qm = re.match(r"^[-*]\s+(.*)", s)
            if qm:
                page["checks"].append(qm.group(1))
            i += 1
            continue
        if any_match("goal", s):
            page["goal"] = strip_marker("goal", s); i += 1; continue
        if any_match("time", s):
            page["est_text"] = strip_marker("time", s)
            mm = re.search(r"(\d+)\s*(分钟|min)", page["est_text"])
            hh = re.search(r"(\d+(?:\.\d+)?)\s*(小时|hour)", page["est_text"])
            page["est_minutes"] = int(mm.group(1)) if mm else (float(hh.group(1)) * 60 if hh else None)
            i += 1; continue
        if s.startswith("[![") or s.startswith("!["):
            for alt, src in re.findall(r"!\[([^\]]*)\]\(([^)]+)\)", s):
                page["images"].append({"alt": alt, "src": src, "step": step["id"] if step else None})
            i += 1; continue
        if any_match("expected", s):
            if step is None:
                new_step("expected", "")
            step["expected"] = (step["expected"] + " " + strip_marker("expected", s)).strip()
            collecting_expected = True
            i += 1; continue
        nm = re.match(r"^\s{0,3}(\d+)\.\s+(.*)", line)
        if nm:
            new_step(nm.group(1), nm.group(2))
            collecting_expected = False
            i += 1; continue
        if s:
            if collecting_expected and step is not None:
                step["expected"] += " " + s
            elif step is not None:
                step["text"] += "\n" + s
                if NEW_SHELL.search(s):
                    step["new_shell"] = True
            else:
                pending.append(s)
        i += 1

    # budget estimate per Bedrock block: k-th approximate amount, else the largest amount on the page
    approx = [v for a in page["cost_alerts"] for v in a.get("approx", [])]
    allamt = [v for a in page["cost_alerts"] for v in a.get("amounts", [])]
    k = 0
    for st in page["steps"]:
        for b in st["blocks"]:
            if b.get("bedrock"):
                b["est_cost"] = approx[k] if k < len(approx) else (max(allamt) if allamt else None)
                k += 1
    # browser actions: a step that tells the participant to open a local URL gets a `browser` block
    for st in page["steps"]:
        m = re.search(r"https?://(127\.0\.0\.1|localhost):(\d+)[\w/.?=&%#-]*", st["text"] + " " + st["expected"])
        if m and not any(b["kind"] in ("server", "port-forward") for b in st["blocks"]):
            url = m.group(0).rstrip("`）),。.")
            st["blocks"].append({"id": f"{st['id']}.b{len(st['blocks']) + 1}", "lang": "", "code": url, "kind": "browser",
                                 "reason": "open the page in a browser and screenshot it", "url": url,
                                 "port": int(m.group(2)), "clicks": "", "optional": st["optional"], "expand": st["expand"]})
    # drop empty prose-only steps
    page["steps"] = [s for s in page["steps"] if s["blocks"] or s["expected"] or s["text"]]
    return page


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("root", help="workshop repo root (with content/) or the content dir")
    ap.add_argument("--locale", default="en", help="en or zh (file suffix index.<locale>.md)")
    ap.add_argument("--chapters", default="", help="comma list of chapter folder names (default: all)")
    ap.add_argument("--out", default="plan.json")
    a = ap.parse_args()
    root = Path(a.root).expanduser().resolve()
    content = root / "content" if (root / "content").is_dir() else root
    chapters = [c for c in a.chapters.split(",") if c]
    pages = []
    for rel, meta, body, wpath in pages_in_order(content, a.locale):
        if chapters and rel.split("/")[0] not in chapters:
            continue
        pages.append(parse_page(rel, meta, body, wpath, a.locale))
    plan = {"workshop_root": str(root), "content": str(content), "locale": a.locale, "chapters": chapters, "pages": pages}
    Path(a.out).write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    kinds = {}
    for p in pages:
        for s in p["steps"]:
            for b in s["blocks"]:
                kinds[b["kind"]] = kinds.get(b["kind"], 0) + 1
    est = sum(p["est_minutes"] or 0 for p in pages)
    cost = sum(b.get("est_cost") or 0 for p in pages for s in p["steps"] for b in s["blocks"])
    print(f"{len(pages)} pages, {sum(len(p['steps']) for p in pages)} steps, blocks {kinds}, "
          f"estimated {est:g} min, Bedrock estimate ${cost:.2f} -> {a.out}")
    for p in pages:
        print(f"  {p['path']:<55} {p['est_text'] or '-':>8}  steps {len(p['steps']):>2}  "
              + " ".join(f"{b['kind']}{'$' if b.get('bedrock') else ''}{'?' if b['optional'] else ''}"
                         for s in p["steps"] for b in s["blocks"]))


if __name__ == "__main__":
    sys.exit(main())
