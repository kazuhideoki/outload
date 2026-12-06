"""Check mixed compression and compatibility for both archive directions."""
from io import BytesIO
from pathlib import Path
import os
import subprocess
import runpy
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
    (root / "outload.toml").write_text(
        '[tasks.copy]\ninputs=["source"]\noutputs=["returned"]\ncommand=["cp","-R","source","returned"]\n'
    )
    env = dict(os.environ, OUTLOAD_HOME=str(root / "state"))
    def command(*args):
        return subprocess.check_output([cli["SCRIPT"], *args], cwd=root, env=env, text=True)

    command("setup", "local")
    jid = command("run", "copy", "--host", "local", "--keep", "--dest", "first").splitlines()[0]
    with zipfile.ZipFile(root / "state/jobs" / jid / "result.zip") as result:
        assert result.getinfo("returned/Bundle.ZIP").compress_type == zipfile.ZIP_STORED
        assert result.getinfo("returned/notes.txt").compress_type == zipfile.ZIP_DEFLATED
    command("receive", jid, "second")
    for destination in ("first", "second"):
        assert (root / destination / "returned/Bundle.ZIP").read_bytes() == (source / "Bundle.ZIP").read_bytes()
print("PASS: mixed compression and byte-exact input and result extraction")
