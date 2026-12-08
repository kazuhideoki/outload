"""Check CPU accounting, workspace reuse, admission and cancellation via the CLI."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

CLI = Path(__file__).resolve().parents[1] / "outload"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="local")
    host = parser.parse_args().host
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "repo"
        repo.mkdir()
        env = dict(os.environ, OUTLOAD_HOME=str(Path(tmp) / "state"))

        def run(*args, check=True):
            result = subprocess.run([CLI, *args], cwd=repo, env=env, text=True, capture_output=True,
                                    timeout=45)
            if check and result.returncode:
                raise AssertionError((args, result.stdout, result.stderr))
            return result

        subprocess.run(["git", "init", "-q", repo], check=True)
        (repo / ".gitignore").write_text("ignored\n")
        (repo / "ignored").write_text("ignored")
        (repo / ".env").write_text("fixture")
        (repo / "source").write_text("one")
        subprocess.run(["git", "add", "source"], cwd=repo, check=True)
        (repo / "link").symlink_to("source")
        (repo / "old").write_text("stale")
        (repo / "task.py").write_text("""
import os
from pathlib import Path
assert os.environ["OUTLOAD_EXECUTING"] == "1"
assert not Path(".env").exists() and not Path("ignored").exists()
value = Path("link").read_text()
cache = Path("node_modules/cached")
if value == "two":
    assert cache.read_text() == "one"
    assert not Path("old").exists()
cache.parent.mkdir(exist_ok=True)
cache.write_text(value)
Path("report").write_text(value)
print(sum(x*x for x in range(500000)))
""")
        (repo / "outload.toml").write_text("""
[project]
name = "policy-fixture"
[tasks.build]
cpu = 180
lane = "build"
exclude = [".*"]
command = ["python3", "task.py"]
outputs = ["report"]
[tasks.sleep]
cpu = 25
command = ["sleep", "120"]
[tasks.hold]
cpu = 25
command = ["sleep", "120"]
""")
        run("setup", host, "--cpu-budget", "150", "--min-free-gib", "999999999")
        run("register", host)
        for value in ("one", "two"):
            if value == "two":
                (repo / "source").write_text(value)
                (repo / "old").unlink()
            dest = Path(tmp) / value
            result = run("run", "build", "--dest", str(dest))
            assert (dest / "report").read_text() == value
            jid = result.stdout.splitlines()[0]
            assert json.loads(run("status", jid).stdout)["cpu"] == 150
        rejected = run("run", "build", "--dest", str(dest), check=False)
        assert rejected.returncode != 0 and not rejected.stdout.strip()
        stats = json.loads(run("stats", "build").stdout)
        assert stats["summary"][0]["samples"] >= 2
        recent = stats["recent"][0]
        assert recent["cpu_source"] == "explicit" and recent["requested_cpu"] == 180 and recent["reserved_cpu"] == 150
        assert recent["cpu_seconds"] > 0 and recent["elapsed"] > 0 and recent["measured_cpu"] > 0

        first = run("submit", "sleep").stdout.strip()
        for _ in range(20):
            if json.loads(run("status", first).stdout)["state"] == "running":
                break
            time.sleep(0.15)
        second = run("submit", "hold").stdout.strip()
        time.sleep(1)
        assert json.loads(run("status", second).stdout)["state"] == "queued"
        run("cancel", second)
        run("cancel", first)
        for jid in (first, second):
            assert run("wait", jid, check=False).returncode == 130
            assert json.loads(run("status", jid).stdout)["state"] == "cancelled"
        print("PASS: registered worker, CPU stats, pressure gate, cancellation, Git inputs, symlinks, persistent lane")


if __name__ == "__main__":
    main()
