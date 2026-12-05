"""Smoke test: infra, refusal, unequal repeats, off-model rows, scored rows."""
import json, os, subprocess, sys, tempfile
d = tempfile.mkdtemp(); L = os.path.join(d, 'l.jsonl')
rows = []
for t in range(6):
    for h in 'ab':
        rows.append(dict(task=f't{t}', harness=h, started=f'{t}{h}', outcome='completed', verdict='pass' if (h == 'a' or t % 2) else 'fail', served_model='m', tok_in=10, tok_out=1))
rows += [dict(task='t0', harness='a', outcome='infra'),                                          # never graded
         dict(task='t1', harness='a', started='z', outcome='completed', verdict='pass', served_model='m'),  # extra repeat: dropped
         dict(task='t2', harness='b', started='y', outcome='completed', verdict='pass', served_model='other'),  # off-model
         dict(task='r', harness='a', started='1', outcome='completed', verdict='fail', refused=True),
         dict(task='r', harness='b', started='1', outcome='completed', verdict='fail', refused=True),
         dict(task='u', harness='a', started='1', outcome='completed', verdict='pass')]             # only one arm: drops
with open(L, 'w') as f: f.write('\n'.join(json.dumps(r) for r in rows))
here = os.path.dirname(os.path.abspath(__file__))
out = subprocess.run([sys.executable, os.path.join(here, 'analyze.py'), L, d, '--harness', 'a,b', '--model', 'm', '--price', '4,20,5,0.4', '--boot', '500'], check=True, capture_output=True, text=True).stdout
s = json.loads(out)
assert s['tasks'] == 6 and s['refusal_tasks'] == ['r'] and s['off_model_rows_dropped'] == 1, s
assert s['harness']['a']['score'] == 1.0 and s['harness']['b']['score'] == 0.5 and s['harness']['a']['rank'] == 1
assert s['harness']['a']['counts']['infra_excluded'] == 1 and s['pairwise']['a-b']['diff'] == 0.5 and s['pairwise']['b-a']['diff'] == -0.5
# scored framework
with open(L, 'w') as f: f.write('\n'.join(json.dumps(dict(task=f't{t}', harness=h, started=str(t), outcome='completed', score=(.8 if h == 'a' else .6))) for t in range(4) for h in 'ab'))
s = json.loads(subprocess.run([sys.executable, os.path.join(here, 'analyze.py'), L, d, '--harness', 'a,b', '--boot', '200'], check=True, capture_output=True, text=True).stdout)
assert abs(s['pairwise']['a-b']['diff'] - .2) < 1e-9 and s['harness']['a']['counts']['pass'] == 0
# agent_error without verdict counts as 0; ceiling that passes counts as pass; cost per trial
rows = [dict(task='x', harness='a', started='1', outcome='agent_error', tok_in=10, tok_out=1),
        dict(task='x', harness='b', started='1', outcome='ceiling', verdict='pass', tok_in=10, tok_out=1),
        dict(task='x', harness='a', started='2', outcome='running')]
with open(L, 'w') as f: f.write('\n'.join(json.dumps(r) for r in rows))
s = json.loads(subprocess.run([sys.executable, os.path.join(here, 'analyze.py'), L, d, '--harness', 'a,b', '--price', '4,20,5,0.4', '--boot', '100'], check=True, capture_output=True, text=True).stdout)
assert s['harness']['a']['score'] == 0.0 and s['harness']['a']['counts']['agent_error'] == 1 and s['rows_without_final_outcome'] == 1
assert s['harness']['b']['counts']['ceiling_but_passing'] == 1 and abs(s['harness']['a']['cost_per_trial_usd'] - 60e-6) < 1e-12
assert subprocess.run([sys.executable, os.path.join(here, 'analyze.py'), L, d, '--harness', 'a,b', '--price', '4,20'], capture_output=True).returncode != 0
print('ok')
