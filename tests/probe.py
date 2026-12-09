"""Check diagnostic route selection without depending on the Mac's active network."""
from pathlib import Path
import runpy
import subprocess
from unittest.mock import patch

probe_interface = runpy.run_path(str(Path(__file__).resolve().parents[1] / "outload"))["probe_interface"]
config = "    inet6 fe80::1%bridge0 prefixlen 64 scopeid 0x4\n"
connection = "fe80::1%en7 12345 fe80::2%en7 22"
success = subprocess.CompletedProcess([], 0, stdout=" interface: bridge0\n")
with patch("sys.platform", "darwin"), patch("subprocess.run") as run:
    run.side_effect = [subprocess.CompletedProcess([], 0, stdout=config), success]
    assert probe_interface(connection) == "bridge0"
    assert run.call_args.args[0][-1] == "fe80::2%bridge0"
    run.side_effect = [subprocess.CompletedProcess([], 0, stdout=config.replace("::1", "::3"))]
    assert probe_interface(connection) is None
    run.side_effect = [success]
    assert probe_interface("127.0.0.1 12345 127.0.0.2 22") == "bridge0"
    assert probe_interface("malformed") is None
print("PASS: probe resolves link-local destinations using the client's scope")
