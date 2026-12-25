"""Exercise network budget boundaries and v2 transfers without a mobile network."""
import argparse
import concurrent.futures
import json
import os
from pathlib import Path
import runpy
import sqlite3
import subprocess
import tempfile
from unittest.mock import patch

CLI = Path(__file__).resolve().parents[1] / "outload"


def budgets(root):
    with patch.dict(os.environ, OUTLOAD_HOME=str(root)):
        module = runpy.run_path(str(CLI))
    transfers = module["Transfers"]
    deferred = module["Deferred"]
    args = argparse.Namespace(action="exec")
    mib = module["MIB"]
    route = {"cost": "metered"}
    with sqlite3.connect(root / "network.db") as db:
        db.execute("CREATE TABLE transfers(at REAL,cost TEXT,route TEXT,direction TEXT,bytes INTEGER,seconds REAL)")
        db.execute("INSERT INTO transfers VALUES(strftime('%s','now'), 'unknown', '{}', 'upload', 17, NULL)")
    for cost, cap in (("metered", 5), ("unknown", 30)):
        try:
            transfers(args).check({"cost": cost}, "upload", cap*mib+1)
        except deferred:
            pass
        else:
            raise AssertionError(cost)

    def attempt(_):
        try:
            transfers(args).check(route, "upload", 5*mib)
            return 1
        except deferred:
            return 0

    with concurrent.futures.ThreadPoolExecutor() as pool:
        assert sum(pool.map(attempt, range(10))) == 6
    with sqlite3.connect(root / "network.db") as db:
        db.execute("UPDATE transfers SET at=at-3601")
    assert attempt(None)
    job = argparse.Namespace(action="exec", job="a"*32)
    transfers(job).check(route, "upload", 4*mib)
    transfers(job).check(route, "logs", mib)
    assert transfers(job).check(route, "logs", 100)[1] == 0
    empty = transfers(job)
    empty.check(route, "logs", 100)
    assert empty.report["logs"] == "deferred" and empty.report["logs_command"][-1] == job.job
    assert empty.check({"cost": "local"}, "logs", 100)[1] == 100
    assert not {"logs", "log_truncated", "logs_resume_condition", "logs_command"}.intersection(empty.report)
    with sqlite3.connect(root / "network.db") as db:
        assert db.execute("SELECT bytes FROM transfers WHERE job_id IS NULL").fetchone() == (17,)
        db.execute("UPDATE transfers SET at=0")
    try:
        transfers(job).check(route, "download", 1)
    except deferred:
        pass
    else:
        raise AssertionError("job limit reset")
    assert transfers(job).check({"cost": "local"}, "download", 300*mib)
    assert transfers(job).check({"cost": "unknown"}, "download", 25*mib)
    try:
        transfers(job).check({"cost": "unknown"}, "logs", 1, preview=False)
    except deferred:
        raise AssertionError("automatic logs should be held without failing exec")
    explicit = argparse.Namespace(action="logs", job=job.job)
    try:
        transfers(explicit).check({"cost": "unknown"}, "logs", 1)
    except deferred:
        pass
    else:
        raise AssertionError("changing cost class reset the job budget")
    assert transfers(args).check({"cost": "local"}, "download", 300*mib)
    assert transfers(args).check({"cost": "unmetered"}, "download", 300*mib)


def integration(root):
    home = root / "home"
    repo = root / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", repo], check=True)
    env = dict(os.environ, PATH=str(root)+os.pathsep+os.environ["PATH"], OUTLOAD_HOME=str(home), CLI=str(CLI))
    shim = root / "ssh"
    shim.write_text("""#!/usr/bin/env python3
import os, shlex, subprocess, sys
from pathlib import Path
args = shlex.split(sys.argv[-1])[3:]
os.environ.pop("SSH_CONNECTION", None)
if os.getenv("FAULT") == "empty-log-budget" and args[1] == "logs-v2":
    (Path(os.environ["OUTLOAD_HOME"]) / "network.toml").write_text("[unknown]"+chr(10)+"single_mib=0")
if os.getenv("FAULT") == args[1]:
    marker = Path(os.environ["OUTLOAD_HOME"])/args[1]
    if not marker.exists():
        marker.touch()
        if args[1] == 'result-v2':
            p = subprocess.Popen([os.environ['CLI'], *args], stdout=subprocess.PIPE)
            sys.stdout.buffer.write(p.stdout.readline())
            sys.stdout.buffer.flush()
            sys.stdout.buffer.write(p.stdout.read(4))
            p.communicate()
        sys.exit(255)
os.execv(os.environ["CLI"], [os.environ["CLI"], *args])
""")
    shim.chmod(0o700)

    def run(*argv, code=0, fault=""):
        result = subprocess.run([CLI, *argv], cwd=repo, env=env | {"FAULT": fault},
                                capture_output=True, text=True, timeout=30)
        assert result.returncode == code, (argv, result)
        return json.loads(result.stdout) if result.stdout else {}

    run("setup", "local", "--no-pause-on-memory-pressure")
    run("register", "fake")
    config = home / "network.toml"
    config.write_text("[unknown]\nsingle_mib=0\n")
    args = ("exec", "--json", "--output", "result")
    command = ("--", "python3", "-c", "import os;open('result','wb').write(os.urandom(200000))")
    preview = run(*args, "--preflight", *command)
    assert preview["budget"]["would_defer"] and preview["worker"]["lane_busy"] is False
    stopped = run(*args, *command, code=75)
    assert stopped["submission"] == "not_submitted" and stopped["phase"] == "upload"
    assert not (home / "jobs" / stopped["job"]).exists()
    config.write_text("[unknown]\nsingle_mib=0.1\n")
    held = run(*args, *command, code=75)
    assert held["submission"] == "accepted" and held["delivery"] == "deferred"
    assert held["task_exit_code"] == 0 and held["expires_at"]
    jid = held["job"]
    before = run("status", jid)
    assert before["released"] is None and before["result_received"] is None
    path = run("receive", jid, "--json", "--allow-metered")["outputs"][0]
    assert Path(path).stat().st_size == 200000 and run("status", jid)["started"] == before["started"]
    # A deferred report is recoverable without losing the failing exit code
    # or delivering the product created by the same process.
    report = run("exec", "--json", "--output", "product", "--report", "result",
                 "--", "python3", "-c", command[-1] + ";open('product','w').close();exit(17)", code=75)
    assert report["task_exit_code"] == 17 and report["execution"] == "failed"
    assert report["delivery"] == "deferred" and report["artifacts"] == "available"
    recovered = run(*report["resume_command"][1:], "--allow-metered")
    assert recovered["outputs"] == [] and Path(recovered["reports"][0]).stat().st_size == 200000
    assert run("status", report["job"])["artifacts"] == "purged"
    assert run(*args, "--preflight", *command)["history"]["result_bytes"] > 190000
    assert run("exec", "--json", "--preflight", *command)["history"]["samples"] == 0
    assert run(*args, *command, code=75)["submission"] == "not_submitted"
    logs = run("exec", "--json", "--", "python3", "-c", "print('x'*200000)")
    assert logs["log_truncated"] and run("status", logs["job"])["log_bytes"] > 190000
    failed = run("exec", "--json", "--", "sh", "-c", "echo failed; exit 9", code=9, fault="empty-log-budget")
    assert failed["logs"] == "deferred" and failed["task_exit_code"] == 9
    assert failed["logs_command"] == ["outload", "logs", failed["job"]]
    # Each leg fits alone. A new receive process must still honor the original job budget.
    (repo / "payload").write_bytes(os.urandom(120000))
    config.write_text("[unknown]\nsingle_mib=0.25\n")
    held = run(*args, "--", "python3", "-c", command[-1]+";print('ok')", code=75)
    assert held["delivery"] == "deferred" and held["retryable"] is False
    assert held["resume_condition"] == "unmetered_route_or_user_approval"
    assert held["bytes"] < held["budget"]["job_limit_bytes"] and "next_command" not in held
    again = run(*held["resume_command"][1:], code=75)
    assert again["budget"] == held["budget"] and again["job"] == held["job"]
    assert run("status", held["job"])["released"] is None
    config.unlink()
    for fault in ("status", "result-v2"):
        done = run(*args, *command, fault=fault)
        assert Path(done["outputs"][0]).stat().st_size == 200000
        assert run("status", done["job"])["released"]
    print("PASS: concurrent quotas, preflight, guarded upload, tail, deferred receipt and reconnect")


with tempfile.TemporaryDirectory() as tmp:
    budgets(Path(tmp))
    integration(Path(tmp))
