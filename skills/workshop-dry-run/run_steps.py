#!/usr/bin/env python3
"""Run the plan from walk.py like a participant: one persistent bash session, per-step timeout, captured output.

    python3 run_steps.py plan.json --out OUT --target local --home <participant-HOME> --env-file <env.sh> \
        [--repo <workshop-repo>] [--budget 12] [--optional free|all|none] [--port-map 8080=18080] \
        [--shots-base-url http://127.0.0.1] [--pages a,b] [--only <step-or-block-id,...>] [--allow-destructive]
    python3 run_steps.py plan.json --out OUT --target ssm:i-0123456789abcdef0 --region ap-northeast-1 ...

Targets
  local          bash --login under env -i with HOME=<participant-HOME> (a participant-like box); --env-file is
                 sourced first, like /etc/profile.d on the lab instance. `cd`, `source`, exports carry over.
  ssm:<id>       each block goes through `aws ssm send-command` as ec2-user with `sudo -u ec2-user -H bash -lc`
                 (not `sudo -i`, which expands $VARS too early). cwd and exported vars are saved in
                 ~/.dryrun/{cwd,env} on the instance after each block and restored before the next one.
What it writes (all output masked: account ids, ARNs, instance ids, IPs, hostnames, model ids, secrets):
  OUT/steps/<block>.sh|.out|.err   OUT/servers/<block>.log   OUT/shots/<block>*.png   OUT/run.json
Budget: Bedrock spend is counted from `LLM Token Usage ... prompt_tokens=N, completion_tokens=M` lines (and
inputTokens/outputTokens) in step output and in <--output dir>/logs/*.log; a Bedrock block whose est_cost would
push spend over --budget is not run (BLOCKED-BUDGET) and the run stops.
"""
import argparse, base64, json, os, queue, re, shlex, signal, socket, subprocess, sys, threading, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
MARK = "__DRYRUN_DONE__"
USAGE_RES = [re.compile(r"prompt_tokens=(\d+),\s*completion_tokens=(\d+)"),
             re.compile(r"tokens: \d+ \(prompt: (\d+), completion: (\d+)\)"),   # OpenEvolve per-iteration line
             re.compile(r'"?inputTokens"?\s*[:=]\s*(\d+).{0,80}?"?outputTokens"?\s*[:=]\s*(\d+)')]


# ---------------------------------------------------------------- masking
class Masker:
    def __init__(self, home=None, secrets=(), model_id=None):
        self.home, self.secrets, self.model_id = home, [s for s in secrets if s and len(s) >= 6], model_id
        self.host = socket.gethostname()

    def __call__(self, text):
        if not text:
            return text
        for s in self.secrets:
            text = text.replace(s, "<secret>")
        text = re.sub(r"\b(AKIA|ASIA)[A-Z0-9]{16}\b", "<aws-key-id>", text)
        # env-style NAME=value, JSON "name": "value", Bearer tokens (not code like `query_tokens: List[str]`)
        text = re.sub(r"\b([A-Z0-9_]*(SECRET|TOKEN|PASSWORD|API_KEY|ACCESS_KEY)[A-Z0-9_]*\s*=\s*)['\"]?[^\s'\"]{8,}", r"\1<secret>", text)
        text = re.sub(r"(?i)(\"[\w-]*(secret|token|password|api[_-]?key)[\w-]*\"\s*:\s*\")[^\"]{8,}\"", r'\1<secret>"', text)
        text = re.sub(r"(?i)\b(aws_secret_access_key|aws_session_token)(\s*[=:]\s*)\S+", r"\1\2<secret>", text)
        text = re.sub(r"(?i)\bBearer\s+[\w.~+/-]{16,}=*", "Bearer <secret>", text)
        text = re.sub(r"arn:aws[\w-]*:[\w-]*:[\w-]*:\d{12}:[^\s\"',]+", "<arn>", text)
        text = re.sub(r"(?<!\d)\d{12}(?!\d)", "<account-id>", text)
        text = re.sub(r"\bi-[0-9a-f]{8,17}\b", "<instance-id>", text)
        text = re.sub(r"\bip-\d+-\d+-\d+-\d+(\.[\w.-]+)?", "<hostname>", text)
        text = re.sub(r"[\w-]+\.compute(-\d)?\.internal", "<hostname>", text)
        if self.host and len(self.host) > 3:
            text = text.replace(self.host, "<hostname>")
        text = re.sub(r"\b(?!127\.0\.0\.1\b)(?!0\.0\.0\.0\b)(\d{1,3}\.){3}\d{1,3}\b", "<ip>", text)

        def model(m):
            return "<model-id:matches-env>" if self.model_id and m.group(0) == self.model_id else "<model-id>"
        text = re.sub(r"\b(us|eu|jp|apac|au|global|ca)\.anthropic\.[\w.:-]+|\banthropic\.claude-[\w.:-]+", model, text)
        if self.home:
            text = text.replace(self.home, "~")
        return text


# ---------------------------------------------------------------- sessions
class LocalSession:
    def __init__(self, home, env_file, path_env, log):
        self.home, self.env_file, self.path_env, self.log = home, env_file, path_env, log
        self.proc = None
        self.start()

    def start(self):
        if self.proc and self.proc.poll() is None:
            self.close()
        env = ["env", "-i", f"HOME={self.home}", f"USER={os.environ.get('USER', 'ec2-user')}",
               f"LOGNAME={os.environ.get('USER', 'ec2-user')}", "LANG=C.UTF-8", "TERM=dumb", f"PATH={self.path_env}",
               f"SHELL=/bin/bash"]
        self.proc = subprocess.Popen(env + ["bash", "--login"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, cwd=self.home, text=True, bufsize=1,
                                     start_new_session=True)
        self.q = queue.Queue()
        threading.Thread(target=self._reader, daemon=True).start()
        if self.env_file:
            self.run_script(f"source {shlex.quote(self.env_file)}", None, None, 60)

    def _reader(self):
        for line in self.proc.stdout:
            self.q.put(line)
        self.q.put(None)

    def _children(self, pid):
        out = subprocess.run(["ps", "-o", "pid=", "--ppid", str(pid)], capture_output=True, text=True).stdout.split()
        kids = [int(x) for x in out]
        for k in list(kids):
            kids += self._children(k)
        return kids

    def run_script(self, script, out_path, err_path, timeout):
        """Source `script` (text) in the session; return (rc, seconds, timed_out, cwd)."""
        tmp = Path(self.home) / ".dryrun-step.sh"
        tmp.write_text(script + "\n", encoding="utf-8")
        o = shlex.quote(str(out_path)) if out_path else "/dev/null"
        e = shlex.quote(str(err_path)) if err_path else "/dev/null"
        t0 = time.time()
        self.proc.stdin.write(f"{{ source {shlex.quote(str(tmp))} ; }} > {o} 2> {e} < /dev/null; "
                              f"echo \"{MARK} $? ${{VIRTUAL_ENV:+venv}}${{VIRTUAL_ENV:-novenv}} $(pwd)\"\n")
        self.proc.stdin.flush()
        timed_out = False
        deadline = t0 + timeout
        while True:
            try:
                line = self.q.get(timeout=max(0.1, deadline - time.time()))
            except queue.Empty:
                timed_out = True
                for k in self._children(self.proc.pid):
                    try:
                        os.kill(k, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                deadline = time.time() + 30
                continue
            if line is None:
                return (None, time.time() - t0, timed_out, None)  # session died (e.g. `exit`)
            if line.startswith(MARK):
                _, rc, venv, cwd = line.rstrip("\n").split(" ", 3)
                self.venv = venv.startswith("venv")
                return (int(rc), time.time() - t0, timed_out, cwd)

    def start_server(self, prefix, line, log_path):
        """Run prefix lines in the session, then the server line detached (inherits cwd and exported env)."""
        if prefix.strip():
            r = self.run_script(prefix, str(log_path) + ".prefix.out", str(log_path) + ".prefix.err", 120)
            if r[0] not in (0,):
                return None, r
        pidf = Path(self.home) / ".dryrun-server.pid"
        script = (f"setsid bash -c {shlex.quote(line)} > {shlex.quote(str(log_path))} 2>&1 < /dev/null & "
                  f"echo $! > {shlex.quote(str(pidf))}")
        r = self.run_script(script, None, None, 30)
        return int(pidf.read_text().strip()), r

    def port_open(self, port):
        with socket.socket() as s:
            s.settimeout(1)
            return s.connect_ex(("127.0.0.1", port)) == 0

    def alive(self, pid):
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False

    def stop_server(self, pid):
        try:
            os.killpg(pid, signal.SIGINT)  # like Ctrl+C
            time.sleep(2)
            os.killpg(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def close(self):
        try:
            self.proc.stdin.close()
            os.killpg(self.proc.pid, signal.SIGKILL)
        except Exception:
            pass


class SsmSession:
    """Emulates one terminal over SSM send-command: cwd and exported env are saved between blocks."""
    WRAP = ('S=$HOME/.dryrun; mkdir -p $S; cd "$(cat $S/cwd 2>/dev/null || echo $HOME)"; '
            '[ -f $S/env ] && source $S/env; echo {b64} | base64 -d > $S/step.sh; '
            '{{ source $S/step.sh ; }} < /dev/null; rc=$?; pwd > $S/cwd; export -p > $S/env; exit $rc')

    def __init__(self, iid, region, env_file, log):
        self.iid, self.region, self.env_file, self.log = iid, region, env_file, log
        self.start()

    def _send(self, inner, timeout):
        cmd = "cd /home/ec2-user && sudo -u ec2-user -H bash -lc " + shlex.quote(inner)
        cid = subprocess.run(["aws", "ssm", "send-command", "--region", self.region, "--instance-ids", self.iid,
                              "--document-name", "AWS-RunShellScript", "--timeout-seconds", str(int(timeout)),
                              "--parameters", json.dumps({"commands": [cmd], "executionTimeout": [str(int(timeout))]}),
                              "--query", "Command.CommandId", "--output", "text"],
                             capture_output=True, text=True, check=True).stdout.strip()
        t0 = time.time()
        while True:
            time.sleep(3)
            r = subprocess.run(["aws", "ssm", "get-command-invocation", "--region", self.region, "--command-id", cid,
                                "--instance-id", self.iid, "--output", "json"], capture_output=True, text=True)
            if r.returncode:
                continue
            inv = json.loads(r.stdout)
            if inv["Status"] in ("Pending", "InProgress", "Delayed"):
                continue
            return inv, time.time() - t0

    def start(self):
        self._send('rm -rf $HOME/.dryrun', 60)
        if self.env_file:
            self.run_script(f"source {shlex.quote(self.env_file)}", None, None, 60)

    def run_script(self, script, out_path, err_path, timeout):
        b64 = base64.b64encode(script.encode()).decode()
        inv, secs = self._send(self.WRAP.format(b64=b64), timeout)
        if out_path:
            Path(out_path).write_text(inv.get("StandardOutputContent", ""), encoding="utf-8")
            Path(err_path).write_text(inv.get("StandardErrorContent", ""), encoding="utf-8")
        cwd = self._send("cat $HOME/.dryrun/cwd", 30)[0].get("StandardOutputContent", "").strip()
        return (inv.get("ResponseCode"), secs, inv["Status"] == "TimedOut", cwd)

    def start_server(self, prefix, line, log_path):
        script = (prefix + "\n" if prefix.strip() else "") + \
            f"nohup setsid bash -c {shlex.quote(line)} > $HOME/.dryrun/srv.log 2>&1 < /dev/null & echo $! > $HOME/.dryrun/srv.pid"
        r = self.run_script(script, None, None, 120)
        pid = self._send("cat $HOME/.dryrun/srv.pid", 30)[0].get("StandardOutputContent", "").strip()
        self._log_path = log_path
        return (int(pid) if pid.isdigit() else None), r

    def port_open(self, port):
        inv, _ = self._send(f"(exec 3<>/dev/tcp/127.0.0.1/{port}) 2>/dev/null && echo OPEN", 30)
        if getattr(self, "_log_path", None):
            Path(self._log_path).write_text(self._send("cat $HOME/.dryrun/srv.log", 30)[0]
                                            .get("StandardOutputContent", ""), encoding="utf-8")
        return "OPEN" in inv.get("StandardOutputContent", "")

    def alive(self, pid):
        return "ALIVE" in self._send(f"kill -0 {pid} 2>/dev/null && echo ALIVE", 30)[0].get("StandardOutputContent", "")

    def stop_server(self, pid):
        self._send(f"kill -INT -- -{pid} 2>/dev/null; sleep 2; kill -KILL -- -{pid} 2>/dev/null; true", 30)

    def close(self):
        pass


# ---------------------------------------------------------------- helpers
def remap(code, pmap):
    for a, b in pmap.items():
        code = re.sub(rf"(--port[ =]){a}\b", rf"\g<1>{b}", code)
        code = re.sub(rf"(127\.0\.0\.1|localhost):{a}\b", rf"\1:{b}", code)
        code = re.sub(rf'(localPortNumber"?\s*:\s*\[?"?){a}\b', rf"\g<1>{b}", code)
    return code


TOTAL_RE = re.compile(r"Total LLM Token Usage.*?prompt_tokens=(\d+), completion_tokens=(\d+)")


def usage_from(text):
    """(input, output) tokens. A plugin summary line ("Total LLM Token Usage (N calls)") wins over per-call lines."""
    tot = TOTAL_RE.findall(text or "")
    if tot:
        return sum(int(x) for x, _ in tot), sum(int(y) for _, y in tot)
    pi = po = 0
    for rx in USAGE_RES:
        for m in rx.finditer(text or ""):
            pi += int(m.group(1)); po += int(m.group(2))
        if pi or po:
            break
    return pi, po


def tail(text, n=40):
    lines = (text or "").splitlines()
    return "\n".join(lines[-n:])


def shoot(url, png, clicks=None, wait=1500):
    cmd = ["node", str(HERE / "shots.js"), "--url", url, "--out", str(png), "--wait", str(wait)]
    if clicks:
        cmd += ["--click", clicks]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except Exception:
        return {"error": (r.stderr or r.stdout)[-500:]}


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("plan")
    ap.add_argument("--out", required=True)
    ap.add_argument("--target", default="local")
    ap.add_argument("--home", help="participant HOME for --target local")
    ap.add_argument("--env-file", help="sourced first in every new shell (like /etc/profile.d on the lab instance)")
    ap.add_argument("--path", default="/usr/local/bin:/usr/bin:/bin:/usr/local/sbin:/usr/sbin",
                    help="PATH of the fresh local login shell")
    ap.add_argument("--repo", help="workshop repo copy for `repo` blocks (default: plan workshop_root)")
    ap.add_argument("--region", default=os.environ.get("AWS_REGION", "us-west-2"), help="for --target ssm:")
    ap.add_argument("--budget", type=float, default=10.0, help="max Bedrock spend in USD")
    ap.add_argument("--price-in", type=float, default=4.0, help="USD per 1M input tokens (Claude Opus 5.5: 4)")
    ap.add_argument("--price-out", type=float, default=20.0, help="USD per 1M output tokens (Claude Opus 5.5: 20)")
    ap.add_argument("--optional", choices=["free", "all", "none"], default="free",
                    help="blocks inside :::expand: run free ones (default), all (incl. Bedrock), or none")
    ap.add_argument("--allow-destructive", action="store_true")
    ap.add_argument("--timeout", type=int, default=900, help="per block, seconds")
    ap.add_argument("--bedrock-timeout", type=int, default=2400)
    ap.add_argument("--server-timeout", type=int, default=180, help="seconds to wait for a server port")
    ap.add_argument("--port-map", default="", help="e.g. 8080=18080 when the box already uses 8080")
    ap.add_argument("--shots-base-url", default="http://127.0.0.1", help="screenshot servers at <base>:<port>/ ('' = off)")
    ap.add_argument("--pages", default="", help="only these page ids (comma list)")
    ap.add_argument("--only", default="", help="only these step or block ids (comma list)")
    a = ap.parse_args()

    plan = json.loads(Path(a.plan).read_text(encoding="utf-8"))
    out = Path(a.out).expanduser().resolve()
    for d in ("steps", "servers", "shots"):
        (out / d).mkdir(parents=True, exist_ok=True)
    pmap = dict(kv.split("=") for kv in a.port_map.split(",") if kv)
    pmap = {int(k): int(v) for k, v in pmap.items()}
    repo = a.repo or plan["workshop_root"]

    env_vals = {}
    if a.env_file and Path(a.env_file).is_file():
        for m in re.finditer(r"^\s*(?:export\s+)?(\w+)=['\"]?([^'\"\n]*)", Path(a.env_file).read_text(), re.M):
            env_vals[m.group(1)] = m.group(2)
    secrets = [v for k, v in env_vals.items() if re.search(r"KEY|SECRET|TOKEN|PASSWORD", k)]
    mask = Masker(home=a.home if a.target == "local" else None, secrets=secrets, model_id=env_vals.get("BEDROCK_MODEL_ID"))

    def log(msg):
        print(time.strftime("%H:%M:%S"), msg, flush=True)

    if a.target == "local":
        if not a.home:
            sys.exit("--home is needed for --target local")
        a.home = str(Path(a.home).expanduser().resolve())
        mask.home = a.home
        sess = LocalSession(a.home, a.env_file, a.path, log)
        repo_sess = None
    elif a.target.startswith("ssm:"):
        sess = SsmSession(a.target[4:], a.region, a.env_file, log)
        repo_sess = None
    else:
        sys.exit("target must be local or ssm:<instance-id>")

    only = set(x for x in a.only.split(",") if x)
    pages_f = set(x for x in a.pages.split(",") if x)
    run = {"target": a.target if a.target == "local" else "ssm:<instance-id>", "started": time.strftime("%Y-%m-%d %H:%M:%S"),
           "budget": a.budget, "prices": [a.price_in, a.price_out], "port_map": pmap, "optional": a.optional,
           "blocks": {}, "pages": {}, "spend": 0.0, "tokens": [0, 0], "stopped": None}
    servers = {}   # port -> {pid, block}
    t_run = time.time()

    def save():
        run["wall_seconds"] = round(time.time() - t_run, 1)
        (out / "run.json").write_text(json.dumps(run, ensure_ascii=False, indent=1), encoding="utf-8")

    for page in plan["pages"]:
        if pages_f and page["id"] not in pages_f:
            continue
        pr = run["pages"].setdefault(page["id"], {"machine_seconds": 0.0, "cost": 0.0})
        for step in page["steps"]:
            if only and step["id"] not in only and not any(b["id"] in only for b in step["blocks"]):
                continue
            if step.get("new_shell") and a.target == "local" and step["blocks"]:
                log(f"{step['id']}: page says open a new shell -> fresh login shell")
                sess.start()
            for b in step["blocks"]:
                if only and b["id"] not in only and step["id"] not in only:
                    continue
                bid = b["id"]
                fn = re.sub(r"[^\w.-]+", "_", bid)
                res = {"page": page["id"], "step": step["id"], "kind": b["kind"], "optional": b["optional"]}
                run["blocks"][bid] = res
                code = remap("\n".join(l for l in b["code"].splitlines() if l not in b.get("dropped_lines", [])), pmap)
                if b.get("dropped_lines"):
                    res["note"] = "dropped user-switch lines (runner already is the participant): " + "; ".join(b["dropped_lines"])
                if b["kind"] == "display":
                    res["status"] = "SKIPPED-DISPLAY"; continue
                if b["optional"] and (a.optional == "none" or (a.optional == "free" and b.get("bedrock"))):
                    res["status"] = "SKIPPED-OPTIONAL"; continue
                if b["kind"] == "destructive" and not a.allow_destructive:
                    res["status"] = "SKIPPED-DESTRUCTIVE"; continue
                if b["kind"] == "laptop-aws":
                    res["status"] = "MANUAL"; res["note"] = b["reason"] + (f"; placeholders {b.get('placeholders')}" if b.get("placeholders") else "")
                    continue
                if b["kind"] == "session":
                    res["status"] = "LOCAL-EQUIV"; res["note"] = b["reason"]; continue
                if b["kind"] == "open-shell":
                    if a.target == "local":
                        sess.start()
                    res["status"] = "LOCAL-EQUIV"; res["note"] = "opened a fresh login shell instead of aws ssm start-session"
                    continue
                if b["kind"] == "port-forward":
                    lp = b.get("local_port") or 8080
                    lp = pmap.get(lp, lp)
                    ok = sess.port_open(lp) if a.target == "local" else None
                    res["status"] = "LOCAL-EQUIV"
                    res["note"] = (f"server already on this box: 127.0.0.1:{lp} {'is open' if ok else 'is NOT open'}"
                                   if a.target == "local" else "start the port forward yourself (see SKILL.md)")
                    res["port_open"] = ok
                    continue
                if b["kind"] == "browser":
                    url = remap(b["url"], pmap)
                    if not a.shots_base_url:
                        res["status"] = "MANUAL"; res["note"] = "screenshots are off"; continue
                    res.update(status="RAN", url=url, shot=shoot(url, out / "shots" / f"{fn}.png", b.get("clicks") or None))
                    log(f"{bid}: browser {url} -> {res['shot'].get('status')} {res['shot'].get('error', '')}")
                    save(); continue
                if b.get("bedrock"):
                    est = b.get("est_cost") or 2.0
                    if run["spend"] + est > a.budget:
                        res["status"] = "BLOCKED-BUDGET"
                        res["note"] = f"spent ${run['spend']:.2f} + estimate ${est:.2f} > budget ${a.budget:.2f}"
                        run["stopped"] = f"budget before {bid}"
                        log(f"{bid}: BLOCKED by budget"); save()
                        sess.close(); return 3
                (out / "steps" / f"{fn}.sh").write_text(mask(code) + "\n", encoding="utf-8")
                op, ep = out / "steps" / f"{fn}.out", out / "steps" / f"{fn}.err"

                if b["kind"] == "server":
                    port = pmap.get(b["port"], b["port"])
                    if port in servers:
                        prev = servers.pop(port)
                        if sess.alive(prev["pid"]):
                            sess.stop_server(prev["pid"])
                            res["note"] = f"stopped the earlier server on {port} first ({prev['block']}), like Ctrl+C"
                        for _ in range(15):  # the killed process may hold the socket for a moment
                            if not sess.port_open(port):
                                break
                            time.sleep(1)
                    if a.target == "local" and sess.port_open(port):
                        res["status"] = "PORT-BUSY"; res["note"] = f"port {port} already used on this box (use --port-map)"
                        continue
                    lines = code.splitlines()
                    idx = next(i for i, l in enumerate(lines) if remap(b["server_line"], pmap) in l.strip())
                    prefix, line = "\n".join(lines[:idx]), lines[idx].strip()
                    logp = out / "servers" / f"{fn}.log"
                    t0 = time.time()
                    pid, r = sess.start_server(prefix, line, logp)
                    if pid is None:
                        res.update(status="RAN", rc=r[0], seconds=round(time.time() - t0, 1), server="prefix failed")
                        continue
                    ready = None
                    while time.time() - t0 < a.server_timeout:
                        if sess.port_open(port):
                            ready = time.time() - t0; break
                        if not sess.alive(pid):
                            break
                        time.sleep(1)
                    time.sleep(1)
                    res.update(status="RAN", kind="server", port=port, seconds=round(time.time() - t0, 1),
                               ready_seconds=round(ready, 1) if ready else None, alive=sess.alive(pid))
                    servers[port] = {"pid": pid, "block": bid}
                    if ready and a.shots_base_url:
                        res["shot"] = shoot(f"{a.shots_base_url}:{port}/", out / "shots" / f"{fn}.png")
                    srv_log = logp.read_text(encoding="utf-8", errors="replace") if logp.exists() else ""
                    logp.write_text(mask(srv_log), encoding="utf-8")
                    res["log_tail"] = mask(tail(srv_log, 25))
                    if "prefix" in str(r):
                        pass
                    pr["machine_seconds"] += res["seconds"]
                    log(f"{bid}: server on {port} ready={res['ready_seconds']}s alive={res['alive']}")
                    save(); continue

                timeout = a.bedrock_timeout if b.get("bedrock") else a.timeout
                if b["kind"] == "repo":
                    rs = LocalSession(str(Path(a.home or os.environ["HOME"])), None, os.environ["PATH"], log)
                    rs.run_script(f"cd {shlex.quote(repo)}", None, None, 30)
                    rc, secs, to, cwd = rs.run_script(code, op, ep, timeout)
                    rs.close()
                else:
                    log(f"{bid}: running ({'Bedrock, ' if b.get('bedrock') else ''}timeout {timeout}s)")
                    rc, secs, to, cwd = sess.run_script(code, op, ep, timeout)
                    if rc is None:
                        res["note"] = (res.get("note", "") + " shell exited; restarted a fresh login shell").strip()
                        sess.start()
                so = op.read_text(encoding="utf-8", errors="replace") if op.exists() else ""
                se = ep.read_text(encoding="utf-8", errors="replace") if ep.exists() else ""
                # token usage: step output plus <--output dir>/logs/*.log written during this block
                pi, po = usage_from(so + "\n" + se) if b.get("bedrock") else (0, 0)  # fake LLMs print usage too
                m = re.search(r"--output\s+(\S+)", code)
                if b.get("bedrock") and m and not (pi or po) and cwd and a.target == "local":
                    d = Path(cwd) / m.group(1) / "logs"
                    for f in sorted(d.glob("*.log")) if d.is_dir() else []:
                        if f.stat().st_mtime >= time.time() - secs - 5:
                            x, y = usage_from(f.read_text(encoding="utf-8", errors="replace"))
                            pi += x; po += y
                cost = pi / 1e6 * a.price_in + po / 1e6 * a.price_out
                run["spend"] += cost; run["tokens"][0] += pi; run["tokens"][1] += po
                pr["cost"] += cost; pr["machine_seconds"] += secs
                op.write_text(mask(so), encoding="utf-8"); ep.write_text(mask(se), encoding="utf-8")
                res.update(status="TIMEOUT" if to else "RAN", rc=rc, seconds=round(secs, 1),
                           cwd=mask(cwd), venv_active=getattr(sess, "venv", None), tokens=[pi, po], cost=round(cost, 4),
                           stdout_tail=mask(tail(so)), stderr_tail=mask(tail(se, 25)),
                           stdout_lines=len(so.splitlines()), stderr_lines=len(se.splitlines()))
                log(f"{bid}: rc={rc} {secs:.1f}s" + (f" ${cost:.3f} (total ${run['spend']:.2f})" if cost else ""))
                save()
    for port, s in servers.items():
        sess.stop_server(s["pid"])
        log(f"stopped server on {port} ({s['block']})")
    sess.close()
    run["spend"] = round(run["spend"], 4)
    save()
    log(f"done: Bedrock ${run['spend']:.2f}, tokens in/out {run['tokens']}, wall {run['wall_seconds']}s -> {out/'run.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
