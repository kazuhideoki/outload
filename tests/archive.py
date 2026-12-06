"""Check mixed compression and compatibility for both archive directions."""
from io import BytesIO
from pathlib import Path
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
print("PASS: mixed compression and byte-exact input and result extraction")
