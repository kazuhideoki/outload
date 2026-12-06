"""Compare tar streams, tar wrapped in ZIP, and rsync for a frozen synthetic source."""
import argparse
import json
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
import time
import zipfile

from transfer import cpu, fixtures, lib

parser = argparse.ArgumentParser()
parser.add_argument("host")
parser.add_argument("ips", nargs="+")
parser.add_argument("--repeats", type=int, default=3)
args = parser.parse_args()
with tempfile.TemporaryDirectory() as tmp:
    base = Path(tmp).resolve()
    fixtures(base)
    for ip in args.ips:
        shell = ["ssh", "-4", "-o", "BatchMode=yes", "-o", "ControlPath=none", "-o", "HostName="+ip]
        ssh = shell + [args.host]
        dest = subprocess.check_output(ssh + ["mktemp -d /tmp/outload-alt.XXXXXXXX"], text=True).strip()
        if not re.fullmatch(r"/tmp/outload-alt\.[A-Za-z0-9]+", dest):
            raise ValueError(dest)
        try:
            for trial in range(args.repeats+1):
                frozen = base / "frozen"
                work = base / "work"
                shutil.copytree(base / "source", work)
                for change in ["initial", "edit", "delete", "rename"]:
                    if change == "edit":
                        (work / "module1.py").write_text("# edited\n")
                    elif change == "delete":
                        (work / "module2.py").unlink()
                    elif change == "rename":
                        (work / "module3.py").rename(work / "moved.py")
                    start = time.perf_counter()
                    c = cpu()
                    shutil.copytree(work, frozen)
                    freeze = time.perf_counter()-start
                    freeze_cpu = cpu()-c
                    for mode in ["tar", "rsync", "tar-zip"]:
                        folder = f"{dest}/{trial}-{mode}"
                        route = subprocess.check_output(["route","-n","get",ip], text=True)
                        info = subprocess.check_output(ssh + [f'mkdir -p {folder}; printenv SSH_CONNECTION'], text=True).strip()
                        assert info.split()[2] == ip
                        c = cpu()
                        start = time.perf_counter()
                        payload = None
                        if mode == "rsync":
                            command = ["rsync", "-acr", "--delete", "--stats", "-e", shlex.join(shell),
                                       str(frozen)+"/", f"{args.host}:{folder}/"]
                            stats = subprocess.check_output(command, text=True)
                            match = re.search(r"sent\s+([\d,]+) bytes", stats, re.I)
                            if match:
                                payload = int(match[1].replace(",", ""))
                        elif mode == "tar":
                            # Each tar is a full snapshot. Extract into a fresh directory.
                            with subprocess.Popen(["tar","-cf","-","-C",str(frozen),"."], stdout=subprocess.PIPE) as p:
                                subprocess.run(ssh + [f"mkdir {folder}/{change} && tar -xf - -C {folder}/{change}"],
                                               stdin=p.stdout, check=True)
                                p.stdout.close()
                                if p.wait():
                                    raise RuntimeError("tar failed")
                        else:
                            subprocess.run(["tar","-cf",str(base/"input.tar"),"-C",str(frozen),"."], check=True)
                            with zipfile.ZipFile(base/"wrapped.zip","w",zipfile.ZIP_DEFLATED) as z:
                                lib["pack"](z, base, ["input.tar"], "src/")
                            lib["digest"](base/"wrapped.zip")
                            payload = (base/"wrapped.zip").stat().st_size
                            # This comparison measures preparation alone.
                        elapsed = time.perf_counter()-start
                        used_cpu = cpu()-c+freeze_cpu
                        if mode == "tar":
                            # Count the equivalent tar stream outside the timed interval.
                            with tempfile.TemporaryFile() as counter:
                                subprocess.run(["tar","-cf","-","-C",str(frozen),"."], stdout=counter, check=True)
                                payload = counter.tell()
                        print(json.dumps(dict(ip=ip, interface=re.search(r"interface: (\S+)",route)[1],
                                              trial=trial, mode=mode, change=change, freeze=freeze,
                                              elapsed=elapsed, cpu=used_cpu,
                                              bytes=payload)), flush=True)
                    # Verify the delta receiver's contents and removals against the frozen copy.
                    check = subprocess.check_output(["rsync","-rcni","--delete","-e",shlex.join(shell),
                                                     str(frozen)+"/",f"{args.host}:{folder.rsplit('/',1)[0]}/{trial}-rsync/"], text=True)
                    if check.strip():
                        raise ValueError(check)
                    shutil.rmtree(frozen)
                shutil.rmtree(work)
        finally:
            subprocess.run(ssh + [f"rm -rf {dest}"], check=True)
