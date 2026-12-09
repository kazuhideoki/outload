"""Exercise retention, transfer recovery and deletion boundaries in an isolated home."""
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import time

CLI = Path(__file__).resolve().parents[1] / "outload"


def check_lane_retention(cmd, repo, home):
    jid = cmd("submit", "build").stdout.strip()
    cmd("wait", jid)
    with sqlite3.connect(home / "queue.db") as con:
        lane, = con.execute("SELECT lane FROM jobs WHERE id=?", (jid,)).fetchone()
        old = time.time() - 15 * 86400
        con.execute("UPDATE jobs SET finished=? WHERE lane=?", (old, lane))
        policy = json.loads(con.execute("SELECT spec FROM host_policy").fetchone()[0])
        assert policy["workspace_ttl"] == 14 * 86400 and policy["cache_ttl"] is None
        legacy = {key: value for key, value in policy.items() if key not in ("workspace_ttl", "cache_ttl")}
        con.execute("UPDATE host_policy SET spec=?", (json.dumps(legacy),))

    work = home / "workspaces" / lane
    cache = home / "cache" / lane
    orphan = cache.parent / ("f" * 64)
    orphan.mkdir()
    os.utime(orphan, (old, old))
    link = cache.parent / ("e" * 64)
    link.symlink_to(repo)
    (home / "worker-gc.lock").write_text("0")
    cmd("status", jid)
    cmd("gc", "--worker-only", "--older-than", "0")
    assert work.exists() and cache.exists() and orphan.exists()
    assert cmd("gc", "--prune-cache", ok=False).returncode == 2
    preview = json.loads(cmd("gc", "--worker-only", "--prune-cache", "--older-than", "7d",
                             "--dry-run").stdout)
    assert preview["worker_cache_pruned"] == 2 and preview["worker_workspaces_pruned"] == 0
    assert orphan.exists() and cache.exists()

    # Pause the real background remover at rmtree while CLI submissions continue.
    hook = repo / "gc-hook"
    hook.mkdir()
    (hook / "sitecustomize.py").write_text("""
import os, sys, time
from pathlib import Path
if sys.argv[1:2] == ["_trash"]:
    home = Path(os.environ["OUTLOAD_HOME"])
    def pause(event, args):
        if event == "shutil.rmtree" and not (home / "continue").exists():
            (home / "deleting").touch()
            for _ in range(600):
                if (home / "continue").exists():
                    return
                time.sleep(0.05)
            raise TimeoutError("deletion barrier timed out")
    sys.addaudithook(pause)
""")
    cmd("receive", jid, repo / "first-result")
    cmd("setup", "local", "--unreceived-ttl", "0", "--no-pause-on-memory-pressure")
    (home / "worker-gc.lock").write_text("0")
    cmd("status", jid, extra={"PYTHONPATH": str(hook)})
    try:
        for _ in range(100):
            if (home / "deleting").exists():
                break
            time.sleep(0.05)
        assert (home / "deleting").exists() and not work.exists()
        assert cache.exists() and orphan.exists()
        # The old workspace is busy in trash. Delete only the old caches synchronously.
        counts = json.loads(cmd("gc", "--worker-only", "--prune-cache", "--older-than", "7d").stdout)
        assert counts["worker_cache_pruned"] == 2 and not cache.exists() and not orphan.exists()
        assert link.is_symlink()
        (repo / "data").write_bytes(b"new input")
        cmd("run", "build", "--dest", repo / "regenerated")
        assert cache.is_dir() and (work / "report").exists()
        (home / "continue").touch()
        for _ in range(100):
            if not list((home / "trash").iterdir()):
                break
            time.sleep(0.05)
        assert not list((home / "trash").iterdir()) and (work / "report").exists()
        cmd("receive", jid, repo / "old-result")
        assert (repo / "regenerated/report").read_bytes() == b"new input"
        assert (repo / "old-result/report").read_bytes() == (repo / "first-result/report").read_bytes()
    finally:
        (home / "continue").touch()

    leftover = home / "trash" / ("a" * 32)
    leftover.mkdir()
    readonly = leftover / "modules"
    readonly.mkdir()
    (readonly / "partial").write_bytes(b"left")
    readonly.chmod(0o555)
    counts = json.loads(cmd("gc", "--worker-only").stdout)
    assert counts["worker_bytes"] == 4 and not leftover.exists()
    assert counts["worker_workspaces_pruned"] == 0

    cmd("setup", "local", "--workspace-ttl", "0", "--cache-ttl", "7d",
        "--no-pause-on-memory-pressure")
    cmd("gc", "--worker-only")
    assert work.exists() and cache.exists()
    with sqlite3.connect(home / "queue.db") as con:
        con.execute("UPDATE jobs SET finished=? WHERE lane=?", (old, lane))
    cmd("gc", "--worker-only")
    assert work.exists() and not cache.exists()


def main():
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp).resolve()
        home = repo / "state"
        env = dict(os.environ, OUTLOAD_HOME=str(home))

        def cmd(*args, ok=True, extra=None):
            result = subprocess.run([CLI, *args], cwd=repo, env=env | (extra or {}),
                                    text=True, capture_output=True, timeout=30)
            if ok:
                assert not result.returncode, (args, result.stderr)
            return result

        # Use the real worker entry point and discard its response after commit.
        ssh = repo / "ssh"
        ssh.write_text("""#!/usr/bin/env python3
import os, shlex, subprocess, sys
args = shlex.split(sys.argv[-1].split('exec "$py" ')[-1])[1:]
code = subprocess.call([os.environ['CLI'], *args])
sys.exit(255 if os.environ.get('DROP') == args[1] else code)
""")
        ssh.chmod(0o700)
        shim = dict(PATH=str(repo) + os.pathsep + env["PATH"], CLI=str(CLI))
        (repo / "outload.toml").write_text("""
[tasks.build]
command = ["cp", "data", "report"]
inputs = ["data"]
outputs = ["report"]
[tasks.empty]
command = ["true"]
inputs = []
[tasks.fail]
command = ["sh", "-c", "echo diagnostics > report; exit 17"]
inputs = []
outputs = ["report"]
[tasks.warm]
lane = "waiting"
command = ["true"]
inputs = []
[tasks.waiting]
command = ["sleep", "30"]
inputs = []
[tasks.hold]
command = ["sleep", "30"]
inputs = []
""")
        (repo / "data").write_bytes(os.urandom(128 * 1024))
        cmd("setup", "local", "--cpu-budget", "100", "--no-pause-on-memory-pressure")
        cmd("register", "local")
        builds = []
        for _ in range(3):
            jid = cmd("run", "build").stdout.splitlines()[0]
            builds.append(jid)
            assert not list((home / "jobs" / jid).glob("*.zip"))
            assert not (home / "client" / jid / "input.zip").exists()
        dest = repo / "explicit"
        kept = cmd("run", "build", "--keep", "--dest", dest).stdout.splitlines()[0]
        job = home / "jobs" / kept
        archive = job / "result.zip"
        assert archive.exists()
        cmd("run", "warm")
        hold = cmd("submit", "hold").stdout.strip()
        queued = cmd("submit", "waiting").stdout.strip()
        assert json.loads(cmd("status", hold).stdout)["state"] == "running"
        assert json.loads(cmd("status", queued).stdout)["state"] == "queued"
        cmd("gc", "--older-than", "0", "--worker-only", "--include-unreceived", "--dry-run")
        for active in (hold, queued):
            assert (home / "jobs" / active / "input.zip").exists()
        for name in ("runner.lock", "transfer.lock"):
            with (job / name).open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_SH)
                cmd("release", kept)
                assert archive.exists()
        cmd("gc", "--worker-only", "--prune-workspaces", "--prune-cache", "--older-than", "0")
        for active in (hold, queued):
            lane = json.loads(cmd("status", active).stdout)["lane"]
            assert (home / "workspaces" / lane).is_dir() and (home / "cache" / lane).is_dir()
        cmd("gc", "--worker-only", "--older-than", "0")
        for active in (hold, queued):
            assert (home / "jobs" / active / "input.zip").exists()
        assert not archive.exists()
        cmd("release", kept)
        assert "purged" in cmd("receive", kept, repo / "again", ok=False).stderr
        assert json.loads(cmd("resume", kept).stdout)["released"]
        stats = json.loads(cmd("stats", "build", "--limit", "1").stdout)
        assert stats["summary"][0]["samples"] == 4 and len(stats["recent"]) == 1
        row = stats["recent"][0]
        assert row["cpu_source"] == "auto"
        assert row["id"] == kept and row["mode"] == "task" and len(row["command_key"]) == 64
        assert row["input_bytes"] > 0 and row["result_bytes"] == row["download_bytes"] > 0
        assert all(row[key] >= 0 for key in ("prepare_seconds", "upload_seconds", "queue_seconds",
                                             "elapsed", "worker_seconds", "download_seconds"))

        cmd("cancel", queued)
        cancelled = json.loads(cmd("stats", "waiting").stdout)["recent"][0]
        assert cancelled["reserved_cpu"] is None and cancelled["queue_seconds"] >= 0
        cmd("cancel", hold)
        assert cmd("wait", hold, ok=False).returncode == 130
        assert not (home / "jobs" / queued / "input.zip").exists()

        lost = cmd("submit", "build", "--host", "shim", extra=shim | {"DROP": "submit"}, ok=False)
        jid = lost.stdout.strip()
        client = home / "client" / jid
        assert lost.returncode and (client / "input.zip").exists()
        cmd("resume", jid, extra=shim)
        assert not (client / "input.zip").exists() and (client / "transfer.json").exists()
        cmd("wait", jid, extra=shim)
        remote = home / "jobs" / jid / "result.zip"
        cmd("gc", "--worker-only", "--older-than", "0")
        assert remote.exists()
        cmd("receive", jid, repo / "download", extra=shim)
        lost = cmd("release", jid, extra=shim | {"DROP": "release"}, ok=False)
        assert lost.returncode and not remote.exists()
        cmd("release", jid, extra=shim)

        old = time.time() - 4 * 86400
        for jid in builds:
            marker = home / "client" / jid / "temporary-artifacts.json"
            marker.write_text(json.dumps(json.loads(marker.read_text()) | {"published": old}))
        orphan = home / "client" / ("a" * 32)
        orphan.mkdir()
        abandoned = orphan / "input.zip"
        abandoned.write_bytes(b"orphan")
        os.utime(abandoned, (old, old))
        with (orphan / "client.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            preview = json.loads(cmd("gc", "--client-only", "--dry-run").stdout)
            assert preview["client_bytes"] == 3 * (repo / "data").stat().st_size
            cmd("gc", "--client-only")
            assert abandoned.exists()
        cmd("gc", "--client-only")
        assert not abandoned.exists()
        (orphan / "receipt.json").write_text(json.dumps({"host": "local", "input_sha256": "unknown"}))
        assert "submit a new job" in cmd("resume", orphan.name, ok=False).stderr
        assert all(not (home / "client" / jid / "artifacts").exists() for jid in builds)
        assert (dest / "report").read_bytes() == (repo / "data").read_bytes()

        jid = cmd("submit", "build").stdout.strip()
        cmd("wait", jid)
        with sqlite3.connect(home / "queue.db") as con:
            con.execute("UPDATE jobs SET finished=? WHERE id=?", (old, jid))
        cmd("receive", jid, repo / "late")
        cmd("gc", "--worker-only")
        archive = home / "jobs" / jid / "result.zip"
        assert archive.exists()
        with sqlite3.connect(home / "queue.db") as con:
            con.execute("UPDATE jobs SET result_received=? WHERE id=?", (old, jid))
        (home / "worker-gc.lock").write_text("0")
        cmd("status", jid)
        assert not archive.exists()
        cmd("setup", "local", "--received-ttl", "0", "--unreceived-ttl", "0",
            "--no-pause-on-memory-pressure")
        jid = cmd("submit", "build").stdout.strip()
        cmd("wait", jid)
        archive = home / "jobs" / jid / "result.zip"
        with sqlite3.connect(home / "queue.db") as con:
            con.execute("UPDATE jobs SET finished=? WHERE id=?", (old, jid))
        cmd("gc", "--worker-only", "--older-than", "0")
        assert archive.exists()
        cmd("gc", "--worker-only", "--older-than", "0", "--include-unreceived")
        assert not archive.exists()

        # Migrate a v1 database and retain its old job without inferring receipt.
        legacy = repo / "legacy"
        legacy_job = legacy / "jobs" / jid
        legacy_job.mkdir(parents=True)
        old_result = legacy_job / "result.zip"
        old_result.write_bytes(b"old")
        with sqlite3.connect(legacy / "queue.db") as con:
            con.execute("PRAGMA user_version=1")
            con.execute("""CREATE TABLE jobs(id TEXT PRIMARY KEY, digest TEXT, lane TEXT,
                        slots INTEGER, state TEXT, submitted REAL, started REAL, finished REAL, code INTEGER)""")
            con.execute("INSERT INTO jobs VALUES(?,?,?,100,'succeeded',?,?,?,0)", (jid, "d", "lane", old, old, old))
        legacy_env = {"OUTLOAD_HOME": str(legacy)}
        cmd("setup", "local", "--no-pause-on-memory-pressure", extra=legacy_env)
        cmd("stats", "--host", "local", extra=legacy_env)
        # Labels from older submitters may differ even when the exact key is unknown.
        with sqlite3.connect(legacy / "queue.db") as con:
            for n, label in enumerate((None, "make first", "make second")):
                legacy_id = f"{n:032x}"
                con.execute("INSERT INTO jobs(id,state) VALUES(?, 'succeeded')", (legacy_id,))
                con.execute("""INSERT INTO measurements(id,project,task,command_label,elapsed,cpu_seconds)
                               VALUES(?, 'legacy', 'build', ?, 1, 1)""", (legacy_id, label))
        summary = json.loads(cmd("stats", "--host", "local", extra=legacy_env).stdout)["summary"]
        assert [row["command_label"] for row in summary] == [None, "make first", "make second"]
        for side in ("client", "worker"):
            (legacy / f"{side}-gc.lock").write_text("0")
        cmd("probe", "--host", "local", extra=legacy_env)
        assert all((legacy / f"{side}-gc.lock").read_text() == "0" for side in ("client", "worker"))
        assert old_result.exists()
        cmd("gc", "--host", "local", "--worker-only", extra=legacy_env)
        assert not old_result.exists()
        assert cmd("gc", "--older-than", "3", ok=False).returncode == 2
        empty = cmd("run", "empty").stdout.splitlines()[0]
        assert not list((home / "jobs" / empty).glob("*.zip"))
        failed = cmd("run", "fail", "--host", "shim", extra=shim, ok=False)
        jid = failed.stdout.splitlines()[0]
        assert failed.returncode == 17
        assert (home / "client" / jid / "artifacts/report").read_text().strip() == "diagnostics"
        assert not (home / "jobs" / jid / "result.zip").exists()
        success = cmd("run", "build", "--host", "shim", extra=shim | {"DROP": "release"})
        assert "Retry cleanup" in success.stderr

        # One unreadable record must not prevent collection of independent jobs.
        good = cmd("run", "build", "--keep").stdout.splitlines()[0]
        bad = home / "client" / empty
        (bad / "artifacts").mkdir()
        (bad / "temporary-artifacts.json").write_text("broken")
        missing = cmd("submit", "build").stdout.strip()
        cmd("wait", missing)
        (home / "jobs" / missing).rename(repo / "missing-job")
        partial = cmd("gc", "--older-than", "0", "--include-unreceived", ok=False)
        counts = json.loads(partial.stdout)
        assert partial.returncode and counts["client_errors"] == counts["worker_errors"] == 1
        assert not (home / "client" / good / "artifacts").exists()
        assert not (home / "jobs" / good / "result.zip").exists()
        (home / "client-gc.lock").write_text("broken")
        cmd("register", "local")
        assert float((home / "client-gc.lock").read_text()) > 0
        assert (bad / "artifacts").is_dir()
        lane_home = repo / "lane-state"

        def lane_cmd(*args, extra=None, **kwargs):
            return cmd(*args, extra={"OUTLOAD_HOME": str(lane_home)} | (extra or {}), **kwargs)

        lane_cmd("setup", "local", "--unreceived-ttl", "0", "--no-pause-on-memory-pressure")
        lane_cmd("register", "local")
        check_lane_retention(lane_cmd, repo, lane_home)
        print("PASS: immediate release, lost replies, locks, retention clocks, local ownership and byte counts")


if __name__ == "__main__":
    main()
