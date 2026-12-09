"""Verify the worker's CPU estimator against deterministic measurement history."""
from pathlib import Path
import runpy
import sqlite3

cpu_request = runpy.run_path(str(Path(__file__).resolve().parents[1] / "outload"))["cpu_request"]
con = sqlite3.connect(":memory:")
con.execute("CREATE TABLE jobs(id INTEGER PRIMARY KEY, submitted REAL, state TEXT)")
con.execute("CREATE TABLE measurements(id INTEGER PRIMARY KEY, command_key TEXT, cpu_seconds REAL, elapsed REAL)")
spec = {"cpu": 100, "cpu_explicit": False, "command_key": "same-command"}


def sample(jid, seconds, elapsed=100, state="succeeded", key="same-command", submitted=1):
    con.execute("INSERT INTO jobs VALUES(?,?,?)", (jid, submitted, state))
    con.execute("INSERT INTO measurements VALUES(?,?,?,?)", (jid, key, seconds, elapsed))


sample(10, 200, key="another-command")
sample(11, 200, state="failed")
sample(12, 200, elapsed=0)
sample(13, None)
assert cpu_request(con, spec) == (100, "default")
sample(1, 0)
assert cpu_request(con, spec) == (1, "auto")
sample(2, 3)
assert cpu_request(con, spec) == (2, "auto")
for jid in (3, 4, 5, 6):
    sample(jid, jid)
assert cpu_request(con, spec) == (3, "auto")  # Equal timestamps favor lower IDs.
for jid in range(20, 25):
    sample(jid, 304.5, submitted=2)
assert cpu_request(con, spec) == (305, "auto")
assert cpu_request(con, spec | {"cpu": 20, "cpu_explicit": True}) == (20, "explicit")
assert cpu_request(con, {"slots": 2, "cpu_explicit": True}) == (200, "explicit")
assert cpu_request(con, {"slots": 2}) == (200, None)
assert cpu_request(con, {"cpu": 100, "cpu_explicit": False}) == (100, "default")
print("PASS: CPU request defaults, sample eligibility, latest five, median and explicit overrides")
