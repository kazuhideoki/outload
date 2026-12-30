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
    parser.add_argument("--configured", action="store_true", help="reuse worker policy")
    options = parser.parse_args()
    host = options.host
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        env = dict(os.environ, OUTLOAD_HOME=str(root / "state"))

        def cmd(*args, repo=root, check=True, extra_env=None):
            return subprocess.run([CLI, *args], cwd=repo, env=env | (extra_env or {}), capture_output=True,
                                  text=True, check=check, timeout=35)

        def status(jid):
            return json.loads(cmd("status", jid).stdout)

        if not options.configured:
            cmd("setup", host)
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
            (repo / "job.py").write_text(script)

        def submit(task, repo, *flags):
            seconds, code = {"heavy": (6, 0), "light": (3, 0), "fail": (0, 7)}[task]
            return cmd("submit", *flags, "--host", host, "--output", "result", "--",
                       "python3", "job.py", str(seconds), str(code), repo=root / repo).stdout.strip()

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
        assert c["started"] < b["finished"] and c["slot"] != b["slot"]
        assert c["pool"] == b["pool"] != a["pool"]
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
        assert cmd("receive", failure, "failed-output", check=False).returncode
        # A failed diagnostic job can be resumed without supplying its secret
        # again. Never include the fixture value in the command or report.
        (root / "first/check.py").write_text(
            "import os, pathlib, sys\n"
            "assert len(os.environ['TEST_PROBE']) == 48\n"
            "pathlib.Path('product').touch()\n"
            "pathlib.Path('details').write_text('diagnostic')\n"
            "sys.exit(17)\n")
        report = cmd("submit", "--host", host, "--pass-secret", "TEST_PROBE",
                     "--output", "product", "--report", "details", "--report", "missing",
                     "--", "python3", "check.py", repo=root / "first",
                     extra_env={"TEST_PROBE": os.urandom(24).hex()}).stdout.strip()
        assert cmd("wait", report, check=False).returncode == 17
        started = status(report)["started"]
        cmd("resume", report)
        for dest in ("report-one", "report-two"):
            published = json.loads(cmd("receive", report, dest, "--json").stdout)
            assert published["outputs"] == [] and not (root / dest / "product").exists()
            assert published["reports"] == [str(root / dest / "details")]
            assert (root / dest / "details").read_text() == "diagnostic"
        assert status(report)["started"] == started
        cmd("release", report)
        print("PASS: temporary secret, failed diagnostic job and repeat report delivery")
        # A named resource lock spans repositories on this worker account.
        shared = ("--lock", "acceptance-" + os.urandom(8).hex())
        one, two = [submit("light", repo, *shared) for repo in ("first", "second")]
        for jid in (one, two):
            cmd("wait", jid)
        assert status(two)["started"] >= status(one)["finished"]
        assert status(two)["last_wait_reason"] == "lock"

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
            lost = cmd("submit", "--host", host, "--output", "result", "--", "python3", "job.py", "1", "0", repo=root / "first", check=False,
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
        print("PASS: concurrent repositories, isolated parallel slots and worker locks, frozen inputs, retry, repeat receipt, failure logs")


if __name__ == "__main__":
    main()
