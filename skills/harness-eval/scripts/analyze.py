#!/usr/bin/env python3
"""Harness comparison analysis. Reads ONLY a per-trial ledger (JSON lines, see templates/ledger.schema.md).

usage: analyze.py LEDGER OUTDIR --harness a,b,c [--model ID] [--price in,out,cw,cr] [--seed 0] [--boot 10000]
  --model  model-id gate: rows whose served_model is set and differs are dropped (counted)
  --price  USD per million tokens: input, output, cache write, cache read (one sheet for every arm)
writes OUTDIR/analysis.json and OUTDIR/summary.json; prints summary.

Rules: infra rows never graded; equal repeats per task (first k by start time, k = min over arms; k = 0 drops the
task); tasks where every used trial of every arm is `refused` leave the main comparison (sensitivity: counted as 0);
trial value = 1/0 from verdict, or `score` when present; task value = mean over repeats; arm score = mean over tasks;
95% CI = task bootstrap; pairwise = paired bootstrap of per-task difference + sign-flip permutation test
(exact when <= 16 non-zero differences, else Monte Carlo with the +1 correction).
Per-trial means (cost, time, tokens) are over trials, not tasks."""
import argparse, collections, itertools, json, os, random, statistics as st, sys

ap = argparse.ArgumentParser()
ap.add_argument('ledger'); ap.add_argument('outdir')
ap.add_argument('--harness', required=True)
ap.add_argument('--price', default=None); ap.add_argument('--model', default=None)
ap.add_argument('--seed', type=int, default=0); ap.add_argument('--boot', type=int, default=10000)
A = ap.parse_args()
H = A.harness.split(',')
if A.price and len(A.price.split(',')) != 4: ap.error('--price needs 4 numbers: in,out,cw,cr')
P = dict(zip(('in', 'out', 'cw', 'cr'), map(float, A.price.split(',')))) if A.price else None
with open(A.ledger, encoding='utf-8') as f: rows = [json.loads(l) for l in f if l.strip()]
is_off = lambda r: bool(A.model and r.get('served_model') and r['served_model'] != A.model)
off_model = [r for r in rows if is_off(r)]
rows = [r for r in rows if not is_off(r)]
rng = random.Random(A.seed)


def val(r):
    if r.get('score') is not None: return float(r['score'])
    return 1.0 if r.get('verdict') == 'pass' else 0.0


FINAL = ('completed', 'ceiling', 'agent_error')


def graded(r):
    # every finished non-infra trial is graded; one with no verdict/score (e.g. agent_error, ceiling) counts as 0 (val)
    return r.get('outcome') in FINAL


no_start = sum(1 for r in rows if graded(r) and not r.get('started'))
not_final = sum(1 for r in rows if r.get('outcome') not in FINAL + ('infra',))
if not_final: print(f'warning: {not_final} rows have no final outcome (running, missing or unknown) and are not scored', file=sys.stderr)


def price(r): return sum((r.get('tok_' + k) or 0) * P[k] for k in P) / 1e6 if P else None


by = collections.defaultdict(lambda: collections.defaultdict(list))
for r in sorted((r for r in rows if graded(r) and r.get('harness') in H), key=lambda r: (r.get('started') or '', int(r.get('repeat') or 0))):
    by[r['task']][r['harness']].append(r)
k_of = {t: min(len(by[t][h]) for h in H) for t in by}
used = {t: {h: by[t][h][:k] for h in H} for t, k in k_of.items() if k > 0}
refusal = sorted(t for t in used if all(r.get('refused') for h in H for r in used[t][h]))
main = sorted(t for t in used if t not in refusal)


def boot(v):
    n = A.boot; m = sorted(sum(rng.choice(v) for _ in v) / len(v) for _ in range(n))
    return [m[int(.025 * n)], m[int(.975 * n) - 1]]


def perm(d, n=100000):
    obs = abs(sum(d)); nz = [x for x in d if abs(x) > 1e-12]
    if not nz: return 1.0
    if len(nz) <= 16:
        c = t = 0
        for s in itertools.product((1, -1), repeat=len(nz)):
            t += 1; c += abs(sum(a * b for a, b in zip(nz, s))) >= obs - 1e-12
        return c / t
    return (sum(abs(sum(x * rng.choice((1, -1)) for x in nz)) >= obs - 1e-12 for _ in range(n)) + 1) / (n + 1)


def tv(t, h, zero=False):
    v = used[t][h]; return 0.0 if zero else st.mean(val(r) for r in v)


def block(T, zero=()):
    res = {'n_tasks': len(T), 'harness': {}, 'pairs': {}}
    for h in H:
        v = [tv(t, h, t in zero) for t in T]
        res['harness'][h] = {'score': st.mean(v) if v else None, 'ci95': boot(v) if v else None}
    for a, b in itertools.combinations(H, 2):
        d = [tv(t, a, t in zero) - tv(t, b, t in zero) for t in T]
        x = {'diff': st.mean(d) if d else None, 'ci95': boot(d) if d else None, 'p': perm(d) if d else None,
             'tasks_a_better': sum(v > 0 for v in d), 'tasks_b_better': sum(v < 0 for v in d)}
        res['pairs'][f'{a}-{b}'] = x
        res['pairs'][f'{b}-{a}'] = {'diff': -x['diff'] if d else None, 'ci95': [-x['ci95'][1], -x['ci95'][0]] if d else None,
                                    'p': x['p'], 'tasks_a_better': x['tasks_b_better'], 'tasks_b_better': x['tasks_a_better']}
    order = sorted(H, key=lambda h: -(res['harness'][h]['score'] or 0))
    for i, h in enumerate(order): res['harness'][h]['rank'] = i + 1
    return res


M = block(main)
S = block(sorted(main + refusal), zero=set(refusal))
summary = {'tasks': len(main), 'off_model_rows_dropped': len(off_model), 'graded_rows_without_started': no_start, 'rows_without_final_outcome': not_final, 'refusal_tasks': refusal, 'price_per_M': P, 'harness': {}, 'pairwise': {}}
for h in H:
    hr = [r for t in main for r in used[t][h]]
    allh = [r for r in rows if r.get('harness') == h]
    oc = {'pass': sum(val(r) >= 1 for r in hr),
          'wrong_answer': sum(r.get('outcome') == 'completed' and val(r) < 1 for r in hr),
          'ceiling': sum(r.get('outcome') == 'ceiling' for r in hr),
          'ceiling_but_passing': sum(r.get('outcome') == 'ceiling' and val(r) >= 1 for r in hr),
          'agent_error': sum(r.get('outcome') == 'agent_error' for r in hr),
          'infra_excluded': sum(r.get('outcome') == 'infra' for r in allh)}
    mean = lambda f: st.mean(f(r) for r in hr) if hr else None
    tok = lambda r: sum(r.get('tok_' + k) or 0 for k in ('in', 'cw', 'cr', 'out'))
    summary['harness'][h] = {
        'score': M['harness'][h]['score'], 'ci95': M['harness'][h]['ci95'], 'rank': M['harness'][h]['rank'],
        'trials': len(hr), 'counts': oc,
        'cost_per_trial_usd': mean(price) if P else None,
        'cost_total_usd_all_rows': round(sum(price(r) for r in allh), 2) if P else None,
        'time_per_trial_s': mean(lambda r: r.get('agent_wall_s') or 0),
        'tokens_per_trial': mean(tok),
        'cache_read_share': sum(r.get('tok_cr') or 0 for r in hr) / max(1, sum((r.get('tok_in') or 0) + (r.get('tok_cw') or 0) + (r.get('tok_cr') or 0) for r in hr)),
        'model_ids': sorted({r.get('served_model') for r in hr if r.get('served_model')})}
for k, v in M['pairs'].items():
    summary['pairwise'][k] = {'diff': v['diff'], 'lo': v['ci95'][0] if v['ci95'] else None,
                              'hi': v['ci95'][1] if v['ci95'] else None, 'p': v['p']}
os.makedirs(A.outdir, exist_ok=True)
with open(os.path.join(A.outdir, 'analysis.json'), 'w') as f:
    json.dump({'rows': len(rows), 'off_model_rows_dropped': len(off_model), 'tasks_seen': len(by), 'main': M,
               'sensitivity_refusals_as_zero': S, 'dropped_unequal': sorted(t for t, k in k_of.items() if k == 0)}, f, indent=1)
with open(os.path.join(A.outdir, 'summary.json'), 'w', encoding='utf-8') as f:
    json.dump(summary, f, indent=1, ensure_ascii=False)
print(json.dumps(summary, indent=1, ensure_ascii=False))
