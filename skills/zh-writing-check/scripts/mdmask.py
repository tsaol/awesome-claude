"""Find the parts of a Markdown / text file that must never be edited.

protected_spans(text) returns sorted, merged (start, end, kind) ranges:
front matter, fenced code, inline code, image constructs (whole lines), link targets `](url)`,
bare URLs, HTML tags/comments, directive syntax (`::name[`, `]{attrs}`, `:::name{...}` lines),
Hugo shortcodes, heading anchors `{#id}`.

mask(text) replaces every protected char (except newlines) with MASK, so offsets and line numbers
stay the same and rules can run on prose only.
"""
import re

MASK = "\ue000"

_FENCE = re.compile(r"^[ \t]*(```+|~~~+)")


def _front_matter(text):
    m = re.match(r"\A(---|\+\+\+)[ \t]*\n.*?\n\1[ \t]*(\n|\Z)", text, re.S)
    return [(0, m.end(), "front-matter")] if m else []


def _fences(text):
    spans, pos, open_at, marker = [], 0, None, None
    for line in text.splitlines(keepends=True):
        m = _FENCE.match(line)
        if open_at is None and m:
            open_at, marker = pos, m.group(1)[0] * 3
        elif open_at is not None and line.strip().startswith(marker):
            spans.append((open_at, pos + len(line), "code-block"))
            open_at = None
        pos += len(line)
    if open_at is not None:
        spans.append((open_at, len(text), "code-block"))
    return spans


def _line_bounds(text, start, end):
    s = text.rfind("\n", 0, start) + 1
    e = text.find("\n", end)
    return s, (len(text) if e < 0 else e + 1)


_PATTERNS = [
    ("inline-code", re.compile(r"(`+)(?!`).+?(?<!`)\1", re.S)),
    ("html-comment", re.compile(r"<!--.*?-->", re.S)),
    ("shortcode", re.compile(r"\{\{[<%].*?[%>]\}\}", re.S)),
    ("link-target", re.compile(r"\]\([^)\s]*(?:\s+\"[^\"]*\")?\)")),
    ("ref-link-def", re.compile(r"^[ \t]*\[[^\]\n]+\]:[ \t]*\S+.*$", re.M)),
    ("autolink", re.compile(r"<(?:https?|mailto|ftp):[^>\s]+>")),
    ("url", re.compile(r"(?:https?|ftp)://[A-Za-z0-9\-._~:/?#\[\]@!$&'*+,;=%]+")),
    ("www", re.compile(r"\bwww\.[A-Za-z0-9\-]+\.[A-Za-z0-9\-._~/?#=&%]+")),
    ("email", re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")),
    ("html-tag", re.compile(r"</?[A-Za-z][A-Za-z0-9-]*(?:\s[^<>]*)?/?>")),
    ("directive-open", re.compile(r"(?<![:\w]):{2,}[A-Za-z][\w-]*(?=[\[{\s]|$)", re.M)),
    ("directive-close", re.compile(r"^[ \t]*:{3,}[ \t]*$", re.M)),
    ("attrs", re.compile(r"(?<=[\]\w)])\{[^{}\n]*\}|(?<=\s)\{#[\w-]+\}")),
    ("directive-attrs", re.compile(r"(?<=[A-Za-z0-9-])\{[^{}\n]*=[^{}\n]*\}")),
]
# image: ![alt](src) optionally wrapped in [ ... ](href); alt text may span lines. Whole lines protected.
_IMAGE = re.compile(r"\[?!\[[^\]]*\]\([^)]*\)(?:\]\([^)]*\))?", re.S)


def protected_spans(text):
    spans = _front_matter(text) + _fences(text)

    def inside(a, b):
        return any(s <= a and b <= e for s, e, _ in spans)

    for m in _IMAGE.finditer(text):
        if not inside(m.start(), m.end()):
            s, e = _line_bounds(text, m.start(), m.end())
            spans.append((s, e, "image"))
    for kind, rx in _PATTERNS:
        for m in rx.finditer(text):
            if m.end() > m.start() and not inside(m.start(), m.end()):
                spans.append((m.start(), m.end(), kind))
    return _merge(spans)


def _merge(spans):
    out = []
    for s, e, k in sorted(spans):
        if out and s <= out[-1][1]:
            ps, pe, pk = out[-1]
            out[-1] = (ps, max(pe, e), pk if pe >= e else pk + "+" + k)
        else:
            out.append((s, e, k))
    return out


def mask(text, spans=None):
    spans = protected_spans(text) if spans is None else spans
    chars = list(text)
    for s, e, _ in spans:
        for i in range(s, e):
            if chars[i] != "\n":
                chars[i] = MASK
    return "".join(chars), spans


def protected_tokens(text):
    """The exact protected substrings, in order. Used to prove an edit left them alone."""
    return [text[s:e] for s, e, _ in protected_spans(text)]


def overlaps(spans, a, b):
    """Kinds of protected spans that intersect [a, b)."""
    return [(s, e, k) for s, e, k in spans if s < b and a < e]


def line_col(text, pos):
    line = text.count("\n", 0, pos) + 1
    col = pos - (text.rfind("\n", 0, pos) + 1) + 1
    return line, col
