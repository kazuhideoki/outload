"""Check temporary secrets, queue cleanup and recovery without real credentials."""
import json
import os
from pathlib import Path
import secrets
import stat
import subprocess
import tempfile
import time
import zipfile

CLI = Path(__file__).resolve().parents[1] / "outload"


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        repo = root / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", repo], check=True)
        home = root / "state"
        env = dict(os.environ, OUTLOAD_HOME=str(home))
        first, second = secrets.token_hex(24), secrets.token_hex(24)

        def sanitized(data):
            for value in (first, second):
                assert value.encode() not in data

        def run(*args, code=0, extra=None):
            proc = subprocess.run([CLI, *args], env=env | (extra or {}), cwd=repo, capture_output=True,
                                  text=True, timeout=45)
            sanitized((proc.stdout + proc.stderr).encode())
            assert proc.returncode == code, (args, proc.stdout, proc.stderr)
            return proc.stdout

        def inspect_archive(path):
            with zipfile.ZipFile(path) as archive:
                for name in archive.namelist():
                    sanitized(archive.read(name))

        run("setup", "local", "--no-pause-on-memory-pressure")
        run("register", "local")
        info = json.loads(run("context", "--json"))
        folder = Path(info["directory"])
        folder.mkdir(parents=True)
        (folder / "config.toml").write_text('[profiles.check]\nsecrets=["MY_TOKEN"]\n')
        secrets_file = repo / "private.txt"
        secrets_file.write_text("# literal values\nMY_TOKEN=" + first + '=end\r\nMY_SECOND="' + second + '\u2028EXTRA=x"\n')
        os.link(secrets_file, repo / "also-private")
        file_args = ("--secret-env-file", secrets_file)
        malformed = root / "malformed"
        malformed.write_text("MY_TOKEN=" + first + "\n" + second)
        run("exec", "--secret-env-file", malformed, "--", "true", code=1)
        preview = json.loads(run("exec", "--dry-run", *file_args, "--include", "private.txt", "--", "true"))
        assert preview["secrets"] == ["MY_SECOND", "MY_TOKEN"] and not preview["files"]
        run("exec", "--preflight", *file_args, "--", "true")
        run("exec", "--env", "MY_TOKEN=no", *file_args, "--", "true", code=1)
        run("exec", "--pass-secret", "MISSING_SECRET_22", "--", "true", code=1)
        run("exec", "--pass-secret", "OUTLOAD_JOB_ID", "--", "true", code=1)
        command = ("--", "python3", "-c",
                   "import os; assert len(os.environ['MY_TOKEN']) == 52; "
                   "assert os.environ['MY_TOKEN'].endswith('=end'); "
                   "assert 'MY_SECOND' not in os.environ")
        run("exec", "-P", "check", *file_args, *command)
        run("exec", *file_args, "--", "python3", "-c",
            """import os
value = os.environ["MY_SECOND"]
assert value.startswith('"') and value.endswith(chr(0x2028) + 'EXTRA=x"')
assert "EXTRA" not in os.environ and not os.path.exists("private.txt")
""")
        # An env file is excluded by identity even for explicit includes.
        secrets_file.unlink()
        (repo / "also-private").unlink()
        # Hold the resource lock while inspecting the worker's waiting-only copy.
        gate = run("submit", "--lock", "gate", "--", "sleep", "60").strip()
        client = home / "client"
        worker = home / "jobs"
        pending = home / "secrets"
        flags = ("--lock", "gate", "--pass-secret", "MY_TOKEN")
        token = {"MY_TOKEN": first}
        try:
            jid = run("submit", *flags, "--", "true", extra=token).strip()
            secret = pending / jid
            assert stat.S_IMODE(secret.stat().st_mode) == 0o600
            assert json.loads(secret.read_text()) == token
            inspect_archive(worker / jid / "input.zip")
            assert not (client / jid / "input.zip").exists()
            run("resume", jid)
            run("gc", "--worker-only")
            assert secret.exists()
            run("cancel", jid)
            assert not secret.exists()
            run("wait", jid, code=130)
        finally:
            run("cancel", gate)
            run("wait", gate, code=130)

        # The final launcher has already unlinked the file during command execution.
        check = """import os,time
from pathlib import Path
assert len(os.environ['MY_TOKEN']) == 48
Path('diagnostics').write_text('ok')
time.sleep(2)
raise SystemExit(23)
"""
        jid = run("submit", *flags, "--report", "diagnostics", "--", "python3", "-c", check, extra=token).strip()
        deadline = time.monotonic() + 12
        while True:
            slot = json.loads(run("status", jid))["slot"]
            if slot and (home / "workspaces" / slot / "diagnostics").exists():
                break
            assert time.monotonic() < deadline
            time.sleep(0.05)
        assert not (pending / jid).exists()
        for path in (worker / jid).iterdir():
            sanitized(path.read_bytes())
        run("wait", jid, code=23)
        run("receive", jid, root / "reports")
        run("stats")
        run("logs", jid)
        run("status", jid)
        assert (root / "reports/diagnostics").read_text() == "ok"
        # A crash before SQLite commit can leave an unaccepted orphan.
        orphan = pending / ("f" * 32)
        orphan.write_text(first)
        (pending / "not-a-job").touch()
        run("gc", "--worker-only", "--dry-run")
        assert orphan.exists()
        run("gc", "--worker-only")
        assert not orphan.exists()
        assert (pending / "not-a-job").is_file()
        (pending / "not-a-job").unlink()

        # Simulate a transport failure before upload, then lose an acknowledgment.
        shim = root / "ssh"
        shim.write_text("""#!/bin/sh
cd "$FAKE_HOME" || exit 1
for cmd do :; done
test -z "$MY_TOKEN" || exit 50
case "$FAULT:$cmd" in
  offline:*submit-command*) exit 255 ;;
  lost:*submit-command*) /bin/sh -c "$cmd" >/dev/null; exit 255 ;;
  stale:*lookup*) echo null; exit 0 ;;
esac
exec /bin/sh -c "$cmd"
""")
        shim.chmod(0o700)
        (root / ".outload/bin").mkdir(parents=True)
        (root / ".outload/bin/outload").symlink_to(CLI)
        (root / ".outload/bin/python").symlink_to(__import__("sys").executable)
        settings = dict(FAKE_HOME=str(root), PATH=str(root) + os.pathsep + env["PATH"])
        force = settings | token
        check = "import os;assert len(os.environ['MY_TOKEN']) == 48"
        jid = run("submit", "--host", "fake", *flags, "--", "python3", "-c", check,
                  extra=force | {"FAULT": "offline"}, code=1).strip()
        inspect_archive(client / jid / "input.zip")
        run("resume", jid, extra=settings, code=1)
        recovery = root / "recovery"
        recovery.write_text("MY_TOKEN=" + second)
        run("resume", jid, "--secret-env-file", recovery, extra=settings)
        run("wait", jid, extra=settings)
        run("resume", jid, extra=force)
        gate = run("submit", "--lock", "gate", "--", "sleep", "60").strip()
        try:
            jid = run("submit", "--host", "fake", *flags, "--", "true",
                      extra=force | {"FAULT": "lost"}, code=1).strip()
            assert json.loads((pending / jid).read_text()) == token
            run("resume", jid, "--secret-env-file", recovery, extra=settings | {"FAULT": "stale"})
            assert json.loads((pending / jid).read_text()) == token
            run("resume", jid, extra=settings)
        finally:
            run("cancel", gate)
        run("wait", jid, extra=settings)
        assert not list(pending.iterdir())
        for path in home.rglob("*"):
            if path.is_file():
                sanitized(path.read_bytes())
                if path.suffix == ".zip":
                    inspect_archive(path)
    print("PASS: secret separation, scoped environment, queue, cancel, orphan GC, lost responses and retry")


if __name__ == "__main__":
    main()
