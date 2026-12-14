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

# Exercise the physical path separately from the tunnel address and default path.
route_info = runpy.run_path(str(Path(__file__).resolve().parents[1] / "outload"))["route_info"]
peer = "100.100.0.1 43210 100.100.0.2 22"


def observation(direct, expensive, trusted=False, extra=""):
    def inspect(*cmd, **kwargs):
        if cmd[0] == "tailscale":
            return '{"Peer":{"id":{"TailscaleIPs":["100.100.0.2"],"CurAddr":"' + direct + '"}}}'
        if cmd[0] == "/sbin/route":
            return "gateway: 192.168.0.1\ninterface: en7\n"
        if cmd[0] == "/usr/sbin/networksetup":
            return "Hardware Port: Wi-Fi\nDevice: en7\n"
        if cmd[0] == "/sbin/ifconfig":
            return "inet 192.168.0.2 netmask 0xffffff00"
        if cmd[0] == "/usr/sbin/arp":
            return "? (192.168.0.1) at 1:2:3:4:5:6 on en7"
        raise AssertionError(cmd)

    config = {"unmetered": ["en7/1:2:3:4:5:6"]} if trusted else {}
    with patch("sys.platform", "darwin"), patch.dict(route_info.__globals__, {
        "probe_interface": lambda c: "utun2" if c == peer else "en7",
        "path_flags": lambda interface: ("en7 limited" if expensive else "en7 normal") + extra,
        "inspect_text": inspect, "network_config": lambda: config,
    }):
        return route_info("builder", peer)


direct = observation("192.168.0.3:443", True)
assert direct["cost"] == "local" and direct["underlay"] == "en7" and direct["medium"] == "Wi-Fi"
assert observation("10.1.2.3:443", False)["cost"] == "unknown"
assert observation("8.8.8.8:443", True, True)["cost"] == "metered"
assert observation("", False, True)["cost"] == "unmetered"
assert observation("", False)["cost"] == "unknown"
print("PASS: local, metered, unmetered and unknown tunnel underlays")
assert observation("", False, False, "\nen17 limited\nen0 limited")["cost"] == "unknown"
assert observation("", False, True, "\nen0 limited")["cost"] == "unmetered"
