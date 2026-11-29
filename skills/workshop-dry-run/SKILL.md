---
name: workshop-dry-run
description: "Run through a workshop as a participant: follow every page in menu order, copy and run each command, compare with the Expected result, time each step, track cost, note confusing wording, and write a pass/fail report. Use for an AWS Workshop Studio workshop (content/<chapter>/<sub>/index.<lang>.md) before an event or after content changes, when the user asks to really test / walk through / 实际测试 / 用用户的方式跑一遍 a workshop. It EXECUTES the steps; for a static audit of files, structure and bilingual parity use workshop-review instead."
---

# Workshop dry run: test a workshop the way a participant uses it

`workshop-review` reads the files. This skill **does the workshop**: it opens the pages in menu order, types each
command into one terminal, waits like a participant, opens the pages the workshop says to open, and writes down
every place where a real participant would get stuck.

## Usage

```
/workshop-dry-run <repo-or-preview-url> [--locale zh|en] [--chapters 05-setup,10-first-evolution] \
                  [--target local|ssm:<instance-id>] [--budget $N]
```

- `<repo-or-preview-url>`: a workshop repo (or a git ref of it), or a preview URL. If only a URL is given, ask for the
  repo too: commands are read from the markdown, the URL is only for screenshots.
- `--locale` (default `en`), `--chapters` (default all), `--target` (default `local`), `--budget` (default $10).
- Extra flags the user may give: `--allow-destructive`, `--optional free|all|none`, `--commit <sha>`.

Scripts (in this folder, `S=~/.claude/skills/workshop-dry-run`):

- `walk.py`: content folder → `plan.json` (pages in menu order, steps, code blocks with a kind each).
- `run_steps.py`: runs the plan in one persistent participant shell; writes `run.json` and the outputs.
- `shots.js`: Playwright screenshots of the preview pages and of viewer pages (with tab clicks).
- `report.py`: plan + run + your `judgments.json` → `report.md` + `report.json`.

## Rules

- **Never edit the workshop repo.** Other people may be editing it. Test a fixed commit from a copy:
  `git -C <repo> archive <sha> | tar -x -C <tmp>/ws`. Write everything under `~/tmp/<name>/dryrun/`.
- **Fresh participant environment.** Never reuse the user's own lab folders. Build a new one by following the
  workshop's own setup (bootstrap/UserData script, setup page) under a temp HOME, for example
  `<tmp>/home/rsi` plus `<tmp>/home/env.sh` with the variables the lab instance would have in `/etc/profile.d`.
  Write that build as a small script next to the output so it can be rerun.
- **Budget.** Pass `--budget`. The runner stops before a Bedrock step whose page cost alert would go over the budget.
  Pricing defaults are Claude Opus 5.5 ($4 in / $20 out per 1M tokens); pass `--price-in/--price-out` for other models.
- **Destructive** blocks (`delete-stack`, `s3 rm`, `rm -rf` on paths outside the lab folder, ...) never run unless the
  user said `--allow-destructive`.
- **No secrets in output.** The runner masks account ids, ARNs, instance ids, IPs, hostnames, model ids (shown as
  `<model-id:matches-env>` when it equals `$BEDROCK_MODEL_ID`) and secret-looking values. Don't quote unmasked values
  in the report either.
- Preview servers listen on `127.0.0.1` only. If the box already uses a port the workshop needs (for example 8080),
  use `--port-map 8080=18080` and say so in the report. That is a harness change, not a workshop finding.

## Steps

### 1. Prepare

```bash
W=~/tmp/<name>/dryrun; mkdir -p $W/out
git -C <repo> archive <sha> | tar -x -C $W/ws          # fixed copy
# preview server from the copy (only if the repo has one; the RSI workshop: scripts/setup.sh, then uvicorn on 127.0.0.1)
# participant env: follow the workshop's bootstrap, e.g. $W/bootstrap-local.sh <ws> <home> <region> <model>
```

### 2. Plan

```bash
python3 $S/walk.py $W/ws --locale zh --chapters <list> --out $W/out/plan.json
```

Read the printed summary and open `plan.json`. Each block has a `kind`:

- `instance`: run in the participant shell.
- `repo`: run in the repo copy (laptop side, e.g. a package script).
- `server`: started in the background. The runner waits for the port, takes a screenshot, and stops it when another
  server needs the same port or at the end.
- `browser`: the page says "open http://127.0.0.1:N": screenshot it.
- `port-forward` / `open-shell`: laptop-side Session Manager commands. On `local` the equivalent is used (the port
  is already local; a fresh login shell). On `ssm:` start the port forward yourself in the background (the real
  laptop step), then screenshot the local port.
- `session`: only `sudo su - ec2-user`. The runner already is the participant user, so the line is dropped.
- `laptop-aws`: AWS CLI on the stack or bucket (create-stack, s3 cp, describe-stacks). This is MANUAL unless the user
  wants real infra.
- `destructive`, `display`: see the rules above. `display` blocks are code excerpts, not commands.

**Check the plan by hand before running it.** Prose-only actions have no code block, so you add them yourself,
marked `"added_by_tester": true`. Examples: "press Ctrl+C and start the visualizer again with the step-2 command",
or tab clicks (`"clicks": "Branching,Performance,List"` on a `browser` block). Keep these edits in a small script
next to the output so the run can be repeated. Also check which mutually exclusive paths the workshop offers (for
example event mode vs self-paced) and which one the target can really do.

### 3. Screenshot the pages

```bash
node $S/shots.js --plan $W/out/plan.json --base http://127.0.0.1:<port> --locale zh --out-dir $W/out/shots/pages --json $W/out/shots/pages.json
```

This catches HTTP errors, broken images and console errors. It also gives you the page as the participant sees it.

### 4. Run

```bash
python3 $S/run_steps.py $W/out/plan.json --out $W/run --target local --home $W/home --env-file $W/home/env.sh \
   --repo $W/ws --budget 12 --optional all --port-map 8080=18080 > $W/run.log 2>&1 &
```

- `--target ssm:<id> --region <r>` runs each block through `aws ssm send-command` as
  `sudo -u ec2-user -H bash -lc` (not `sudo -i`, which expands `$VARS` too early). cwd and exported variables are
  saved on the instance after each block, so `cd` and `source .venv/bin/activate` carry over. (The ssm target
  follows the pattern of `rsi-workshop/tools/stack-check.sh` but has not been run against a live instance yet.)
- `--optional`: `free` (default) runs the `:::expand` blocks that cost nothing; `all` also runs the paid ones.
- A step whose text says "open a second shell" / "再开一个 shell" gets a fresh login shell (cwd and venv are reset),
  just like a participant's new Session Manager tab.
- Use `--pages` / `--only` to rerun one page or step. `--only` starts a fresh shell, so include the earlier
  `source .venv/bin/activate` / `cd` steps of that page, or the step fails with exit 127 (command not found).
  Merge a rerun into the main `run.json` and say so in the report.

Watch `run.log`. Bedrock runs take minutes, so don't poll in a tight loop.

### 5. Judge (you, reading the outputs)

For every step that has a command, an Expected result, or a browser action, read `run/steps/<block>.out|.err`,
`run/servers/*.log`, the `run.json` entry and the screenshots (open the PNGs). Then give it one status:

- **PASS**: the exit code is as the page implies, and every concrete claim in Expected result is in the output.
- **PASS-WITH-NOTES**: it works, but something would slow or confuse a participant: values outside tolerance but
  plausible, an extra warning or traceback in stderr, a step slower than the page says, unclear wording.
- **FAIL**: an error, a wrong exit code, a missing file the page promises, a value clearly wrong, or a screenshot
  that does not show what the page says.
- **BLOCKED**: it could not run because of an earlier failure, the budget, or a missing prerequisite. Say which.
- **MANUAL**: it needs something the target cannot do (console clicks, create-stack on a local target). Say what a
  human must check.

How to compare:

- **Quote the evidence**: 1–3 short output lines per step (masked), in `evidence`.
- **Exact values**: file names, exit codes, `Version: 0.4.1`, fixed outputs of deterministic code (pure-Python
  evaluators, fake LLMs, printed tables). These must match exactly. If not, FAIL.
- **"Values vary run to run"** (LLM-driven runs): check the direction and the claim, not the number. The page's
  numbers are one sample. The result is PASS if it is better than the baseline where the page says so, has the same
  verdict or structure, and stays within about ±10% relative of the page's quoted number, or within the range the
  page gives. Outside that it is PASS-WITH-NOTES, and you note the gap. A wrong direction or a different verdict
  that the page presents as the normal outcome is FAIL, unless the page itself says "your result may differ" for
  that verdict.
- **Time**: compare machine time with the page's Estimated time. Reading time comes on top, so flag a page when
  machine time alone is more than about half of the estimate, and flag a wait the page describes ("about half a
  minute", "3–5 minutes") when it is more than 1.5× slower.
- **Cost**: per page cost against the page's cost alert. Flag a cost more than 1.5× the alert or above its range.
  If a Bedrock call does not log token usage (for example a one-shot check), say "not metered" and estimate it.
- **Wording (B1 reader)**: flag sentences a B1 English (or plain-Chinese) reader would stumble on: long sentences,
  undefined terms, a term that changes name between pages, "it"/"this" with an unclear reference, instructions
  hidden in a paragraph rather than in a numbered step.
- **Check your understanding**: try to answer each question from the page and the outputs only. Note any question
  the page never answers.

Friction list. Record each of these as an issue even when the step passed:

- unclear step: you had to guess what to type or where;
- missing prerequisite: a command depends on something no earlier page set up (a package, a file, a running server,
  an active venv in a new shell);
- wrong path or file name in the text;
- a command needs a value the page never gave (`<stack>`, `<your-bucket>`, an id the participant cannot find);
- a step that is longer than its Estimated time;
- a cost above the alert;
- a prose-only action that a participant can easily miss (you had to add an `added_by_tester` step for it);
- an expected result that does not say what success looks like.

Write `run/judgments.json` (format in `report.py --help`). Rank issues by severity:

- **high**: a participant is stuck or gets a wrong result.
- **medium**: a participant loses minutes or is confused, but can recover.
- **low**: polish.

Every issue has evidence and a concrete fix (the exact text or command to change).

### 6. Report

```bash
python3 $S/report.py --plan $W/out/plan.json --run $W/run/run.json --judgments $W/run/judgments.json --out $W/run \
   --title "<workshop> dry run" --meta "commit <sha>, locale zh, chapters ..."
```

`report.md` has the ranked issue list at the top, then the summary table of pages, then each step with status, time
vs estimate, evidence, screenshot links and fix. `report.json` holds the same data. Tell the user:

- where the report is;
- the top issues in a few short bullets;
- Bedrock cost and wall time;
- what stayed MANUAL.

### 7. Clean up

Stop any server you started: the preview, plus anything left in `run.json` with `alive: true`. Do not delete the
output folder.
