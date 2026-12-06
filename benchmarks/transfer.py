"""Measure outload's ZIP paths on two Macs. See docs/transfer-benchmark.md."""
import argparse
import json
import os
from pathlib import Path
import random
import resource
import runpy
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

HERE = Path(__file__).resolve()
CLI = HERE.parent / "outload"
lib = runpy.run_path(str(CLI if CLI.exists() else HERE.parents[1] / "outload"))
clock = time.perf_counter


def cpu():
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    return time.process_time() + children.ru_utime + children.ru_stime


def fixtures(root):
    source = root / "source"
    source.mkdir()
    rng = random.Random(4)
    for n in range(1200):
        lines = [f"field_{i} = {rng.randrange(1000000)}\n" for i in range(160)]
        (source / f"module{n}.py").write_text("".join(lines))
    with zipfile.ZipFile(root / "artifact", "w", zipfile.ZIP_DEFLATED) as z:
        with z.open("release.bin", "w") as f:
            for _ in range(100):
                f.write(rng.randbytes(1024 * 1024))


def pack(root, kind, method, direction):
    start = clock()
    with zipfile.ZipFile(root / "wire", "w", getattr(zipfile, "ZIP_" + method)) as z:
        lib["pack"](z, root, [kind], "src/" if direction == "up" else "")
    checksum = lib["digest"](root / "wire") if direction == "up" else None
    return dict(pack=clock()-start, size=(root / "wire").stat().st_size, sha=checksum)


def unpack(root, direction):
    start = clock()
    checksum = lib["digest"](root / "wire") if direction == "up" else None
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        stage = Path(tmp) / "stage"
        stage.mkdir()
        with zipfile.ZipFile(root / "wire") as z:
            lib["unpack"](z, stage, "src/" if direction == "up" else "")
        if direction == "up":
            lib["refresh"](stage, root / "lane")
        else:
            stage.rename(Path(tmp) / "published")
        elapsed = clock()-start
    return dict(unpack=elapsed, sha=checksum)


def worker(root, direction, kind, method):
    if direction == "up":
        with (root / "wire").open("wb") as f:
            shutil.copyfileobj(sys.stdin.buffer, f)
        received = unpack(root, direction)
    else:
        received = pack(root, kind, method, direction)
        with (root / "wire").open("rb") as f:
            shutil.copyfileobj(f, sys.stdout.buffer)
    received["connection"] = os.environ["SSH_CONNECTION"]
    print(json.dumps(received), file=sys.stderr)


def run(args):
    remote = ["ssh", "-4", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
              "-o", "ControlMaster=no", "-o", "ControlPath=none"]
    setup = remote + ["-o", "HostName=" + args.ip[0], args.host]
    path = subprocess.check_output(setup + ["mktemp -d /tmp/outload-bench.XXXXXXXX"], text=True).strip()
    import re
    if not re.fullmatch(r"/tmp/outload-bench\.[A-Za-z0-9]+", path):
        raise ValueError(path)
    helper = shlex.join([args.python, path + "/transfer.py"])
    try:
        for file in [HERE, HERE.parents[1] / "outload"]:
            with file.open("rb") as f:
                subprocess.run(setup + [f"cat > {path}/{file.name}"], stdin=f, check=True)
        subprocess.run(setup + [f"{helper} fixtures {path}"], check=True)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            fixtures(root)
            for trial in range(args.repeats + 1):
                for ip in args.ip[::1 if trial % 2 == 0 else -1]:
                    ssh = remote + ["-o", "HostName=" + ip, args.host]
                    for kind in ["source", "artifact"]:
                        for method in ["DEFLATED", "STORED"][::1 if trial % 2 == 0 else -1]:
                            for direction in ["up", "down"]:
                                route = subprocess.check_output(["route","-n","get",ip], text=True)
                                interface = re.search(r"interface: (\S+)", route)[1]
                                args_remote = [f"{helper} worker {path} {direction} {kind} {method}"]
                                c = cpu()
                                a = pack(root, kind, method, direction) if direction == "up" else {}
                                start = clock()
                                with (root / "wire").open("rb" if direction == "up" else "wb") as f:
                                    key = "stdin" if direction == "up" else "stdout"
                                    p = subprocess.run(ssh + args_remote, **{key:f}, stderr=subprocess.PIPE)
                                rpc = clock()-start
                                if p.returncode:
                                    raise RuntimeError(p.stderr.decode())
                                b = json.loads(p.stderr.splitlines()[-1])
                                connection = b.pop("connection")
                                if connection.split()[2] != ip:
                                    raise ValueError("SSH connected to an unexpected address")
                                if direction == "up":
                                    assert a["sha"] == b["sha"]
                                else:
                                    a = unpack(root, direction)
                                row = dict(trial=trial, interface=interface, kind=kind, method=method,
                                           direction=direction, cpu=cpu()-c, **a)
                                row.update(b)
                                row.pop("sha")
                                row["transfer"] = rpc - b["unpack" if direction == "up" else "pack"]
                                row["total"] = row["pack"] + row["transfer"] + row["unpack"]
                                print(json.dumps(row), flush=True)
    finally:
        subprocess.run(setup + [f"rm -rf {path}"], check=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["worker"]:
        worker(Path(sys.argv[2]).resolve(), *sys.argv[3:])
    elif sys.argv[1:2] == ["fixtures"]:
        fixtures(Path(sys.argv[2]))
    else:
        parser = argparse.ArgumentParser()
        parser.add_argument("host")
        parser.add_argument("ip", nargs="+")
        parser.add_argument("--python", default="python3", help="remote Python 3.11+ executable")
        parser.add_argument("--repeats", type=int, default=3)
        run(parser.parse_args())
