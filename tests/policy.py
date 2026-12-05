"""Verify host limits, pressure gates, and snapshot boundaries on an isolated worker."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

CLI = Path(__file__).resolve().parents[1] / "outload"


def main():
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "repo"
        repo.mkdir()
        env = dict(os.environ, OUTLOAD_HOME=str(Path(tmp) / "state"))

        def run(*args, check=True):
            return subprocess.run([CLI, *args], cwd=repo, env=env, text=True, capture_output=True,
                                  check=check, timeout=15)

        (repo / "files").mkdir()
        (repo / "files/.env").write_text("test only")
        task = dict(command=["python3", "-c", "from pathlib import Path; assert not Path('files/.env').exists()"],
                    inputs=["files"], exclude=["*.env"], slots=4)
        (repo / "outload.json").write_text(json.dumps(dict(tasks={"check": task})))
        run("setup", "local", "--capacity", "1", "--min-free-gib", "999999999")
        jid = run("submit", "check", "--host", "local").stdout.strip()
        time.sleep(1)
        assert json.loads(run("status", jid).stdout)["state"] == "queued"
        assert run("logs", jid).stdout == ""
        run("setup", "local", "--capacity", "1")
        info = json.loads(run("wait", jid).stdout)
        assert info["state"] == "succeeded" and info["slots"] == 1
        (repo / "files/link").symlink_to(repo.parent)
        assert run("submit", "check", "--host", "local", check=False).returncode != 0
        print("PASS: disk gate, capacity clamp, excluded inputs and symlink rejection")


if __name__ == "__main__":
    main()
