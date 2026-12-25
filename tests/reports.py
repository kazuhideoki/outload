"""Verify strict outputs and optional reports on the same job through the CLI."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import zipfile

CLI = Path(__file__).resolve().parents[1] / "outload"


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        home = root / "home"
        repo = root / "repo"
        work = repo / "app"
        work.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", repo], check=True)

        def run(*args, code=0):
            result = subprocess.run([CLI, *args], cwd=work, env=dict(os.environ, OUTLOAD_HOME=str(home)),
                                    capture_output=True, text=True, timeout=40)
            assert result.returncode == code, (args, result.stdout, result.stderr)
            run.stderr = result.stderr
            return result.stdout

        run("setup", "local")
        run("register", "local")
        flags = ("--output", "dist", "--report", "results/trace", "--report", "optional")
        make_both = "mkdir -p results/trace; echo trace >results/trace/a; echo product >dist"
        success = json.loads(run("exec", *flags, "--json", "--", "sh", "-c", make_both))
        assert success["execution"] == "succeeded" and success["delivery"] == "published"
        assert len(success["outputs"]) == len(success["reports"]) == 1
        assert Path(success["outputs"][0]).read_text() == "product\n"
        assert (Path(success["reports"][0]) / "a").read_text() == "trace\n"
        # A failed job must never publish a build product, even on a second receipt.
        dest = root / "delivery"
        failure = json.loads(run("exec", *flags, "--json", "--dest", dest, "--keep",
                                 "--", "sh", "-c", make_both + "; exit 17", code=17))
        assert failure["execution"] == "failed" and failure["task_exit_code"] == 17
        assert failure["outputs"] == [] and failure["reports"] == [str(dest / "results/trace")]
        assert success["missing_reports"] == failure["missing_reports"] == ["optional"]
        assert not (dest / "dist").exists()
        jid = failure["job"]
        assert json.loads(run("wait", jid, code=17))["artifacts"] == "available"
        run("resume", jid)
        again = json.loads(run("receive", jid, root / "again", "--json", "--release"))
        assert again["missing_reports"] == ["optional"]
        assert again["outputs"] == [] and Path(again["reports"][0], "a").read_text() == "trace\n"
        assert json.loads(run("status", jid))["artifacts"] == "purged"
        run("receive", jid, root / "gone", code=1)
        # Missing reports are optional. Missing required outputs still fail the job.
        for code in (0, 9):
            dest = root / f"none-{code}"
            none = json.loads(run("exec", "--json", "--dest", dest, "--report", "results",
                                  "--", "sh", "-c", f"exit {code}", code=code))
            assert none["missing_reports"] == ["results"]
            assert ("no reports produced" in run.stderr) == bool(code)
            assert none["reports"] == [] and none["artifacts"] == "absent" and not dest.exists()
            assert not (home / "jobs" / none["job"] / "result.zip").exists()
        missing = json.loads(run("exec", *flags, "--json", "--", "touch", "optional", code=1))
        assert not missing["outputs"] and Path(missing["reports"][0]).is_file()
        # Old files in preserved directories must not be mistaken for current reports.
        opts = ("exec", "--json", "--preserve", "app/cache", "--report", "cache/report")
        run(*opts, "--", "sh", "-c", "mkdir -p cache; touch cache/report")
        assert not json.loads(run(*opts, "--", "false", code=1))["reports"]
        run("exec", *flags, "--report", "Dist/sub", "--", "true", code=1)
        run("exec", "--report", "../bad", "--", "true", code=1)
        (work / "old").write_text("from input")
        old = json.loads(run("exec", "--json", "--report", "old", "--", "true", code=1))
        assert old["submission"] == "not_submitted" and "overlaps input" in old["error"]
        run("exec", "--dry-run", "--report", "old", "--", "true", code=1)
        # A forged archive cannot reintroduce a failed command's required output.
        jid = run("submit", *flags, "--", "sh", "-c", make_both + "; exit 10").strip()
        run("wait", jid, code=10)
        with zipfile.ZipFile(home / "jobs" / jid / "result.zip", "a") as z:
            z.writestr("dist", b"not a report")
        run("receive", jid, root / "bad", code=1)
        assert not (root / "bad").exists()
    print("PASS: required outputs, failed and partial reports, repeat receipt, cleanup, archive validation")


if __name__ == "__main__":
    main()
