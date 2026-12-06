"""Run 'before' with the cable attached and 'after' with it unplugged."""
import argparse
import json
import os
import re
from pathlib import Path
import subprocess
import zipfile

parser = argparse.ArgumentParser()
parser.add_argument("phase", choices=["before","after"])
parser.add_argument("directory", type=Path)
parser.add_argument("host")
parser.add_argument("bridge_ip")
args = parser.parse_args()
root = args.directory.resolve()
repo = root / "repo"
cli = Path(__file__).resolve().parents[1] / "outload"
env = dict(os.environ, OUTLOAD_HOME=str(root/"state"))

def call(*command):
    return subprocess.check_output([cli, *command], cwd=repo, env=env, text=True).strip()

def connection(ssh):
    return subprocess.check_output(ssh+[args.host, "printenv SSH_CONNECTION"], text=True).strip()

if args.phase == "before":
    repo.mkdir(parents=True)
    (repo/"sample").write_text("before cable removal\n")
    with zipfile.ZipFile(repo/"sample.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.write(repo/"sample", "sample")
    (repo/"outload.toml").write_text('[tasks.cable]\ninputs=["sample","sample.zip"]\ncommand=["cp","sample","result"]\noutputs=["result","sample.zip"]\n')
    shim = root/"ssh"
    shim.write_text('#!/bin/sh\nexec /usr/bin/ssh -4 -o HostName="$BRIDGE_IP" "$@"\n')
    shim.chmod(0o700)
    env.update(BRIDGE_IP=args.bridge_ip, PATH=str(root)+":"+env["PATH"])
    actual = connection(["ssh","-4","-o","HostName="+args.bridge_ip])
    if actual.split()[2] != args.bridge_ip:
        raise ValueError("SSH did not use the requested bridge address")
    jid = call("submit","cable","--host",args.host)
    (root/"jid").write_text(jid)
    (root/"original.zip").write_bytes((repo/"sample.zip").read_bytes())
    (repo/"sample.zip").unlink()
    (repo/"sample").write_text("edited after acceptance\n")
    call("wait",jid)
    print(jid)
else:
    probe = subprocess.run(["ssh","-4","-o","ConnectTimeout=3","-o","ConnectionAttempts=1",
                            "-o","HostName="+args.bridge_ip,args.host,"true"])
    if probe.returncode == 0:
        raise SystemExit("Bridge address still reachable")
    actual = connection(["ssh","-o","ConnectTimeout=8"])
    peer = actual.split()[2]
    if peer.startswith("fe80:"):
        local = actual.split()[0].split("%")[0]
        config = subprocess.check_output(["ifconfig"], text=True)
        scope = re.search(re.escape(local) + r"%(\w+)", config)[1]
        peer = peer.split("%")[0] + "%" + scope
    family = ["-inet6"] if ":" in peer else []
    route = subprocess.check_output(["route","-n","get",*family,peer], text=True)
    print("Recovery interface:", re.search(r"interface: (\S+)", route)[1])
    jid = (root/"jid").read_text()
    call("resume",jid)
    for name in ["first","second"]:
        if not (root/name).exists():
            call("receive",jid,str(root/name))
        assert (root/name/"result").read_text() == "before cable removal\n"
        assert (root/name/"sample.zip").read_bytes() == (root/"original.zip").read_bytes()
    status = json.loads(call("status",jid))
    print(json.dumps({k:status[k] for k in ("id","state","started","finished","input_sha256")}))
    call("release",jid)
