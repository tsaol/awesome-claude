# Evaluation frameworks for harness comparison (checked 2026-12)

Choose by: can you plug in a harness without changing the model? is grading automatic and hard to game?
task type? isolation? public baselines? license? cost per full run?

- **Harbor + Terminal-Bench 2.0** - 89 terminal tasks (build, debug, data, sysadmin); one Docker container per task;
  task-provided test scripts decide pass/fail; harness plugs in as an agent adapter; Apache-2.0
  (github.com/harbor-framework/terminal-bench-2). Good default main framework. Some tasks need x86 and long timeouts.
- **Harness-Bench** (Qihoo360, arXiv 2605.27922) - 274 offline workflow tasks (+26 multimodal); module scores plus
  safety gates (unsafe action = 0); built to compare harnesses with the model fixed (7 harnesses x 10 models,
  20,454 combinations, each run once). Repo has no license: keep tasks private, publish aggregates only.
- **HAL** (Princeton, github.com/princeton-pli/hal-harness) - many benchmarks behind one runner, cost-accuracy focus;
  21,730 rollouts across 9 models and 9 benchmarks (~$40,000). No license listed. Good for reading results.
- **Inspect AI + inspect_evals** (UK AI Security Institute, MIT) - large catalogue of evals with scorers; needs a
  bridge per harness.
- **Own micro-bench** - a small repo with planted bugs and tests; useful as a first hands-on check, not as evidence.

Pick two with different task types and grading (e.g. Terminal-Bench 2.0 + Harness-Bench). Agreement between them
is stronger evidence than either one; disagreement is a finding to explain (task mix, grading, limits).
