#!/usr/bin/env python3
"""Merge plan.json + run.json + judgments.json (written by Claude) into report.md and report.json.

    python3 report.py --plan plan.json --run OUT/run.json --judgments OUT/judgments.json --out OUT \
        [--title "..."] [--meta "commit e33f86e, locale zh"]

judgments.json:
{
  "summary": "one paragraph",
  "steps":  {"<step id>": {"status": "PASS|PASS-WITH-NOTES|FAIL|BLOCKED|MANUAL", "evidence": ["quoted output line", ...],
                           "note": "...", "fix": "..."}},
  "pages":  {"<page id>": {"wording": ["unclear sentence -> why"], "checks": "which questions the page does not answer",
                           "notes": "..."}},
  "issues": [{"severity": "high|medium|low", "type": "fail|blocked|friction|wording|time|cost|missing-prereq|wrong-path|missing-value",
              "page": "<page id>", "step": "<step id>", "title": "...", "detail": "...", "evidence": "...", "fix": "..."}]
}
"""
import argparse, json, os
from pathlib import Path

SEV = {"high": 0, "medium": 1, "low": 2}
ORDER = ["FAIL", "BLOCKED", "PASS-WITH-NOTES", "MANUAL", "PASS"]


def fmt_s(x):
    if x is None:
        return "-"
    return f"{x:.0f} s" if x < 90 else f"{x / 60:.1f} min"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", required=True)
    ap.add_argument("--run", required=True)
    ap.add_argument("--judgments", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--title", default="Workshop dry run")
    ap.add_argument("--meta", default="")
    a = ap.parse_args()
    plan = json.load(open(a.plan, encoding="utf-8"))
    run = json.load(open(a.run, encoding="utf-8"))
    jd = json.load(open(a.judgments, encoding="utf-8"))
    out = Path(a.out)
    rel = lambda p: os.path.relpath(p, out) if p else None

    steps_j = jd.get("steps", {})
    issues = sorted(jd.get("issues", []), key=lambda i: (SEV.get(i.get("severity"), 3), i.get("page", "")))
    pages_rows, page_objs = [], []
    total_est = total_machine = 0.0
    counts_all = {k: 0 for k in ORDER}
    for pg in plan["pages"]:
        pr = run["pages"].get(pg["id"], {})
        counts = {k: 0 for k in ORDER}
        sobjs = []
        for st in pg["steps"]:
            j = steps_j.get(st["id"])
            blocks = [dict(id=b["id"], kind=b["kind"], added_by_tester=b.get("added_by_tester", False),
                           **{k: v for k, v in run["blocks"].get(b["id"], {}).items() if k not in ("page", "step", "kind", "id")})
                      for b in st["blocks"]]
            if not j:
                continue  # prose-only steps the judge did not comment on
            counts[j["status"]] = counts.get(j["status"], 0) + 1
            secs = sum(b.get("seconds") or 0 for b in blocks)
            shots = [s for b in blocks for s in ((b.get("shot") or {}).get("shots") or [])]
            sobjs.append({"id": st["id"], "label": st["label"], "section": st["section"], "status": j["status"],
                          "seconds": round(secs, 1), "evidence": j.get("evidence", []), "note": j.get("note", ""),
                          "fix": j.get("fix", ""), "shots": [rel(s) for s in shots], "blocks": blocks,
                          "expected": st["expected"][:400], "optional": st["optional"]})
        for k, v in counts.items():
            counts_all[k] = counts_all.get(k, 0) + v
        machine = pr.get("machine_seconds", 0.0)
        total_machine += machine
        total_est += pg["est_minutes"] or 0
        page_objs.append({"id": pg["id"], "title": pg["title"], "est_minutes": pg["est_minutes"], "machine_seconds": round(machine, 1),
                          "cost": round(pr.get("cost", 0.0), 4), "counts": counts, "steps": sobjs,
                          "judge": jd.get("pages", {}).get(pg["id"], {}),
                          "page_shot": rel(out / "shots" / "pages" / (pg["path"].replace("/", "__") + ".png"))})
    rep = {"title": a.title, "meta": a.meta, "summary": jd.get("summary", ""), "target": run["target"],
           "started": run["started"], "wall_seconds": run.get("wall_seconds"), "bedrock_cost": round(run["spend"], 4),
           "tokens": run["tokens"], "budget": run["budget"], "port_map": run.get("port_map"), "stopped": run.get("stopped"),
           "estimated_minutes": total_est, "machine_seconds": round(total_machine, 1), "counts": counts_all,
           "issues": issues, "pages": page_objs}
    (out / "report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")

    L = [f"# {a.title}", ""]
    if a.meta:
        L += [a.meta, ""]
    L += [f"- Target: {run['target']}, started {run['started']}, wall time {fmt_s(run.get('wall_seconds'))}"
          + (f", port map {run['port_map']}" if run.get("port_map") else ""),
          f"- Bedrock: **${run['spend']:.2f}** (budget ${run['budget']:.2f}), tokens in/out {run['tokens'][0]:,} / {run['tokens'][1]:,}",
          f"- Pages' estimated time {total_est:g} min; machine time (commands only, no reading) {fmt_s(total_machine)}",
          "- Steps: " + ", ".join(f"{k} {v}" for k, v in counts_all.items() if v)]
    if run.get("stopped"):
        L.append(f"- **Run stopped early:** {run['stopped']}")
    if jd.get("summary"):
        L += ["", jd["summary"]]
    L += ["", "## Issues (ranked)", ""]
    for n, i in enumerate(issues, 1):
        L.append(f"{n}. **[{i.get('severity', '?')}] {i.get('title', '')}** ({i.get('type', '')}; `{i.get('step') or i.get('page', '')}`)")
        for k in ("detail", "evidence", "fix"):
            if i.get(k):
                L.append(f"   - {k.capitalize()}: {i[k]}")
    if not issues:
        L.append("No issues.")
    L += ["", "## Pages", "", "| Page | Est. | Machine time | Bedrock | PASS | NOTES | FAIL | BLOCKED | MANUAL |",
          "|---|---|---|---|---|---|---|---|---|"]
    for p in page_objs:
        c = p["counts"]
        L.append(f"| [{p['title']}](#{p['id'].replace('/', '-')}) `{p['id']}` | {p['est_minutes'] or '-'} min | {fmt_s(p['machine_seconds'])} | "
                 f"${p['cost']:.2f} | {c['PASS']} | {c['PASS-WITH-NOTES']} | {c['FAIL']} | {c['BLOCKED']} | {c['MANUAL']} |")
    for p in page_objs:
        L += ["", f"<a id=\"{p['id'].replace('/', '-')}\"></a>", f"## {p['title']} (`{p['id']}`)", "",
              f"Estimated {p['est_minutes'] or '-'} min, machine time {fmt_s(p['machine_seconds'])}, Bedrock ${p['cost']:.2f}. "
              f"[page screenshot]({p['page_shot']})"]
        j = p["judge"]
        if j.get("wording"):
            L += ["", "Wording (B1 reader):"] + [f"- {w}" for w in j["wording"]]
        if j.get("checks"):
            L += ["", f"Check your understanding: {j['checks']}"]
        if j.get("notes"):
            L += ["", j["notes"]]
        for s in p["steps"]:
            kinds = ", ".join(f"{b['kind']}{' (tester)' if b['added_by_tester'] else ''}" for b in s["blocks"]) or "prose"
            L += ["", f"### {s['status']} · step {s['label']} · {s['section']}" + (" · optional" if s["optional"] else ""),
                  "", f"`{s['id']}` · {kinds} · time {fmt_s(s['seconds'])}"]
            for b in s["blocks"]:
                extra = []
                if b.get("rc") is not None:
                    extra.append(f"exit {b['rc']}")
                if b.get("ready_seconds") is not None:
                    extra.append(f"port ready after {b['ready_seconds']} s")
                if b.get("cost"):
                    extra.append(f"${b['cost']:.2f}")
                if b.get("note"):
                    extra.append(b["note"])
                if extra or b.get("status"):
                    L.append(f"- `{b['id']}` {b.get('status', '')}: " + "; ".join(extra))
            if s["expected"]:
                L.append(f"- Expected: {s['expected']}")
            for e in s["evidence"]:
                L.append(f"- Evidence: `{e}`")
            if s["note"]:
                L.append(f"- Note: {s['note']}")
            if s["fix"]:
                L.append(f"- Fix: {s['fix']}")
            for sh in s["shots"]:
                L.append(f"- Screenshot: [{os.path.basename(sh)}]({sh})")
    (out / "report.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"wrote {out / 'report.md'} and {out / 'report.json'}: {len(issues)} issues, {counts_all}")


if __name__ == "__main__":
    main()
