"""Exercise ad-hoc jobs through the public CLI, including transport failures."""
import argparse
import concurrent.futures
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time

CLI = Path(__file__).resolve().parents[1] / "outload"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="local", help="test worker to install and configure")
    host = parser.parse_args().host
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        state = root / "state"
        env = dict(os.environ, OUTLOAD_HOME=str(state))
        first, second = root / "first", root / "second"
        for repo in (first, second):
            subprocess.run(["git", "init", "-q", repo], check=True)
            (repo / "lockfile").write_text(repo.name)
            (repo / ".env.test").touch()
        sub = first / "frontend"
        sub.mkdir()

        def run(*args, cwd=sub, extra=None, code=0):
            result = subprocess.run([CLI, *args], cwd=cwd, env=env | (extra or {}),
                                    capture_output=True, text=True, timeout=40)
            assert result.returncode == code, (args, result)
            return result

        def job(result):
            return re.search(r"outload: job ([a-f0-9]{32})", result.stderr)[1]

        for args in [("--help",), ("exec", "--help"), ("submit", "--help")]:
            run(*args)
        run("exec", "--", code=2)
        run("exec", "--dest", "out", "--", "true", code=2)
        preview = json.loads(run("exec", "--dry-run", "--", "echo", "--", "").stdout)
        assert preview["files"] == ["lockfile"] and preview["cwd"] == "frontend"
        assert preview["command"] == ["echo", "--", ""] and not state.exists()

        def preview_command(*argv, cwd=sub):
            return json.loads(run("exec", "--dry-run", "--", *argv, cwd=cwd).stdout)

        for argv, label in [(("make", "check-ui"), "make check-ui"),
                            (("python3", "tests/gc.py"), "python3 tests/gc.py"),
                            (("sh", "-c", "echo token"), "sh"),
                            (("make", "KEY=value"), "make"), (("cat", "/etc/hosts"), "cat")]:
            assert preview_command(*argv)["command_label"] == label
        key = preview_command("make", "check-ui")["command_key"]
        assert key != preview_command("make", "package")["command_key"]
        assert key != preview_command("make", "check-ui", cwd=second)["command_key"]
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                        "commit", "--allow-empty", "-qm", "fixture"], cwd=first, check=True)
        linked = root / "linked"
        subprocess.run(["git", "worktree", "add", "-q", "--detach", linked], cwd=first, check=True)
        (linked / "frontend").mkdir()
        assert preview_command("make", "check-ui", cwd=linked / "frontend")["command_key"] == key

        run("setup", host, "--cpu-budget", "300", "--no-pause-on-memory-pressure")
        run("register", host)
        # Linked worktrees share estimates, independent clones and explicit requests do not.
        args = ("--", "true")
        first_run = job(run("exec", *args))
        first_row = json.loads(run("stats", "--project", "--limit", "1").stdout)["recent"][0]
        assert first_row["id"] == first_run and first_row["cpu_source"] == "default"
        expected = max(1, int(100 * first_row["cpu_seconds"] / first_row["elapsed"] + 0.5))
        auto = job(run("exec", *args, cwd=linked / "frontend"))
        status = json.loads(run("status", auto).stdout)
        assert (status["requested_cpu"], status["cpu_source"]) == (expected, "auto")
        explicit = job(run("exec", "--cpu", "370", *args))
        status = json.loads(run("status", explicit).stdout)
        assert (status["requested_cpu"], status["reserved_cpu"], status["cpu_source"]) == (370, 300, "explicit")
        (second / "frontend").mkdir()
        independent = job(run("exec", *args, cwd=second / "frontend"))
        assert json.loads(run("status", independent).stdout)["cpu_source"] == "default"
        assert "recursive" in run("exec", "--", "true", extra={"OUTLOAD_EXECUTING": "1"}, code=1).stderr
        run("exec", "--dry-run", "--", "true", extra={"OUTLOAD_EXECUTING": "1"})
        script = ("import os,sys; from pathlib import Path; "
                  "assert Path.cwd().name=='frontend' and not Path('../.env.test').exists(); "
                  "Path('report').write_text(Path('../lockfile').read_text()); "
                  "print('remote stderr',file=sys.stderr); print(sys.argv[1:]); sys.exit(7)")
        failed = run("exec", "--output", "report", "--dest", "delivered", "--keep", "--",
                     "python3", "-c", script, "--", "", code=7)
        assert sorted(failed.stdout.splitlines()) == ["['--', '']", "remote stderr"]
        assert not (sub / "delivered").exists()
        jid = job(failed)
        row = json.loads(run("stats", "--project", "--limit", "1").stdout)["recent"][0]
        assert row["id"] == jid and row["cpu_source"] == "default" and row["command_label"] == "python3"
        assert row["cwd"] == "frontend" and row["mode"] == "exec" and row["ready_seconds"] >= 0
        assert script not in json.dumps(row) and script not in (state / "client" / jid / "receipt.json").read_text()
        run("receive", jid, "again", code=1)

        for argument in ("first", "second"):
            run("exec", "--", "echo", "--", argument)
        groups = json.loads(run("stats", "--project", "--limit", "1").stdout)
        echoes = [item for item in groups["summary"] if item["command_label"] == "echo"]
        assert len(groups["recent"]) == 1 and len({item["command_key"] for item in echoes}) == 2

        # Ready cache, serial access within a worktree, parallel work across repos.
        run("exec", "--", "sh", "-c", "mkdir -p target; touch target/ready", cwd=first)
        def sleeping(cwd):
            command = "test -e target/ready && sleep 2" if cwd == first else "sleep 2"
            return job(run("exec", "--", "sh", "-c", command, cwd=cwd))
        with concurrent.futures.ThreadPoolExecutor() as pool:
            ids = list(pool.map(sleeping, (first, second, first)))
        a, b, c = [json.loads(run("status", i).stdout) for i in ids]
        assert a["lane"] == c["lane"] == json.loads(run("status", jid).stdout)["lane"]
        a, c = sorted((a, c), key=lambda r: r["started"])
        assert a["finished"] <= c["started"] and b["lane"] != a["lane"]
        assert any(max(b["started"], r["started"]) < min(b["finished"], r["finished"]) for r in (a, c))

        (first / "private").touch()
        (first / "outload.toml").write_text('[project]\nexclude=["private"]\n')
        run("exec", "--", "test", "!", "-e", "private", cwd=first)
        nested = sub / "nested"
        nested.mkdir()
        preview = json.loads(run("exec", "--dry-run", "--exclude", "lockfile", "--", "true", cwd=nested).stdout)
        assert "private" not in preview["files"] and "lockfile" not in preview["files"]
        run("exec", "--", "test", "!", "-e", "../../private", cwd=nested)
        (first / ".gitignore").write_text(".work/\n")
        (first / ".work").mkdir()
        metadata = first / ".work/build-info"
        metadata.write_text("prepared")
        (first / "outload.toml").write_text(
            '[project]\nexclude=[".work"]\ninclude=[".work/build-info"]\npreserve=[".work/cache"]\n')
        cmd = ("sh", "-c", 'test "$CONFIG" = stg && test "$(cat .work/build-info)" = prepared && '
               'mkdir -p .work/cache && touch .work/cache/warm && cp .work/build-info .work/cache/out')
        opts = ("exec", "--json", "--output", ".work/cache/out")
        seeded = first / ".work/cache/input"
        seeded.parent.mkdir()
        seeded.write_text("seed")
        include = ("--include", ".work", "--exclude", ".work/cache", "--include", ".work/cache/input")
        preview = json.loads(run("exec", "--dry-run", *include, "--", "true", cwd=first).stdout)
        assert preview["files"].count(".work/cache/input") == 1
        response = json.loads(run(*opts, "--env", "CONFIG=stg", "--", *cmd, cwd=first).stdout)
        assert Path(response["outputs"][0]).read_text() == "prepared"
        run(*opts, *include, "--", "sh", "-c", "test -e .work/cache/input && test -e .work/cache/warm && test ! -e .work/cache/out && exit 7",
            cwd=first, code=7)
        run(*opts, "--", "true", cwd=first, code=1)
        run("exec", "--dry-run", "--include", ".env.test", "--", "true", cwd=first, code=1)
        if host == "local":
            shared_budget(root, state, first, second, run)
            transport(root, sub, run, job)
    print("PASS: ad-hoc jobs, preview, execution directory, lanes, outputs and recovery")


def shared_budget(root, state, first, second, run):
    # The local worker can see this gate outside both repositories.
    gate = root / "release-budget-job"
    gate.touch()
    for repo in (first, second):
        (repo / "budget.py").write_text(
            "import sys, time\nfrom pathlib import Path\n"
            "for _ in range(600):\n"
            "    if Path(sys.argv[1]).exists(): break\n"
            "    time.sleep(0.05)\n"
            "else: raise TimeoutError('budget test gate')\n")
    warm = run("submit", "--", "python3", "budget.py", str(gate), cwd=first).stdout.strip()
    run("wait", warm)
    with sqlite3.connect(state / "queue.db") as con:
        con.execute("UPDATE measurements SET cpu_seconds=2.5*elapsed WHERE id=?", (warm,))
    gate.unlink()
    try:
        heavy = run("submit", "--", "python3", "budget.py", str(gate), cwd=first).stdout.strip()
        deadline = time.monotonic() + 10
        heavy_status = json.loads(run("status", heavy).stdout)
        while heavy_status["state"] == "queued" and time.monotonic() < deadline:
            time.sleep(0.05)
            heavy_status = json.loads(run("status", heavy).stdout)
        other = run("submit", "--", "python3", "budget.py", str(gate), cwd=second).stdout.strip()
        # A later job in a separate lane fits the remaining 50 units. Its completion
        # proves dispatch considered the earlier 100-unit job while the gate was closed.
        run("exec", "--cpu", "50", "--lane", "budget-witness", "--", "true", cwd=second)
        waiting = json.loads(run("status", other).stdout)
        assert (heavy_status["state"], heavy_status["cpu_source"], heavy_status["reserved_cpu"]) == ("running", "auto", 250)
        assert waiting["lane"] != heavy_status["lane"]
        assert (waiting["state"], waiting["cpu_source"], waiting["requested_cpu"]) == ("queued", "default", 100)
        assert waiting["reserved_cpu"] is None
    finally:
        gate.touch()
    done = json.loads(run("wait", heavy).stdout)
    admitted = json.loads(run("wait", other).stdout)
    assert admitted["started"] >= done["finished"] and admitted["reserved_cpu"] == 100


def transport(root, sub, run, job):
    # Run the real worker protocol through a substitute SSH executable in a private home.
    remote = root / "remote"
    install = remote / ".outload/bin"
    install.mkdir(parents=True)
    shutil.copy2(CLI, install / "outload")
    (install / "python").symlink_to(__import__("sys").executable)
    fake = root / "bin"
    fake.mkdir()
    ssh = fake / "ssh"
    ssh.write_text(r"""#!/bin/sh
for remote_command do :; done
cd "$TEST_REMOTE" || exit 1
export OUTLOAD_HOME="$TEST_REMOTE/.outload"
export SSH_CONNECTION="127.0.0.1 12345 127.0.0.1 22"
case "$TEST_FAULT:$remote_command" in
    unknown:*_worker\ lookup*) echo null; exit 0 ;;
    early:*submit-command*)
        if [ ! -e early ]; then touch early; exec 2>&-; sleep 0.2; exit 255; fi ;;
    offline:*|old:*submit-command*) exit 255 ;;
    ack:*_worker\ lookup*) exit 255 ;;
    transient:*_worker\ submit*|ack:*_worker\ submit*) /bin/sh -c "$remote_command" >/dev/null; exit 255 ;;
    wait:*_worker\ status*|logs:*_worker\ logs*|release:*_worker\ release*) exit 255 ;;
    receipt:*_worker\ result-v2*) mkdir "$TEST_CLIENT/${remote_command##* }/received.json" || exit 1 ;;
    receive:*_worker\ result*) printf 'partial'; exit 255 ;;
esac
exec /bin/sh -c "$remote_command"
""")
    ssh.chmod(0o700)
    settings = dict(PATH=str(fake) + os.pathsep + os.environ["PATH"], TEST_REMOTE=str(remote),
                    TEST_CLIENT=str(root / "state/client"))
    unconfigured = run("exec", "--host", "fake", "--", "true", cwd=sub.parent, extra=settings, code=1)
    assert "NOT submitted" in unconfigured.stderr and "worker is not configured" in unconfigured.stderr
    offline = run("exec", "--host", "fake", "--", "true", cwd=sub.parent,
                  extra=settings | {"TEST_FAULT": "offline"}, code=1)
    assert offline.stderr.count("NOT submitted") == 1
    # Local setup in the isolated worker state avoids installing over a real remote.
    run("setup", "local", "--no-pause-on-memory-pressure", extra={"OUTLOAD_HOME": str(remote / ".outload")})
    probe = json.loads(run("probe", "--host", "fake", extra=settings).stdout)
    assert probe["ssh_connection"].split()[2] == "127.0.0.1" and probe["cpu_budget"] > 0
    options = ("exec", "--host", "fake", "--output", "result", "--keep")
    command = ("--", "sh", "-c", "echo done >result; echo ok")
    run("exec", "--host", "fake", "--", "true", extra=settings | {"TEST_FAULT": "early"})
    assert (remote / "early").exists()
    # A lost acceptance can be resolved by digest without another submission.
    recovered = run(*options, "--dest", "transient", *command, extra=settings | {"TEST_FAULT": "transient"})
    assert (sub / "transient/result").read_text() == "done\n"
    assert json.loads(run("status", job(recovered), extra=settings).stdout)["state"] == "succeeded"
    failed = run("receive", job(recovered), "other", "--json", "--release", "--allow-metered",
                 extra=settings | {"TEST_FAULT": "receive"}, code=1)
    assert json.loads(failed.stdout)["next_command"] == [
        "outload", "receive", job(recovered), str(sub / "other"), "--release", "--json"]
    for fault in ("old", "offline", "ack", "wait", "logs", "receive", "release"):
        opts = options[:-1] if fault == "release" else options
        if fault == "ack":
            with sqlite3.connect(remote / ".outload/queue.db") as con:
                con.execute("UPDATE measurements SET cpu_seconds=elapsed*0.25")
        result = run(*opts, "--dest", fault, *command, extra=settings | {"TEST_FAULT": fault},
                     code=0 if fault == "release" else 1)
        jid = job(result)
        if fault in {"old", "offline"}:
            assert "NOT submitted" in result.stderr and not (remote / ".outload/jobs" / jid).exists()
            if fault == "old":
                rejected = run("resume", jid, extra=settings | {"TEST_FAULT": fault}, code=1)
                assert "NOT submitted" in rejected.stderr
                run("resume", jid, extra=settings)
                run("wait", jid, extra=settings)
                run("receive", jid, "upgraded", extra=settings)
                assert (sub / "upgraded/result").read_text() == "done\n"
            continue
        if fault == "ack":
            assert f"outload resume {jid}" in result.stderr
            run("wait", jid, extra=settings)
            before = json.loads(run("status", jid, extra=settings).stdout)
            assert (before["cpu_source"], before["requested_cpu"]) == ("auto", 25)
            # Complete another matching job, then give this isolated history deterministic timings.
            run(*options, "--dest", "new-history", *command, extra=settings)
            with sqlite3.connect(remote / ".outload/queue.db") as con:
                con.execute("UPDATE measurements SET cpu_seconds=elapsed*5 WHERE command_key=?", (before["command_key"],))
            later = job(run(*options, "--dest", "after-change", *command, extra=settings))
            assert json.loads(run("status", later, extra=settings).stdout)["requested_cpu"] == 500
            assert before["requested_cpu"] != 500
            # A stale lookup forces resume to send the saved bytes through accept again.
            run("resume", jid, extra=settings | {"TEST_FAULT": "unknown"})
            restored = json.loads(run("status", jid, extra=settings).stdout)
            rows = json.loads(run("stats", "--host", "fake", extra=settings).stdout)["recent"]
            row = next(row for row in rows if row["id"] == jid)
            for field in ("cpu_source", "requested_cpu", "reserved_cpu", "started"):
                assert restored[field] == before[field]
                if field != "started":
                    assert row[field] == restored[field]
        else:
            assert f"outload {fault} {jid}" in result.stderr
        run("wait", jid, extra=settings)
        before = json.loads(run("status", jid, extra=settings).stdout)
        if fault != "ack":
            assert before["ssh_connection"] == probe["ssh_connection"]
        if fault == "release":
            assert (sub / fault / "result").read_text() == "done\n"
            run("release", jid, extra=settings)
        else:
            assert not (sub / fault).exists()
            for dest in (fault, fault + "-again"):
                run("receive", jid, dest, extra=settings)
                assert (sub / dest / "result").read_text() == "done\n"
        assert json.loads(run("status", jid, extra=settings).stdout)["started"] == before["started"]
    # Inject a receipt-write error without interrupting download or publication.
    published = run(*options[:-1], "--dest", "receipt-error", "--json", *command,
                    extra=settings | {"TEST_FAULT": "receipt"}, code=1)
    jid = job(published)
    dest = sub / "receipt-error"
    assert (dest / "result").read_text() == "done\n"
    receipt_path = root / "state/client" / jid / "received.json"
    assert receipt_path.is_dir()
    row = json.loads(run("status", jid, extra=settings).stdout)
    assert row["state"] == "succeeded" and not row["released"] and not row["received"]
    assert row["receipt_status"] == "unreadable" and receipt_path.is_dir()
    receipt_path.rmdir()
    missing = json.loads(run("status", jid, extra=settings).stdout)
    assert not missing["received"] and "receipt_status" not in missing
    receipt_path.write_text("{")
    corrupt = json.loads(run("status", jid, extra=settings).stdout)
    assert corrupt["state"] == "succeeded" and not corrupt["received"]
    assert corrupt["receipt_status"] == "unreadable" and receipt_path.read_text() == "{"
    receipt_path.unlink()
    report = json.loads(published.stdout)
    assert report["delivery"] == "published" and report["receipt_saved"] is False
    assert report["outputs"] == [str(dest / "result")] and report["next_command"] is None
    assert report["execution"] == "succeeded" and report["task_exit_code"] == 0
    assert str(dest) in published.stderr and "could not save the local receipt" in published.stderr
    assert "retry with outload receive" not in published.stderr

    root_ack = run("exec", "--host", "fake", "--", "true", cwd=sub.parent,
                   extra=settings | {"TEST_FAULT": "ack"}, code=1)
    root_job = job(root_ack)
    assert f"outload resume {root_job}" in root_ack.stderr
    run("resume", root_job, extra=settings)
    run("wait", root_job, extra=settings)
    partial = run(*options[:-1], *command, extra=settings | {"TEST_FAULT": "receive"}, code=1)
    temp_job = job(partial)
    assert f"outload receive {temp_job} --release" in partial.stderr
    run("receive", temp_job, "--release", extra=settings)
    delivery = root / "state/client" / temp_job
    assert (delivery / "artifacts/result").read_text() == "done\n"
    assert (delivery / "temporary-artifacts.json").is_file()
    assert json.loads(run("status", temp_job, extra=settings).stdout)["released"]
    # Interrupt the client while it is still resolving Git inputs.
    git = fake / "git"
    git.write_text("#!/bin/sh\nkill -INT \"$PPID\"\n")
    git.chmod(0o700)
    before = set((root / "state/client").iterdir())
    interrupted = run("exec", "--", "true", extra=settings, code=1)
    assert "NOT submitted; interrupted" in interrupted.stderr
    assert set((root / "state/client").iterdir()) == before
    git.unlink()
    run("exec", "--host", "fake", "--", "test", "-f", "lockfile", cwd=sub.parent, extra=settings)


if __name__ == "__main__":
    main()
