"""Test personal project overlays, offline discovery, frozen helpers and group cleanup."""
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import zipfile

CLI = Path(__file__).resolve().parents[1] / "outload"


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        home = root / "state"
        env = dict(os.environ, OUTLOAD_HOME=str(home))
        repo = root / "repo"
        other = root / "second" / "repo"
        linked = root / "linked"
        for base in repo, other:
            subprocess.run(["git", "init", "-q", base], check=True)
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                        "commit", "-qm", "fixture", "--allow-empty"], cwd=repo, check=True)
        subprocess.run(["git", "worktree", "add", "-q", "--detach", linked], cwd=repo, check=True)

        def run(*args, cwd=repo, code=0):
            proc = subprocess.run([CLI, *args], cwd=cwd, capture_output=True, env=env, text=True, timeout=40)
            assert proc.returncode == code, (args, proc.stdout, proc.stderr)
            return proc.stdout

        empty = json.loads(run("context", "--json"))
        assert empty["profiles"] == {} and not home.exists()
        assert empty["guide"] == ""
        plain_context = run("context")
        assert "No personal setup" in plain_context and "Personal guide:" not in plain_context
        assert "outload exec [OPTIONS]" in plain_context and "outload resume ID" in plain_context
        folder = Path(empty["directory"])
        assert json.loads(run("context", "--json", cwd=linked))["directory"] == str(folder)
        assert json.loads(run("context", "--json", cwd=other))["directory"] != str(folder)
        (repo / "outload.toml").write_text('[project]\nexclude=["logs"]\n[profiles.browser]\nhelpers=["untrusted"]\n')
        (repo / "logs").touch()
        (repo / "ignored").touch()
        (repo / "browser-only-exclusion").touch()
        (repo / "app").mkdir()
        (folder / "scripts").mkdir(parents=True)
        (folder / "guide.md").write_text("Use the browser profile.")
        (folder / "config.toml").write_text("""
[project]
exclude = ["ignored"]
[profiles.browser]
exclude = ["browser-only-exclusion"]
reports = ["diagnostics"]
helpers = ["run-browser"]
[profiles.at-app]
cwd = "app"
[profiles.bad]
helpers = ["unsafe"]
""")
        script = folder / "scripts/run-browser"
        script.write_text('#!/bin/sh\nset -eu\ntest "$OUTLOAD_SCRIPTS/run-browser" = "$0"\n'
                          'test ! -e ./run-browser\necho original >diagnostics\nexit 12\n')
        script.chmod(0o700)
        (folder / "scripts/unrelated").write_text("not for this command")
        (folder / "scripts/unsafe").symlink_to(script)
        overview = json.loads(run("context", "--json", "-P", "browser", cwd=repo / "app"))
        assert overview["cwd"] == "app" and overview["effective"]["exclude"] == ["logs", "ignored", "browser-only-exclusion"]
        assert overview["helpers"] == ["run-browser", "unrelated"]
        assert overview["guide"] == "Use the browser profile."
        guided = run("context", cwd=linked)
        assert guided.index("Execution guide:") < guided.index("Personal guide:") < guided.index("Use the browser")
        assert not json.loads(run("context", "--json", cwd=other))["helpers"]
        run("exec", "--dry-run", "-P", "bad", "--", "true", code=1)
        run("context", "-P", "missing", code=1)
        assert json.loads(run("context", "-P", "at-app", "--json"))["effective"]["cwd"] == "app"
        scoped = ("exec", "--dry-run", "-P", "at-app", "--", "true")
        run(*scoped, code=1)
        run(*scoped, cwd=repo / "app")
        flags = ("-P", "browser", "--", "run-browser")
        preview = json.loads(run("exec", "--lock", "port:8080", "--dry-run", *flags))
        assert preview["files"] == ["outload.toml"] and preview["helpers"] == ["run-browser"]
        assert preview["reports"] == ["diagnostics"] and preview["lock_name"] == "port:8080"
        plain = json.loads(run("exec", "--dry-run", "--", "true"))
        assert not plain["helpers"] and not plain["reports"] and plain["lock_name"] is None
        assert "browser-only-exclusion" in plain["files"]
        run("setup", "local")
        run("register", "local")
        assert "outload submit" in plain_context and "outload context --live" in plain_context
        assert "CPU:" in run("context", "--live")
        live = json.loads(run("context", "--live", "--json", "--host", "local"))
        assert not live["worker"]["jobs"] and live["worker"]["logical_cpus"] > 0
        # Hold a resource lock while inspecting the frozen input.
        gate = run("submit", "--lock", "test", "--", "sleep", "60").strip()
        try:
            jid = run("submit", "--lock", "test", *flags, cwd=repo / "app").strip()
            script.write_text("changed after acceptance")
            with zipfile.ZipFile(home / "jobs" / jid / "input.zip") as archive:
                assert "helpers/run-browser" in archive.namelist()
                assert "helpers/unrelated" not in archive.namelist()
        finally:
            run("cancel", gate)
        row = json.loads(run("wait", jid, code=12))
        assert row["lock_name"] == "test" and row["profile"] == "browser"
        run("receive", jid, root / "delivery")
        assert (root / "delivery/diagnostics").read_text().strip() == "original"
        assert not (home / "jobs" / jid / "helpers").exists()
        run("exec", "--", "sh", "-c", 'test -z "$OUTLOAD_SCRIPTS" && ! command -v run-browser')
        # The parent does not join its server. Until cleanup even SIGTERM is ignored.
        (repo / "server.py").write_text("""
import signal, socket, time
from pathlib import Path
signal.signal(signal.SIGTERM, signal.SIG_IGN)
s = socket.socket()
s.bind(('127.0.0.1', 0))
s.listen()
Path('port').write_text(str(s.getsockname()[1]))
time.sleep(30)
""")
        (repo / "start.py").write_text("""
from pathlib import Path
import sys, subprocess, time
p = subprocess.Popen([sys.executable, 'server.py'], close_fds=False)
for _ in range(100):
    if Path('port').exists(): break
    time.sleep(0.05)
else: raise TimeoutError('server never listened')
sys.exit(int(sys.argv[1]))
""")
        for code in (0, 11):
            result = json.loads(run("exec", "--json", "--report", "port", "--",
                                    "python3", "start.py", str(code), code=code))
            with socket.socket() as check:
                check.bind(("127.0.0.1", int(Path(result["reports"][0]).read_text())))
    print("PASS: project discovery, linked worktrees, explicit helpers, frozen inputs and server cleanup")


if __name__ == "__main__":
    main()
