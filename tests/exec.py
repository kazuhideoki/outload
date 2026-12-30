"""Exercise ad-hoc jobs through the public CLI, including transport failures."""
import argparse
import concurrent.futures
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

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
        run("exec", "--cpu", "100", "--", "true", code=2)
        run("submit", "--lane", "default", "--", "true", code=2)
        run("exec", "--dry-run", "--lock", "", "--", "true", code=1)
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

        run("setup", host, "--no-pause-on-memory-pressure")
        run("register", host)
        # A linked worktree can reuse an idle slot. An independent clone cannot.
        args = ("--", "true")
        first_run = job(run("exec", *args))
        first_row = json.loads(run("stats", "--project", "--limit", "1").stdout)["recent"][0]
        assert first_row["id"] == first_run and first_row["measured_cpu"] is not None
        linked_job = job(run("exec", *args, cwd=linked / "frontend"))
        linked_status = json.loads(run("status", linked_job).stdout)
        assert linked_status["slot"] == first_row["slot"]
        (second / "frontend").mkdir()
        independent = job(run("exec", *args, cwd=second / "frontend"))
        assert json.loads(run("status", independent).stdout)["slot"] != first_row["slot"]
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
        assert row["id"] == jid and row["command_label"] == "python3"
        assert row["cwd"] == "frontend" and row["mode"] == "exec" and row["ready_seconds"] >= 0
        assert script not in json.dumps(row) and script not in (state / "client" / jid / "receipt.json").read_text()
        run("receive", jid, "again", code=1)

        for argument in ("first", "second"):
            run("exec", "--", "echo", "--", argument)
        groups = json.loads(run("stats", "--project", "--limit", "1").stdout)
        echoes = [item for item in groups["summary"] if item["command_label"] == "echo"]
        assert len(groups["recent"]) == 1 and len({item["command_key"] for item in echoes}) == 2

        # A read-only tree left behind by a job must not poison the next
        # checkout, even when a generated directory becomes a source directory.
        run("exec", "--", "sh", "-ec",
            "mkdir -p generated/nested incoming unreadable; touch generated/nested/old incoming/old; "
            "chmod 555 generated; chmod 000 generated/nested unreadable; chmod 333 incoming", cwd=first)
        (first / "incoming").mkdir()
        (first / "incoming/new").write_text("fresh")
        run("exec", "--", "sh", "-ec",
            "test ! -e generated; test ! -e unreadable; test ! -e incoming/old; test -f incoming/new", cwd=first)

        # Only one concurrent job can reuse the prepared cache. Others get fresh slots.
        run("exec", "--", "sh", "-c", "mkdir -p target; touch target/ready", cwd=first)

        def sleeping(cwd):
            command = """set -eu
if test -e target/ready; then echo warm; fi
echo "$OUTLOAD_JOB_ID" > "$OUTLOAD_CACHE/owner"
sleep 3
test "$(cat "$OUTLOAD_CACHE/owner")" = "$OUTLOAD_JOB_ID"
"""
            return run("exec", "--", "sh", "-c", command, cwd=cwd)
        with concurrent.futures.ThreadPoolExecutor() as pool:
            results = list(pool.map(sleeping, (first, second, first)))
        a, b, c = [json.loads(run("status", job(r)).stdout) for r in results]
        assert sum("warm" in r.stdout for r in results) == 1
        assert len({j["slot"] for j in (a, b, c)}) == 3
        assert max(j["started"] for j in (a, b, c)) < min(j["finished"] for j in (a, b, c))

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
            shared_lock(root, first, second, run)
            transport(root, sub, run, job)
    print("PASS: ad-hoc jobs, preview, execution directory, pooled workspaces, outputs and recovery")


def shared_lock(root, first, second, run):
    gate = root / "release-job"
    script = 'while ! test -e "$1"; do sleep 0.1; done'
    args = ("submit", "--lock", "fixed-port", "--", "sh", "-c", script, "sh", str(gate))
    first_id = run(*args, cwd=first).stdout.strip()
    try:
        waiting_id = run(*args, cwd=second).stdout.strip()
        # A blocked resource must not stall later, unrelated work.
        run("exec", "--", "true", cwd=second)
        live = json.loads(run("status", "--json").stdout)
        jobs = {j["id"]: j for j in live["jobs"]}
        assert jobs[first_id]["state"] == "running"
        assert jobs[waiting_id]["wait_reason"] == "lock" and jobs[waiting_id]["slot"] is None
        assert "queued/lock" in run("status").stdout
        assert script not in json.dumps(live)
    finally:
        gate.touch()
    done = json.loads(run("wait", first_id).stdout)
    admitted = json.loads(run("wait", waiting_id).stdout)
    assert admitted["started"] >= done["finished"] and admitted["last_wait_reason"] == "lock"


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
    receive:*_worker\ result*) printf 'partial'; exit 255 ;;
esac
exec /bin/sh -c "$remote_command"
""")
    ssh.chmod(0o700)
    settings = dict(PATH=str(fake) + os.pathsep + os.environ["PATH"], TEST_REMOTE=str(remote))
    unconfigured = run("exec", "--host", "fake", "--", "true", cwd=sub.parent, extra=settings, code=1)
    assert "NOT submitted" in unconfigured.stderr and "worker is not configured" in unconfigured.stderr
    offline = run("exec", "--host", "fake", "--", "true", cwd=sub.parent,
                  extra=settings | {"TEST_FAULT": "offline"}, code=1)
    assert offline.stderr.count("NOT submitted") == 1
    # Local setup in the isolated worker state avoids installing over a real remote.
    run("setup", "local", "--no-pause-on-memory-pressure", extra={"OUTLOAD_HOME": str(remote / ".outload")})
    probe = json.loads(run("probe", "--host", "fake", extra=settings).stdout)
    assert probe["ssh_connection"].split()[2] == "127.0.0.1" and probe["logical_cpus"] > 0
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
            # A stale lookup forces resume to send the saved bytes through accept again.
            run("resume", jid, extra=settings | {"TEST_FAULT": "unknown"})
            restored = json.loads(run("status", jid, extra=settings).stdout)
            rows = json.loads(run("stats", "--host", "fake", extra=settings).stdout)["recent"]
            row = next(row for row in rows if row["id"] == jid)
            for field in ("slot", "lock_name", "started"):
                assert row[field] == restored[field] == before[field]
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
