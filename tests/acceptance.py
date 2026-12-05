"""Exercise the public CLI against a local or explicitly selected SSH worker."""
import argparse
import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import shutil
import tempfile

CLI = Path(__file__).resolve().parents[1] / "outload"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="local")
    host = parser.parse_args().host
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        env = dict(os.environ, OUTLOAD_HOME=str(root / "state"))

        def cmd(*args, repo=root, check=True, extra_env=None):
            return subprocess.run([CLI, *args], cwd=repo, env=env | (extra_env or {}), capture_output=True,
                                  text=True, check=check, timeout=35)

        def status(jid):
            return json.loads(cmd("status", jid).stdout)

        cmd("setup", host, "--capacity", "3")
        for name in ("first", "second"):
            repo = root / name
            repo.mkdir()
            subprocess.run(["git", "init", "-q", repo], check=True)
            (repo / "input").write_text("original")
            (repo / ".env").write_text("fixture")
            script = ("from pathlib import Path; import os,time,sys; "
                      "assert not Path('.env').exists(); "
                      "p=Path(os.environ['OUTLOAD_CACHE'])/os.environ['OUTLOAD_JOB_ID']; "
                      "p.touch(exist_ok=False); time.sleep(float(sys.argv[1])); "
                      "Path('result').write_text(Path('input').read_text()); "
                      "print('finished'); sys.exit(int(sys.argv[2]))")
            tasks = {}
            for task, slots, seconds, exit_code in (("heavy", 2, 6, 0), ("light", 1, 1, 0),
                                                     ("fail", 1, 0, 7)):
                tasks[task] = dict(command=["python3", "-c", script, str(seconds), str(exit_code)],
                                   inputs=["input"], outputs=["result"], slots=slots)
            (repo / "outload.json").write_text(json.dumps(dict(tasks=tasks)))

        def submit(task, repo):
            return cmd("submit", task, "--host", host, repo=root / repo).stdout.strip()

        with concurrent.futures.ThreadPoolExecutor() as pool:
            heavy_future = pool.submit(submit, "heavy", "first")
            light_future = pool.submit(submit, "light", "second")
            heavy, light = heavy_future.result(), light_future.result()
        next_job = submit("heavy", "second")
        (root / "second/input").write_text("edited after submission")
        for jid in (heavy, light, next_job):
            cmd("resume", jid)
            cmd("wait", jid)
        a, b, c = map(status, (heavy, light, next_job))
        assert max(a["started"], b["started"]) < min(a["finished"], b["finished"])
        assert c["started"] >= a["finished"]
        cmd("receive", next_job, "result-one")
        cmd("resume", next_job)
        cmd("receive", next_job, "result-two")
        for dest in ("result-one", "result-two"):
            assert (root / dest / "result").read_text() == "original"
        assert status(next_job)["started"] == c["started"]
        assert cmd("receive", next_job, "result-one", check=False).returncode != 0
        failure = submit("fail", "first")
        assert cmd("wait", failure, check=False).returncode == 7
        assert "finished" in cmd("logs", failure).stdout
        cmd("receive", failure, "failed-output")
        # Two one-slot jobs using the same persistent cache must serialize.
        lane_jobs = [submit("light", "first") for _ in range(2)]
        for jid in lane_jobs:
            cmd("wait", jid)
        assert status(lane_jobs[1])["started"] >= status(lane_jobs[0])["finished"]

        if host != "local":
            fake_bin = root / "fault-bin"
            fake_bin.mkdir()
            # Preserve the real server action, then drop its acknowledgment or truncate its output.
            shim = fake_bin / "ssh"
            shim.write_text("#!/bin/sh\n" + """
case "$OUTLOAD_TEST_FAULT" in
  ack) "$REAL_SSH" "$@" >/dev/null || exit $? ;;
  receive) "$REAL_SSH" "$@" | head -c 16 ;;
esac
exit 255
""")
            shim.chmod(0o700)
            fault = dict(PATH=str(fake_bin) + os.pathsep + env["PATH"], REAL_SSH=shutil.which("ssh"))
            lost = cmd("submit", "light", "--host", host, repo=root / "first", check=False,
                       extra_env=fault | {"OUTLOAD_TEST_FAULT": "ack"})
            assert lost.returncode != 0
            jid = lost.stdout.strip()
            cmd("resume", jid)
            cmd("wait", jid)
            before = status(jid)["started"]
            partial = cmd("receive", jid, "partial", check=False,
                          extra_env=fault | {"OUTLOAD_TEST_FAULT": "receive"})
            assert partial.returncode != 0 and not (root / "partial").exists()
            cmd("receive", jid, "partial")
            assert status(jid)["started"] == before
            print("PASS: lost acknowledgment and truncated download over SSH")

        print(json.dumps({k: status(next_job)[k] for k in
                          ("prepare_seconds", "upload_bytes", "upload_seconds", "receipt")}))
        print("PASS: concurrent repositories, shared slots, frozen inputs, retry, repeat receipt, failure logs")


if __name__ == "__main__":
    main()
