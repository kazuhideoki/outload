"""Deterministic checks for queue upgrades, pressure, launch pacing and slot affinity."""
from contextlib import ExitStack
import fcntl
import json
from pathlib import Path
import runpy
import sqlite3
import tempfile
from unittest.mock import patch

api = runpy.run_path(str(Path(__file__).resolve().parents[1] / "outload"))
worker = api["db"].__globals__


def migration(root):
    # A staged installation must fail before changing a busy worker.
    old = sqlite3.connect(root / "queue.db")
    old.executescript("""
        PRAGMA user_version=4;
        CREATE TABLE jobs(id TEXT PRIMARY KEY, state TEXT, submitted REAL, lane TEXT,
                          cpu INTEGER, started REAL, finished REAL, result_bytes INTEGER);
        CREATE INDEX jobs_lane ON jobs(lane);
        CREATE TABLE measurements(id TEXT PRIMARY KEY, requested INTEGER, cpu_seconds REAL,
                                  command_key TEXT, cpu_source TEXT);
        CREATE INDEX measurements_command ON measurements(command_key);
        CREATE TABLE host_policy(id INTEGER PRIMARY KEY, spec TEXT);
        INSERT INTO host_policy VALUES(1,'{"capacity":600,"path":"p","max_load":0,"min_free_gib":20}');
        INSERT INTO jobs VALUES('j','running',1,'legacy',500,2,NULL,123);
        INSERT INTO measurements VALUES('j',500,1.5,'key','explicit');
    """)
    try:
        api["db"]()
        raise AssertionError("upgraded a busy worker")
    except ValueError as e:
        assert "finish" in str(e)
    assert old.execute("PRAGMA user_version").fetchone()[0] == 4
    old.execute("UPDATE jobs SET state='succeeded', finished=4")
    old.commit()
    old.close()
    con = api["db"]()
    assert con.execute("PRAGMA user_version").fetchone()[0] == 5
    row = api["state"](con, "j")
    assert row["slot"] == "legacy" and row["result_bytes"] == 123 and row["pool"] is None
    assert "cpu" not in row and "lane" not in row
    assert con.execute("SELECT cpu_seconds FROM measurements").fetchone()[0] == 1.5
    assert api["worker_policy"](con) == {"path": "p", "min_free_gib": 20}
    con.close()


def slots(root):
    con = api["db"]()
    choose = api["choose_slot"]
    for n, tree in enumerate(["first", "second"], 1):
        slot = str(n) * 64
        con.execute("""INSERT INTO jobs(id, pool, worktree, slot, started, finished, state)
                    VALUES(?, 'repo', ?, ?, ?, ?, 'succeeded')""", (str(n), tree, slot, n, n+1))
        (root / "workspaces" / slot).mkdir(parents=True)
    first, second = "1" * 64, "2" * 64
    assert choose(con, "repo", "first") == first
    assert choose(con, "repo", "third") == second
    assert choose(con, "different", "first") not in (first, second)
    # A backwards clock must not make the running slot look idle.
    con.execute("""INSERT INTO jobs(id, pool, worktree, slot, started, state)
                VALUES('3', 'repo', 'first', ?, 0, 'running')""", (first,))
    assert choose(con, "repo", "first") == second
    con.execute("UPDATE jobs SET state='running' WHERE id='2'")
    assert choose(con, "repo", "first") not in (first, second)
    con.close()


def admission(root):
    # No jobs may start under pressure, including on a previously idle worker.
    con = api["db"]()
    con.execute("INSERT INTO host_policy VALUES(1, ?)", (json.dumps({"pause_on_memory_pressure": True}),))
    for i in range(6):
        jid = f"{i:032x}"
        (root / "jobs" / jid).mkdir(parents=True)
        con.execute("""INSERT INTO jobs(id, state, submitted, pool, worktree, lock_name)
            VALUES(?, 'queued', ?, 'repo', 'tree', ?)""", (jid, i, "port" if i < 2 else None))
    con.commit()
    def states():
        return [(j[0], j[1]) for j in con.execute("SELECT state,last_wait_reason FROM jobs ORDER BY submitted")]
    with patch.dict(worker, memory_pressure=lambda: "warning"):
        assert api["dispatch"](con, None)
        assert states() == [("queued", "memory")] * 6
    # Simulate an initial burst. The runner leases are held between scheduler ticks.
    with ExitStack() as stack, patch.dict(worker, memory_pressure=lambda: "normal"), \
            patch("subprocess.Popen") as launch, patch("time.time") as now:
        now.return_value = 10
        api["dispatch"](con, None)
        assert launch.call_count == 3
        assert states()[1] == ("queued", "lock")
        assert states()[-2:] == [("queued", "pacing")] * 2
        for i in (0, 2, 3):
            lease = stack.enter_context((root / "jobs" / f"{i:032x}" / "runner.lock").open("a"))
            fcntl.flock(lease, fcntl.LOCK_SH)
        now.return_value += api["START_INTERVAL"] - 0.1
        api["dispatch"](con, None)
        assert launch.call_count == 3
        now.return_value += 0.2
        api["dispatch"](con, None)
        assert launch.call_count == 4 and states()[-1] == ("queued", "pacing")
    # Simulate a supervisor crash: the lost lease releases the named resource.
    with patch.dict(worker, memory_pressure=lambda: "normal"), patch("subprocess.Popen"):
        api["dispatch"](con, None)
        assert states()[0][0] == "interrupted" and states()[1][0] == "running"
    con.close()


for check in migration, slots, admission:
    with tempfile.TemporaryDirectory() as tmp, patch.dict(worker, ROOT=Path(tmp)):
        check(Path(tmp))

with patch.dict(worker, cpu_ticks=lambda: next(ticks)), patch("time.sleep"):
    ticks = iter([(2**32-1, 0, 0, 0), (1, 1, 1, 0)])
    assert api["cpu_busy_percent"]() == 75
    ticks = iter([None])
    assert api["cpu_busy_percent"]() is None

print("PASS: queue migration, worktree affinity, pressure, pacing, crash recovery and CPU samples")
