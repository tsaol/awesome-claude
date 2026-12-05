# <framework> harness comparison - plan (frozen before the full run, <date time, timezone>)

Question: with the model held fixed (<provider> `<model id>`, <region>, <thinking/effort>), does the harness
(<a version>, <b version>, <c version>) change <framework> results?

## Setup
- Runner, machine, isolation (one container per task), image policy.
- Arms: same instruction text, same credentials path, same price sheet, same wall-clock limit (<value>);
  graded even when the limit hits. Turn cap: <value or "none common">. Patches per harness: <list>.
- Model-id gate: trials whose served model is not `<model id>` are excluded and reported.

## Task set
- Oracle validation on this machine: <how>, retry once. Valid list: <file>, order: sha256(task name).
- Pilot: first <n> tasks x every harness x 1.
- Full: <all valid | fixed-seed sample of N>, <R> repeats.

## Outcomes and metrics (ledger.jsonl, one row per trial)
- outcome in {completed, ceiling, agent_error, infra}; verdict from the framework's grader.
- infra: not graded, retried up to 2 times, excluded (counted).
- tokens: input (cache-exclusive), output, cache write, cache read - how each harness's usage is parsed: <...>.
- cost: one price sheet <...>; cross-checked against <provider metrics / bill>.

## Analysis (scripts/analyze.py, ledger only)
- equal repeats per task; task rate = mean over repeats; score = mean over tasks.
- 95% CI: task bootstrap 10k, seed 0. Pairwise: paired bootstrap + sign-flip permutation test.
- also: outcome mix, ceiling-but-pass, cost per trial / per solved task, repeat agreement, per category.

## Budget
- Cap <USD> per framework; guard prices from raw tokens and stops the job; unfinished trials = "not run".

## Decision (added after the pilot, before any full-run trial)
- <what the pilot showed, what is fixed now>
