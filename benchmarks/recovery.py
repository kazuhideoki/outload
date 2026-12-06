"""Submit over one SSH route and recover the same job over another."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

cli = Path(__file__).resolve().parents[1] / "outload"
parser = argparse.ArgumentParser()
parser.add_argument("host")
parser.add_argument("send_ip")
parser.add_argument("receive_ip")
args = parser.parse_args()
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    repo = root / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", repo], check=True)
    shim = root / "ssh"
    shim.write_text("""#!/bin/sh
case "$FAULT" in
  absent) exit 255 ;;
  ack) /usr/bin/ssh -4 -o HostName="$BENCH_IP" "$@" >/dev/null && exit 255 ;;
  truncate) /usr/bin/ssh -4 -o HostName="$BENCH_IP" "$@" | head -c 16; exit 255 ;;
  *) exec /usr/bin/ssh -4 -o HostName="$BENCH_IP" "$@" ;;
esac
""")
    shim.chmod(0o700)
    env = dict(os.environ, OUTLOAD_HOME=str(root/"client-state"),
               PATH=str(root)+":"+os.environ["PATH"], BENCH_IP=args.send_ip)
    def call(*argv, fault="", success=True):
        res = subprocess.run([cli,*argv], cwd=repo, env=dict(env, FAULT=fault),
                             text=True, stdout=subprocess.PIPE)
        if (res.returncode == 0) != success:
            raise RuntimeError((argv,res.returncode,res.stdout))
        return res.stdout.strip()

    for name in (".env.bench","private","target/cache","node_modules/cache",".outload/client"):
        p = repo / name
        p.parent.mkdir(exist_ok=True)
        p.touch()
    (repo/"input").write_text("frozen")
    (repo/"run.sh").write_text("""#!/bin/sh
set -eu
test -L link
test "$(/usr/bin/stat -f %Lp input)" = 600
test "$(/usr/bin/stat -f %Lp run.sh)" = 700
for p in .git .env.bench private target node_modules .outload; do test ! -e "$p"; done
cat link > result
""")
    (repo/"run.sh").chmod(0o755)
    (repo/"link").symlink_to("input")
    (repo/"outload.toml").write_text('[tasks.bench]\ncommand=["./run.sh"]\noutputs=["result"]\nexclude=["private"]\n')
    (repo/"invalid").symlink_to(root)
    call("submit","bench","--host",args.host,success=False)
    (repo/"invalid").unlink()
    (repo/"invalid").symlink_to("../")
    call("submit","bench","--host",args.host,success=False)
    (repo/"invalid").unlink()
    jid = call("submit","bench","--host",args.host,fault="ack",success=False)
    (repo/"input").write_text("after submission")
    env["BENCH_IP"] = args.receive_ip
    call("resume",jid)
    call("wait",jid)
    before = json.loads(call("status",jid))
    call("receive",jid,str(root/"partial"),fault="truncate",success=False)
    assert not (root/"partial").exists()
    for name in ("first","second"):
        call("receive",jid,str(root/name))
        assert (root/name/"result").read_text() == "frozen"
    after = json.loads(call("status",jid))
    assert before["started"] == after["started"]
    call("release",jid)
    print(json.dumps({key:after[key] for key in ("id","state","submitted","started","finished","prepare_seconds","upload_bytes")}))
    # The worker has no row if the first connection fails before upload.
    pending = call("submit","bench","--host",args.host,fault="absent",success=False)
    (repo/"input").write_text("edited again")
    call("resume",pending)
    call("wait",pending)
    call("receive",pending,str(root/"resent"))
    assert (root/"resent"/"result").read_text() == "after submission"
    call("release",pending)
    print("PASS: saved input resent under original job ID", pending)
