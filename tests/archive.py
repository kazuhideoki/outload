"""Check mixed compression and compatibility for both archive directions."""
from io import BytesIO
from pathlib import Path
import os
import subprocess
import runpy
import sys
import tempfile
import zipfile

cli = runpy.run_path(str(Path(__file__).resolve().parents[1] / "outload"))
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp).resolve()
    source = root / "source"
    source.mkdir()
    text = b"alpha\n" * 2000
    (source / "notes.txt").write_bytes(text)
    with zipfile.ZipFile(source / "Bundle.ZIP", "w", zipfile.ZIP_DEFLATED) as inner:
        inner.writestr("notes.txt", text)
    for prefix, stage in [("src/", "input"), ("", "result")]:
        stream = BytesIO()
        with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as wrapper:
            cli["pack"](wrapper, root, ["source"], prefix)
        with zipfile.ZipFile(stream) as wrapper:
            assert wrapper.getinfo(prefix + "source/notes.txt").compress_type == zipfile.ZIP_DEFLATED
            assert wrapper.getinfo(prefix + "source/Bundle.ZIP").compress_type == zipfile.ZIP_STORED
            cli["unpack"](wrapper, root / stage, prefix)
        assert (root / stage / "source/notes.txt").read_bytes() == text
        assert (root / stage / "source/Bundle.ZIP").read_bytes() == (source / "Bundle.ZIP").read_bytes()
    subprocess.run(["git", "init", "-q", root], check=True)
    (root / ".gitignore").write_text("state/\ninput/\nresult/\n")
    env = dict(os.environ, OUTLOAD_HOME=str(root / "state"))
    def command(*args):
        return subprocess.check_output([cli["SCRIPT"], *args], cwd=root, env=env, text=True)

    command("setup", "local")
    jid = command("submit", "--host", "local", "--output", "returned", "--", "cp", "-R", "source", "returned").strip()
    command("wait", jid)
    command("receive", jid, "first")
    command("receive", jid, "second")
    for destination in ("first", "second"):
        assert (root / destination / "returned/Bundle.ZIP").read_bytes() == (source / "Bundle.ZIP").read_bytes()
    if sys.platform == "darwin":
        app = source / "dist" / "Sample App.app"
        executable = app / "Contents/Frameworks/Example.framework/Versions/A/Example"
        executable.parent.mkdir(parents=True)
        executable.write_bytes(b"fixture")
        executable.chmod(0o751)
        framework = executable.parents[2]
        (framework / "Versions/Current").symlink_to("A")
        (framework / "Example").symlink_to("Versions/Current/Example")
        subprocess.run(["/usr/bin/xattr", "-w", "com.outload.test", "bundle metadata", app], check=True)
        archive = root / "bundle.zip"
        name = "dist/Sample App.app"
        cli["archive_outputs"](archive, source, [name])
        with zipfile.ZipFile(archive) as bundle:
            cli["validate_result"](bundle, [name])
        unpacked = root / "native"
        subprocess.run(["ditto", "-x", "-k", archive, unpacked], check=True)
        delivered = unpacked / name
        assert subprocess.check_output(["/usr/bin/xattr", "-p", "com.outload.test", delivered]).rstrip() == b"bundle metadata"
        link = delivered / (framework / "Example").relative_to(app)
        assert link.is_symlink() and link.read_bytes() == b"fixture"
        assert link.stat().st_mode & 0o777 == 0o751
print("PASS: mixed compression and byte-exact input and result extraction")
