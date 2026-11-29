#!/usr/bin/env python3
"""Cheap, offline checks for Chinese prose. No model, no network, no cost.

Usage:
  python rules.py <file-or-folder>... [--glossary FILE] [--level plain|technical|formal]
                  [--max-len N] [--space require|forbid|off] [--disable RULE,...]
                  [--max-per-rule N] [--json OUT.json]

Rules (ids for --disable):
  space        中英文 / 数字之间缺空格（--space require，默认）或多了空格（--space forbid）
  punct        中文里用了半角标点 , ; : ! ? ( ) " ... ，或英文里用了全角标点
  fullwidth    全角字母数字、全角空格
  dup-punct    重复标点：，， 。。 、、
  de           一个分句里有 3 个以上“的”（的字堆叠）
  long         句子超过 N 字（plain 70 / technical 90 / formal 110）
  glossary     术语表里的禁用说法
  repeat       重复词：的的、了了、进行进行、the the
  translationese 常见翻译腔信号（进行+动词、被……所、作为一个、对于……来说、我们将 ……），只是提示

Code blocks, inline code, URLs, link targets, image lines, front matter, HTML and directive syntax are never checked.
"""
import argparse
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from mdmask import MASK, line_col, mask  # noqa: E402

CJK = "\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff"
CJK_RE = re.compile(f"[{CJK}]")
ZH_PUNCT = "，。！？；：、“”‘’（）《》【】…—"
LEVEL_MAX_LEN = {"plain": 70, "technical": 90, "formal": 110}
TEXT_SUFFIXES = {".md", ".markdown", ".txt", ".mdx"}

SEVERITY = {"space": "格式", "punct": "格式", "fullwidth": "格式", "dup-punct": "格式", "de": "建议",
            "long": "建议", "glossary": "必改", "repeat": "必改", "translationese": "提示"}
NAMES = {"space": "中英文空格", "punct": "标点", "fullwidth": "全角字符", "dup-punct": "重复标点",
         "de": "的字堆叠", "long": "长句", "glossary": "术语", "repeat": "重复词", "translationese": "翻译腔信号"}


# ---------------------------------------------------------------- glossary

def parse_glossary(path):
    """Return list of (banned, [preferred...]).

    Accepts a Markdown table whose header has a column like "Do not use" / "禁用" / "不要用" / "避免"
    (preferred = the column named 中文 / 推荐 / 用, else the column before it), and plain lines
    `错误说法 => 推荐说法` or `错误说法 -> 推荐说法`.
    """
    if not path:
        return []
    pairs, header = [], None
    for raw in pathlib.Path(path).read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line.startswith("|"):
            cells = [c.strip() for c in line.strip("|").split("|")]
            if header is None:
                header = cells
                continue
            if set("".join(cells)) <= set("-: "):
                continue
            bad_i = next((i for i, h in enumerate(header) if re.search(r"do not use|avoid|禁用|不要用|避免|不用", h, re.I)), None)
            if bad_i is None or bad_i >= len(cells):
                continue
            good_i = next((i for i, h in enumerate(header) if re.search(r"^中文$|推荐|^用$|preferred|use$", h, re.I)
                           and i != bad_i), max(bad_i - 1, 0))
            good = _terms(cells[good_i]) if good_i < len(cells) else []
            for b in _terms(cells[bad_i]):
                pairs.append((b, good))
        else:
            header = None if not line else header
            m = re.match(r"^[-*]?\s*(.+?)\s*(?:=>|->|→)\s*(.+)$", line)
            if m and not line.startswith("#") and "`" not in m.group(1):
                for b in _terms(m.group(1)):
                    pairs.append((b, _terms(m.group(2))))
    return [(b, g) for b, g in pairs if b and CJK_RE.search(b)]


def _terms(cell):
    cell = re.sub(r"`[^`]*`", "", cell)
    cell = re.sub(r"[（(][^）)]*[）)]", "", cell)
    parts = re.split(r"[、,，/;；]|\s+或\s+|\s+or\s+", cell)
    out = []
    for p in parts:
        p = p.strip().lstrip("#").strip()
        if p and len(p) <= 20:
            out.append(p)
    return out


# ---------------------------------------------------------------- helpers

def _snippet(text, a, b, pad=10):
    """The finding plus a little context, without running into other lines."""
    s = max(0, a - pad, text.rfind("\n", 0, a) + 1)
    nl = text.find("\n", b)
    e = min(len(text), b + pad, nl if nl >= 0 else len(text))
    return text[s:e].replace("\n", "⏎")


def _context_quote(orig, masked, a, b, pad=6):
    """Smallest prose window around [a, b) that stays on one line and outside protected text."""
    s = a
    while s > 0 and a - s < pad and masked[s - 1] not in "\n" + MASK:
        s -= 1
    e = b
    while e < len(orig) and e - b < pad and masked[e] not in "\n" + MASK:
        e += 1
    return s, e


def _segments(masked, splitters):
    """Split prose into segments at the given punctuation, blank lines and block starts."""
    out, start = [], 0
    block = re.compile(r"\n[ \t]*\n|\n(?=[ \t]*(?:[-*+]\s|\d+[.)]\s|#{1,6}\s|\||>))")
    cut = re.compile(f"[{re.escape(splitters)}]|" + block.pattern)
    for m in cut.finditer(masked):
        out.append((start, m.end()))
        start = m.end()
    out.append((start, len(masked)))
    return out


def _visible_len(seg):
    """Reading length: CJK chars + ASCII words + protected runs (each counts once)."""
    n = len(CJK_RE.findall(seg))
    n += len(re.findall(r"[A-Za-z0-9][A-Za-z0-9_.'-]*", seg))
    n += len(re.findall(f"{MASK}+", seg))
    return n


# ---------------------------------------------------------------- rules

def _pad_latin(fix, text, a, b, space):
    """Add the spaces the space rule wants when a Latin term replaces a Chinese one."""
    if space != "require":
        return fix
    if re.match(r"[A-Za-z0-9]", fix) and a and CJK_RE.match(text[a - 1]):
        fix = " " + fix
    if re.search(r"[A-Za-z0-9]$", fix) and b < len(text) and CJK_RE.match(text[b]):
        fix = fix + " "
    return fix


def check_text(text, glossary=(), level="plain", max_len=None, space="require", disable=()):
    masked, _ = mask(text)
    max_len = max_len or LEVEL_MAX_LEN.get(level, 70)
    found = []

    def add(rule, a, b, msg, fix_quote=None, fix=None, whole=False, severity=None):
        if rule in disable:
            return
        if whole:  # a whole clause / sentence: trim it and show it as is
            while a < b and text[a] in " \t\n":
                a += 1
            while b > a and text[b - 1] in " \t\n":
                b -= 1
            shown = text[a:b].replace("\n", "")
            shown = shown if len(shown) <= 90 else shown[:60] + "……" + shown[-20:]
        else:
            shown = _snippet(text, a, b)
        line, col = line_col(text, a)
        item = {"rule": rule, "name": NAMES[rule], "severity": severity or SEVERITY[rule], "line": line, "col": col,
                "start": a, "end": b, "text": shown, "msg": msg}
        if fix_quote is not None and fix is not None and fix_quote != fix:
            item["quote"], item["fix"] = fix_quote, fix
        found.append(item)

    # space between CJK and Latin / digits
    if space == "require":
        gaps = [m.start() for m in re.finditer(f"(?<=[{CJK}])(?=[A-Za-z0-9])|(?<=[A-Za-z0-9])(?=[{CJK}])", masked)]
        clusters = []
        for g in gaps:
            if clusters and g - clusters[-1][-1] <= 24 and not re.search(f"[\n{MASK}]", masked[clusters[-1][-1]:g]):
                clusters[-1].append(g)
            else:
                clusters.append([g])
        for cl in clusters:
            s, _ = _context_quote(text, masked, cl[0], cl[0])
            _, e = _context_quote(text, masked, cl[-1], cl[-1])
            fixed, last = "", s
            for g in cl:
                fixed += text[last:g] + " "
                last = g
            fixed += text[last:e]
            add("space", cl[0], cl[-1], f"中文和英文/数字之间加空格（{len(cl)} 处）", text[s:e], fixed)
    elif space == "forbid":
        for m in re.finditer(f"(?<=[{CJK}])[ \t]+(?=[A-Za-z0-9])|(?<=[A-Za-z0-9])[ \t]+(?=[{CJK}])", masked):
            s, e = _context_quote(text, masked, m.start(), m.end())
            add("space", m.start(), m.end(), "本文约定中英文之间不加空格", text[s:e],
                text[s:m.start()] + text[m.end():e])

    # half-width punctuation in Chinese
    half2full = {",": "，", ";": "；", ":": "：", "!": "！", "?": "？"}
    for m in re.finditer(f"(?<=[{CJK}])([,;:!?])|([,;:!?])(?=[ \t]*[{CJK}])", masked):
        ch = m.group(0)
        p = m.start()
        before = masked[p - 1] if p else ""
        if ch == ":" and masked[p + 1:p + 3] == "//":
            continue
        if before and re.match(r"[A-Za-z0-9]", before) and not CJK_RE.match(before):
            # "Bedrock, 然后" — left side is English; only flag when right side is clearly Chinese prose
            if not CJK_RE.match((masked[p + 1:p + 3].strip() or " ")[0]):
                continue
        e = p + 1
        while e < len(masked) and masked[e] in " \t":
            e += 1
        s, ee = _context_quote(text, masked, p, e)
        add("punct", p, e, f"中文里用全角“{half2full[ch]}”", text[s:ee], text[s:p] + half2full[ch] + text[e:ee])
    for m in re.finditer(f"(?<=[{CJK}])\\.(?=[ \t]*(\n|$|[{CJK}]))", masked):
        p = m.start()
        s, e = _context_quote(text, masked, p, p + 1)
        add("punct", p, p + 1, "中文句末用“。”", text[s:e], text[s:p] + "。" + text[p + 1:e])
    for m in re.finditer(f"\\(([^()\n{MASK}]*[{CJK}][^()\n{MASK}]*)\\)", masked):
        inner = m.group(1)
        if re.fullmatch(r"[\x00-\x7f]*", inner):
            continue
        add("punct", m.start(), m.end(), "中文括号用全角（）", text[m.start():m.end()], "（" + text[m.start() + 1:m.end() - 1] + "）")
    for m in re.finditer(f"\"([^\"\n{MASK}]*[{CJK}][^\"\n{MASK}]*)\"", masked):
        add("punct", m.start(), m.end(), "中文引号用“”", text[m.start():m.end()], "“" + text[m.start() + 1:m.end() - 1] + "”")
    for m in re.finditer(f"(?<=[{CJK}])\\.{{3,}}|\\.{{3,}}(?=[{CJK}])", masked):
        s, e = _context_quote(text, masked, m.start(), m.end())
        add("punct", m.start(), m.end(), "中文省略号用“……”", text[s:e], text[s:m.start()] + "……" + text[m.end():e])
    for m in re.finditer(r"(?<=[A-Za-z])[，；：](?=[ \t]?[A-Za-z])", masked):
        seg_s = max(0, m.start() - 30)
        if CJK_RE.search(masked[seg_s:m.end() + 30]):
            continue  # inside Chinese prose, full-width is right
        add("punct", m.start(), m.end(), "英文句子里用半角标点", None, None)

    # full-width letters / digits / spaces
    for m in re.finditer("[０-９Ａ-Ｚａ-ｚ]+|\u3000+", masked):
        fixed = "".join(chr(ord(c) - 0xFEE0) if c != "\u3000" else " " for c in m.group(0))
        add("fullwidth", m.start(), m.end(), "全角字母/数字/空格改成半角", m.group(0), fixed)

    # duplicated punctuation
    for m in re.finditer(r"([，。、；：])\1+", masked):
        add("dup-punct", m.start(), m.end(), "重复的标点", None, None)

    # sentences / clauses
    for a, b in _segments(masked, "，。！？；：、（）!?;,:"):
        seg = masked[a:b]
        if seg.count("的") >= 3:
            add("de", a, b, f"这个分句里有 {seg.count('的')} 个“的”，读起来拖沓，考虑拆开或删掉几个", None, None, whole=True)
    for a, b in _segments(masked, "。！？；!?;"):
        seg = masked[a:b]
        if seg.lstrip().startswith("|"):
            continue
        n = _visible_len(seg)
        if n > max_len and CJK_RE.search(seg):
            add("long", a, b, f"句子约 {n} 字（上限 {max_len}），考虑拆成两三句", None, None, whole=True)

    # glossary
    for bad, good in glossary:
        for m in re.finditer(re.escape(bad), masked):
            covered = False
            for g in good:
                if bad in g and g != bad:
                    for gm in re.finditer(re.escape(g), masked):
                        if gm.start() <= m.start() and m.end() <= gm.end():
                            covered = True
            if covered:
                continue
            msg = f"术语表不用“{bad}”" + (f"，用“{good[0]}”" if good else "")
            fix = good[0] if good and len(good[0]) <= 20 else None
            end = m.end()
            if fix:  # 冠军程序 -> 当前最佳程序, not 当前最佳程序程序
                k = max((k for k in range(1, len(fix) + 1) if text[end:end + k] == fix[-k:]), default=0)
                end += k
            s, e = _context_quote(text, masked, m.start(), end, pad=4)
            add("glossary", m.start(), m.end(), msg, text[s:e] if fix else None,
                (text[s:m.start()] + _pad_latin(fix, text, m.start(), end, space) + text[end:e]) if fix else None)

    # repeated words
    for m in re.finditer(r"([的了是在和与把被就也都对将])\1", masked):
        if m.group(1) == "了" and masked[m.start() - 1:m.start()] in ("不", "得"):
            continue  # 加载不了了 / 受不了了 are fine
        s, e = _context_quote(text, masked, m.start(), m.end())
        add("repeat", m.start(), m.end(), f"“{m.group(1)}”重复了", text[s:e], text[s:m.start() + 1] + text[m.end():e])
    for m in re.finditer(f"([{CJK}]{{2,4}})\\1", masked):
        w = m.group(1)
        if len(set(w)) == 1 or w in {"什么", "怎么", "多少", "为什么"} or w[-1] in "不没":
            continue  # 会不会、有没有、为什么什么 are normal
        add("repeat", m.start(), m.end(), f"“{w}”连写两次（如果是口语重叠如“研究研究”可忽略）", None, None,
            severity="提示")
    for m in re.finditer(r"\b([A-Za-z]{2,})\s+\1\b", masked, re.I):
        add("repeat", m.start(), m.end(), f"“{m.group(1)}”重复了", None, None)

    # translationese hints
    hints = [
        (f"进行(?:了|一下|一次)?(?=[{CJK}]{{2}})", "“进行+动词”多半可以直接用动词（进行测试 → 测试）"),
        (f"被[^，。；{MASK}\n]{{1,12}}所", "“被……所”是书面翻译腔，改成主动句"),
        (r"作为一[个名种位]", "“作为一个……”常是英文 as a 的直译"),
        (f"对于[^，。；{MASK}\n]{{1,20}}(?:来说|而言)", "“对于……来说”可以更直接"),
        (r"(?:我们|你)将(?:会)?", "“我们将/你将”是英文 we will / you will 的直译，多数时候可删"),
        (f"在[^，。；{MASK}\n]{{1,20}}的(?:情况|前提)下", "“在……的情况下”偏长，考虑“如果……”"),
        (r"一个(?:非常|很|相当)?(?:重要|关键|有效|强大)的", "“一个重要的……”多半可去掉“一个”"),
        (f"通过[^，。；{MASK}\n]{{1,15}}的方式", "“通过……的方式”可以简化成“用……”"),
        (r"使得", "“使得”偏书面，常可改成“让”"),
        (r"(?:能够|可以)被", "“能够被/可以被”常可改成主动句"),
        (f"当[^，。；{MASK}\n]{{1,25}}的时候", "“当……的时候”常可简化成“……时”"),
    ]
    for rx, msg in hints:
        for m in re.finditer(rx, masked):
            add("translationese", m.start(), m.end(), msg, None, None)

    found.sort(key=lambda f: (f["start"], f["rule"]))
    return found


# ---------------------------------------------------------------- files / CLI

def cjk_ratio(text):
    masked, _ = mask(text)
    letters = re.findall(rf"[{CJK}A-Za-z]", masked)
    return (len(CJK_RE.findall(masked)) / len(letters)) if letters else 0.0


def collect(paths, min_cjk=0.2):
    """All .md/.txt files under the given paths that are mostly Chinese (skips *.en.* twins)."""
    files = []
    for p in map(pathlib.Path, paths):
        p = p.expanduser()
        cands = [p] if p.is_file() else sorted(x for x in p.rglob("*") if x.is_file() and x.suffix.lower() in TEXT_SUFFIXES)
        for f in cands:
            if any(part in {".git", "node_modules", "__pycache__"} for part in f.parts):
                continue
            if re.search(r"\.en\.[^.]+$", f.name) and not p.is_file():
                continue
            try:
                t = f.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            if p.is_file() or cjk_ratio(t) >= min_cjk:
                files.append(f)
    return files


def format_report(results, max_per_rule=20):
    lines = []
    total = sum(len(r) for r in results.values())
    lines.append(f"# 规则检查（离线，{len(results)} 个文件，{total} 处）\n")
    for path, found in results.items():
        if not found:
            lines.append(f"## {path}\n\n没有发现问题。\n")
            continue
        by_rule = {}
        for f in found:
            by_rule.setdefault(f["rule"], []).append(f)
        summary = "，".join(f"{NAMES[r]} {len(v)}" for r, v in by_rule.items())
        lines.append(f"## {path}\n\n{summary}\n")
        for rule, items in by_rule.items():
            lines.append(f"### {NAMES[rule]}（{SEVERITY[rule]}，{len(items)} 处）\n")
            for f in items[:max_per_rule]:
                fix = f"  → 「{f['fix']}」" if f.get("fix") else ""
                lines.append(f"- 第 {f['line']} 行：「{f['text']}」{fix}  {f['msg']}")
            if len(items) > max_per_rule:
                lines.append(f"- ……还有 {len(items) - max_per_rule} 处（见 JSON）")
            lines.append("")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--glossary")
    ap.add_argument("--level", default="plain", choices=list(LEVEL_MAX_LEN))
    ap.add_argument("--max-len", type=int)
    ap.add_argument("--space", default="require", choices=["require", "forbid", "off"])
    ap.add_argument("--disable", default="", help="comma-separated rule ids")
    ap.add_argument("--max-per-rule", type=int, default=20)
    ap.add_argument("--json", help="write all findings to this JSON file")
    ap.add_argument("--md", help="write the report to this Markdown file")
    a = ap.parse_args(argv)
    gl = parse_glossary(a.glossary)
    disable = {x.strip() for x in a.disable.split(",") if x.strip()}
    if a.space == "off":
        disable.add("space")
    results = {}
    for f in collect(a.paths):
        results[str(f)] = check_text(f.read_text(encoding="utf-8"), gl, a.level, a.max_len, a.space, disable)
    rep = format_report(results, a.max_per_rule)
    print(rep)
    if a.json:
        pathlib.Path(a.json).write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    if a.md:
        pathlib.Path(a.md).write_text(rep, encoding="utf-8")


if __name__ == "__main__":
    main()
