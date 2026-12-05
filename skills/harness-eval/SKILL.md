---
name: harness-eval
description: Compare agent harnesses (the program around a model, e.g. Claude Agent SDK, deepagents, pi, OpenHands) with the model held fixed, scientifically - pick evaluation frameworks, validate tasks with the reference solution, freeze a PLAN.md, pilot, run, and analyse only from a per-trial ledger with paired bootstrap CIs and permutation tests. Use when the user wants to evaluate / benchmark / 评测 / 对比 harnesses or agent scaffolds, asks "which harness is better", or wants a harness-comparison report or page.
---

# harness-eval

Question this answers: **with the same model, does the harness change the result, by how much, and is that real?**
Method from arXiv 2609.11987 (native vs neutral harness, same model) and arXiv 2605.27922 (Harness-Bench).

```
/harness-eval <harnesses> [--model ID] [--frameworks tb2,hb,...] [--budget USD] [--repeats N]
```

## Steps (do them in order; write each result down in the run folder)

1. **Pick frameworks** - read `references/frameworks.md`. Choose at least two with different task types and grading,
   so one benchmark's quirks cannot decide the answer. Check each one's license before publishing anything from it.
2. **Fix the arms** - same model id, region, thinking/effort setting, instruction text, wall-clock limit, machine and
   container image for every harness. Each harness keeps its own default prompts and tools (that is what is tested);
   write down any patch you needed (e.g. a provider adapter).
3. **Validate tasks** - run the framework's reference / oracle solution on every task on the eval machine. Tasks the
   oracle fails are environment problems: drop them before any agent runs. Freeze the valid list, in a fixed order
   (e.g. sorted by sha256 of the name).
4. **Write PLAN.md** from `templates/PLAN.md` - question, arms, task set, repeats, limits, outcome classes, exclusion
   rules, budget caps, analysis. Commit it **before** the full run. Changes after this point are added as a dated
   "Decision" section, never silent edits.
5. **Pilot** - a few tasks x every harness x 1. Check: every row lands in the ledger, the served model id matches
   (model-id gate), tokens parse for every harness, cost per trial. Fix adapters now, not mid-run.
6. **Full run** - interleave harnesses in one job so load is shared fairly; enforce the budget with a guard that
   prices from raw tokens and stops the job; retry `infra` rows up to 2 times.
7. **Analyse** - `scripts/analyze.py ledger.jsonl OUT --harness a,b,c --model ID --price in,out,cw,cr` reads **only** the ledger. Never hand-edit numbers.
8. **Report** - per-framework harness x metric table, harness x harness paired-difference matrix, framework x harness
   matrix (rank agreement), failure type x harness, limits. Say "cannot tell apart" when a CI crosses 0.

## Rules that change conclusions (from the papers)

- **Outcome classes**: `completed`, `ceiling` (hit the limit), `agent_error`, `infra`. `infra` is never graded.
- **Grade on ceiling**: when the limit hits, still grade the workspace. In 2609.11987, 22 of 81 ceilinged runs had
  a passing patch.
- **Same limits**: a looser limit alone moved complete solutions 43 -> 72 of 169 tasks (arXiv 2608.26218).
- **Normalise tokens**: harnesses report cache tokens differently (cache-inclusive vs cache-exclusive input).
  Split every call into input / output / cache write / cache read, then price all arms on one sheet. Cross-check
  totals against the provider's usage metrics or bill.
- **Pair by task**: all arms run the same tasks; equal repeats per task (drop extra trials, by start time).
- **Statistics**: task-bootstrap 95% CI (10k, fixed seed); pairwise = paired bootstrap of the per-task difference
  plus a sign-flip permutation test. Report the CI, not only the p value.
- **Refusals**: if the model's safety filter stops every trial of every harness on a task, that task measures the
  model, not the harness: report it separately, plus a sensitivity run counting it as a fail.
- **Mixed task types hide effects**: report per task category when the framework has them (2609.11987: -9.0pp on
  repo tasks and +23.7pp on contest tasks, nearly cancelling in the total).

## Lessons from a real run (3 harnesses x Terminal-Bench 2.0 + Harness-Bench, 2026-12)

- **Adapter timeouts are not the harness's fault**: one adapter had a 60 s provider read timeout and failed long
  replies. Set the same generous client timeout (e.g. 900 s) for every arm before the pilot; if found later, mark the
  affected trials `infra`, rerun them, and write a dated Decision before the next pass.
- **Provider safety filters**: some tasks are refused for every arm (report separately + sensitivity); others are
  stopped mid-run for one arm only (count as fails, and note which harness logs the stop reason - absent logs make the
  count a lower bound).
- **Outcome and verdict are separate**: an `agent_error` trial can still pass the verifier. Failure tables must count
  only failing trials per outcome, or totals will not match the score.
- **Environment fixes must hit every arm equally**: if a task's setup has to be patched mid-run, count only trials
  that ran on the fixed setup for every harness, and record per task x harness which version each counted trial used.
- **Watchers miss endings**: do not trust one background watcher; when a run should be done, check the job state
  directly before waiting longer.
- **Price sheet from the docs, not memory**: cache read/write multipliers differ by model and endpoint type (e.g.
  geographic vs global cross-Region inference). Keep raw per-call tokens so any sheet can be re-applied.
- **Report honestly**: use one fixed colour scale (0-100%) so close scores look close; mirror pairwise cells with the
  same (corrected) p value; say which p values are multiple-comparison corrected.

## Ledger (one JSON object per trial, `templates/ledger.schema.md`)

`task, harness, repeat, started, outcome, verdict (pass|fail|score), score, served_model, tok_in, tok_out, tok_cw,
tok_cr, model_calls, tool_calls, agent_wall_s, refused, job` (+ optional `setup_version`)

## Safety

- Run agents in throwaway containers; keep the eval box free of inbound access and give it the least IAM it needs.
- Never print credentials; do not mount the host's credentials into task containers beyond what the model call needs.
- Benchmarks without a license: keep tasks and patches private; publish only aggregate numbers.

## Files

- `references/frameworks.md` - candidate frameworks and how to choose.
- `templates/PLAN.md`, `templates/ledger.schema.md`.
- `scripts/analyze.py` - ledger -> analysis.json + summary.json (any number of harnesses, pass/fail or scores, `--model` gate); `scripts/test_analyze.py` smoke test.
