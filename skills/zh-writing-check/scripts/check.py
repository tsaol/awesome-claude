#!/usr/bin/env python3
"""Multi-model review of Chinese text: is it clear, natural and idiomatic (清晰、自然、地道)?  Read-only.

Each file is split into chunks by headings (<= --max-chunk chars). Each chunk goes to every reviewer in
parallel (default: DeepSeek V3.2 + Qwen3-235B, both Chinese-native, + Claude Opus 5.5, via Bedrock Converse).
Each reviewer returns JSON issues with an exact quote + fix. The offline rules (rules.py) run too, for free.

Usage:
  python check.py <file-or-folder>... [--source-en FILE-OR-FOLDER] [--glossary FILE]
                  [--level plain|technical|formal] [--reviewers deepseek,qwen,opus]
                  [--out DIR] [--max-chunk 6000] [--budget 5] [--estimate-only] [--rules-only]
                  [--region ap-northeast-1] [--workers 6]

Output (DIR, default ~/tmp/zh-writing-check/<time>):
  files/<name>.json   per file: text hash, chunks, rule findings, each reviewer's issues + token usage
  report.md           Chinese report: per file, 原文 → 建议, 类型, 理由, 哪些审校提出; cost per model
  run.json            settings + totals (decide.py reads this)
"""
import argparse
import concurrent.futures as cf
import datetime
import hashlib
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import common  # noqa: E402
import rules  # noqa: E402
from mdmask import protected_spans  # noqa: E402

LEVELS = {
    "plain": "目标风格：简单、口语化的技术中文，像给同事讲解。读者是工程师，中文好但很忙。句子短（一句一个意思），"
             "常用词优先（用“用”不用“使用/采用”也可以，用“让”不用“使得”），不要书面腔、成语和四字格堆砌。"
             "简单、直白的句子就是好句子，不要把它改得更正式或更文雅。",
    "technical": "目标风格：准确、简洁的技术文档中文（像好的中文技术博客或官方文档）。可以用专业术语，句子可以稍长，"
                 "但每句话要一次读懂。不要口语化闲聊，也不要公文腔。",
    "formal": "目标风格：正式的书面中文（报告、对外文稿、方案）。可以用书面词和规范的公文表达，但必须清楚、不堆砌、不空洞。"
              "不要口语词（“咱们”“搞”“挺”）。",
}

TYPES = "翻译腔|长句|的字堆叠|啰嗦|歧义|不通顺|术语|意思不一致|错字|标点空格"

REVIEW_PROMPT = """你是资深的中文编辑。请检查下面这段中文是否清晰、自然、地道。只找真问题，给出可以直接替换的改法。

{level}

要找的问题（type 用这些词）：
- 翻译腔：英文语序、长定语、多余的“被”“进行”“一个”“我们将/你将”“对于……来说”、直译的习语。
- 长句：一句话塞了太多内容，读者要读两遍。改成两三个短句。
- 的字堆叠：一个短语里“的”太多。
- 啰嗦：可以删掉而意思不变的词。
- 歧义：可以读出两种意思，或指代不清（“它”“这个”指谁）。
- 不通顺：搭配不当、语法错、读起来别扭。
- 术语：不符合术语表，或同一个概念前后说法不同。
- 意思不一致：和英文原文意思不同（漏译、错译、多加了原文没有的意思）。没有英文原文时不要用这个类型。
- 错字、标点空格：错别字；中文里的半角标点；{space_rule}

不要报的（报了也会被丢掉）：
- 已经清楚自然的句子；只是换个近义词、调换语序、口味不同的改写。
- 为了“更文雅”“更书面”“更专业”而改；把口语、简单的说法改得更正式。
- 术语表规定的说法（哪怕你觉得别的说法更常见），以及文中保留的英文名词（产品名、Agent、token 等）。
- 代码块、行内代码、命令、文件名、链接、URL、图片行、数字、`::alert[...]{{...}}` / `:::expand{{...}}` 之类的指令语法。
  quote 和 fix 里出现的这些内容必须一字不差地保留。

规则：
- quote 必须从“中文文本”里逐字复制（8–80 个字），而且只在文中出现一次；换行处可以照原样保留。
- fix 是替换 quote 的完整文字，只改需要改的地方。
- severity：“必改”= 错误、歧义、意思不一致、违反术语表；“建议”= 能明显读得更顺。
- 保留原文的标点样式：中文引号“”不要改成‘’或「」，不要把一段话改成列表，不要增删换行和 Markdown 格式（**粗体** 等）。
- 引用的原话（实测输出、日志、对话记录、别人说的话）只改错字，不润色。
- 术语表里“第一次出现时加英文”这类全篇规则不用报（你只看到一段，主编会统一处理）。
- 认真检查每一段；写得好的段落不用报，不要凑数。最多 {max_issues} 条，最重要的先写。

只输出 JSON：{{"issues": [{{"quote": "...", "fix": "...", "type": "{types}", "severity": "必改|建议", "why": "一句话说明"}}]}}
{glossary}{source}
# 中文文本
{zh}
"""


SPACE_RULES = {"require": "中文与英文/数字之间缺空格（约定：加一个空格）。",
               "forbid": "中文与英文/数字之间多了空格（约定：不加空格）。", "off": "（空格不用管）"}


def build_prompt(zh, en, glossary, level, max_issues, space="require"):
    g = f"\n# 术语表（优先级最高）\n{glossary}\n" if glossary else ""
    s = f"\n# 英文原文（对应这一段）\n{en}\n" if en else ""
    return REVIEW_PROMPT.format(level=LEVELS[level], space_rule=SPACE_RULES[space], max_issues=max_issues, types=TYPES,
                                glossary=g, source=s, zh=zh)


# ---------------------------------------------------------------- source pairing

def find_source(zh_file, roots, src):
    """English twin for zh_file. src is a file, a folder (matched by relative path), or None."""
    if not src:
        return None
    src = pathlib.Path(src).expanduser()
    if src.is_file():
        return src
    names = [zh_file.name, re.sub(r"\.zh(\.[^.]+)$", r".en\1", zh_file.name),
             re.sub(r"\.zh(\.[^.]+)$", r"\1", zh_file.name), re.sub(r"(\.[^.]+)$", r".en\1", zh_file.name)]
    rels = []
    for r in roots:
        try:
            rels.append(zh_file.resolve().relative_to(r.resolve()).parent)
        except ValueError:
            pass
    for rel in rels + [pathlib.Path(".")]:
        for n in names:
            cand = src / rel / n
            if cand.is_file() and cand.resolve() != zh_file.resolve():
                return cand
    return None


# ---------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--source-en")
    ap.add_argument("--glossary")
    ap.add_argument("--level", default="plain", choices=list(LEVELS))
    ap.add_argument("--reviewers", default=",".join(common.DEFAULT_REVIEWERS))
    ap.add_argument("--out")
    ap.add_argument("--max-chunk", type=int, default=6000)
    ap.add_argument("--max-issues", type=int, default=12, help="per chunk per reviewer")
    ap.add_argument("--budget", type=float, default=5.0, help="stop before running if the estimate is higher ($)")
    ap.add_argument("--estimate-only", action="store_true")
    ap.add_argument("--rules-only", action="store_true", help="no model calls")
    ap.add_argument("--space", default="require", choices=["require", "forbid", "off"])
    ap.add_argument("--region", default=common.DEFAULT_REGION)
    ap.add_argument("--workers", type=int, default=6)
    a = ap.parse_args(argv)

    reviewers = common.parse_reviewers(a.reviewers)
    out = pathlib.Path(a.out or f"~/tmp/zh-writing-check/{datetime.datetime.now():%Y%m%d-%H%M%S}").expanduser()
    (out / "files").mkdir(parents=True, exist_ok=True)
    roots = [pathlib.Path(p).expanduser() for p in a.paths]
    roots = [r if r.is_dir() else r.parent for r in roots]
    files = rules.collect(a.paths)
    if not files:
        raise SystemExit("no Chinese .md/.txt files found")
    glossary_text = common.read(a.glossary) if a.glossary else ""
    if len(glossary_text) > 12000:
        print(f"note: glossary is {len(glossary_text)} chars; it is sent with every chunk")
    gl_pairs = rules.parse_glossary(a.glossary)

    # plan: files x chunks x reviewers
    jobs, plan = [], []
    for f in files:
        zh = common.read(f)
        src = find_source(f, roots, a.source_en)
        en = common.read(src) if src else ""
        chs = common.chunks(zh, a.max_chunk)
        plan.append({"file": str(f.resolve()), "source": str(src.resolve()) if src else None, "zh": zh, "en": en,
                     "chunks": chs})
        for ci, ch in enumerate(chs):
            prompt = build_prompt(zh[ch[0]:ch[1]], common.en_for_chunk(en, zh, ch), glossary_text, a.level,
                                  a.max_issues, a.space)
            for name in reviewers:
                jobs.append((len(plan) - 1, ci, name, prompt))

    est = {}
    for _, ci, name, prompt in jobs:
        _, pin, pout = reviewers[name]
        tin = common.est_tokens(prompt)
        tout = 1500 + (3000 if name == "opus" else 0)  # Opus 5.5 always thinks; thinking is billed as output
        e = est.setdefault(name, {"calls": 0, "in": 0, "out": 0, "usd": 0.0})
        e["calls"] += 1; e["in"] += tin; e["out"] += tout
        e["usd"] += (tin * pin + tout * pout) / 1e6 if pin is not None else 0
    est_total = sum(v["usd"] for v in est.values()) * 1.15  # + editor step is ~ one opus pass on issues
    print(f"{len(files)} files, {sum(len(p['chunks']) for p in plan)} chunks, {len(jobs)} model calls")
    for n, v in est.items():
        print(f"  {n:9s} {v['calls']:3d} calls  ~{v['in']:,} in / ~{v['out']:,} out tokens  ~${v['usd']:.2f}")
    print(f"  estimate for check (+ decide): ~${est_total:.2f}  (budget ${a.budget:.2f})")
    if a.rules_only:
        jobs = []
    elif a.estimate_only:
        return
    elif est_total > a.budget:
        raise SystemExit(f"estimate ${est_total:.2f} is over --budget ${a.budget:.2f}; use fewer files/reviewers "
                         "or raise --budget")

    # run
    results = {}

    def run(job):
        fi, ci, name, prompt = job
        mid = reviewers[name][0]
        data, usage, err = common.converse(mid, prompt, a.region)
        return fi, ci, name, data, usage, err

    with cf.ThreadPoolExecutor(a.workers) as ex:
        for n_done, (fi, ci, name, data, usage, err) in enumerate(ex.map(run, jobs), 1):
            results[(fi, ci, name)] = (data, usage, err)
            if err:
                print(f"  ! {name} {pathlib.Path(plan[fi]['file']).name} chunk {ci}: {err[:160]}")
            if n_done % 10 == 0:
                print(f"  {n_done}/{len(jobs)} calls done")

    usage_by_model = {n: {"inputTokens": 0, "outputTokens": 0, "calls": 0, "errors": 0} for n in reviewers}
    file_records = []
    for fi, p in enumerate(plan):
        zh = p["zh"]
        spans = protected_spans(zh)
        rec = {"file": p["file"], "source": p["source"], "sha256": hashlib.sha256(zh.encode()).hexdigest(),
               "level": a.level, "chunks": [[s, e] for s, e, _ in p["chunks"]],
               "rules": rules.check_text(zh, gl_pairs, a.level, None, a.space), "reviews": {}}
        for name in reviewers:
            issues, dropped, errors, usage = [], [], [], {"inputTokens": 0, "outputTokens": 0}
            for ci, (cs, ce, _) in enumerate(p["chunks"]):
                if (fi, ci, name) not in results:
                    continue
                data, u, err = results[(fi, ci, name)]
                usage["inputTokens"] += u["inputTokens"]; usage["outputTokens"] += u["outputTokens"]
                usage_by_model[name]["calls"] += 1
                if err:
                    errors.append(f"chunk {ci}: {err}"); usage_by_model[name]["errors"] += 1
                    continue
                for it in (data or {}).get("issues", []):
                    if not isinstance(it, dict) or not it.get("quote") or "fix" not in it:
                        continue
                    hits = [(s + cs, e + cs) for s, e in common.locate(it["quote"], zh[cs:ce])]
                    if len(hits) != 1:
                        dropped.append({**it, "reason": "quote not found" if not hits else "quote not unique"})
                        continue
                    s, e = hits[0]
                    if it["quote"].strip() == str(it["fix"]).strip():
                        continue
                    it.update({"start": s, "end": e, "exact": zh[s:e], "chunk": ci,
                               "line": zh.count("\n", 0, s) + 1,
                               "touches_protected": any(ps < e and s < pe for ps, pe, _ in spans)})
                    issues.append(it)
            usage_by_model[name]["inputTokens"] += usage["inputTokens"]
            usage_by_model[name]["outputTokens"] += usage["outputTokens"]
            rec["reviews"][name] = {"model": reviewers[name][0], "issues": issues, "dropped": dropped,
                                    "errors": errors, "usage": usage}
        name = re.sub(r"[^\w.-]+", "__", str(pathlib.Path(p["file"]).relative_to(pathlib.Path(p["file"]).anchor)))
        (out / "files" / (name[-150:] + ".json")).write_text(json.dumps(rec, ensure_ascii=False, indent=1),
                                                            encoding="utf-8")
        file_records.append(rec)

    for n, u in usage_by_model.items():
        u["usd"] = common.cost(u, reviewers[n][1], reviewers[n][2])
    run_info = {"created": datetime.datetime.now().isoformat(timespec="seconds"), "paths": [str(r) for r in roots],
                "level": a.level, "glossary": str(pathlib.Path(a.glossary).expanduser().resolve()) if a.glossary else None,
                "source_en": a.source_en, "region": a.region, "reviewers": {n: v[0] for n, v in reviewers.items()},
                "space": a.space, "usage": usage_by_model, "estimate_usd": est_total}
    (out / "run.json").write_text(json.dumps(run_info, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "report.md").write_text(report(file_records, run_info), encoding="utf-8")
    total = sum(u["usd"] or 0 for u in usage_by_model.values())
    print(f"done. actual cost ~${total:.3f}  ->  {out / 'report.md'}")
    for n, u in usage_by_model.items():
        print(f"  {n:9s} {u['calls']} calls, {u['inputTokens']:,} in / {u['outputTokens']:,} out, "
              f"{'$%.3f' % u['usd'] if u['usd'] is not None else '$?'}{', %d errors' % u['errors'] if u['errors'] else ''}")


# ---------------------------------------------------------------- report

def merge_issues(rec):
    """Group reviewer issues that point at overlapping text."""
    items = []
    for name, r in rec["reviews"].items():
        for it in r["issues"]:
            items.append((it["start"], it["end"], name, it))
    items.sort(key=lambda x: (x[0], x[1]))
    groups = []
    for s, e, name, it in items:
        if groups and s < groups[-1]["end"]:
            g = groups[-1]
            g["end"] = max(g["end"], e); g["by"].append(name); g["items"].append((name, it))
        else:
            groups.append({"start": s, "end": e, "by": [name], "items": [(name, it)]})
    return groups


def report(records, run_info):
    L = ["# 中文表述检查报告", ""]
    L.append(f"- 时间：{run_info['created']}；风格：{run_info['level']}；审校：{', '.join(run_info['reviewers'])}")
    if run_info.get("glossary"):
        L.append(f"- 术语表：{run_info['glossary']}")
    tot = sum(u["usd"] or 0 for u in run_info["usage"].values())
    L.append(f"- 费用：约 ${tot:.3f}（" + "，".join(
        f"{n} {u['inputTokens']:,}/{u['outputTokens']:,} tokens ${u['usd']:.3f}" if u["usd"] is not None
        else f"{n} {u['inputTokens']:,}/{u['outputTokens']:,} tokens" for n, u in run_info["usage"].items()) + "）")
    L.append("- 怎么读：每条是「原文」→「建议」。**几个审校都提出的**更可信；只有一家提出的要自己判断。"
             "“规则”一节是离线检查（免费、确定），“提示”级别可能是误报。下一步：`decide.py` 让主编筛选并生成 diff。")
    L.append("")
    for rec in records:
        groups = merge_issues(rec)
        L.append(f"## {rec['file']}")
        if rec.get("source"):
            L.append(f"\n英文原文：{rec['source']}")
        n_err = sum(len(r["errors"]) for r in rec["reviews"].values())
        n_drop = sum(len(r["dropped"]) for r in rec["reviews"].values())
        L.append(f"\n模型提出 {sum(len(g['items']) for g in groups)} 条（合并后 {len(groups)} 处）"
                 + (f"，丢弃 {n_drop} 条（引文找不到或不唯一）" if n_drop else "")
                 + (f"，{n_err} 次调用失败" if n_err else "") + f"；规则发现 {len(rec['rules'])} 处。\n")
        if groups:
            groups.sort(key=lambda g: (-len(set(g["by"])), g["start"]))
            L.append("### 模型审校\n")
            for g in groups:
                by = sorted(set(g["by"]))
                first = g["items"][0][1]
                L.append(f"- **第 {first['line']} 行** · {first.get('type', '?')} · {first.get('severity', '建议')} · "
                         f"提出：{', '.join(by)}" + (" · ⚠ 涉及代码/链接/指令" if any(i.get('touches_protected') for _, i in g['items']) else ""))
                L.append(f"  - 原文：「{first['exact'].replace(chr(10), '⏎')}」")
                for name, it in g["items"]:
                    L.append(f"  - {name}：「{str(it['fix']).replace(chr(10), '⏎')}」 — {it.get('why', '')}")
            L.append("")
        if rec["rules"]:
            L.append("### 规则（离线）\n")
            for f in rec["rules"][:60]:
                fix = f" → 「{f['fix']}」" if f.get("fix") else ""
                L.append(f"- 第 {f['line']} 行 · {f['name']}（{f['severity']}）：「{f['text']}」{fix} — {f['msg']}")
            if len(rec["rules"]) > 60:
                L.append(f"- ……还有 {len(rec['rules']) - 60} 处，见 files/*.json")
            L.append("")
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    main()
