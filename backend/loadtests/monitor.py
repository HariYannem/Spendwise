"""Sample CPU and database connections while a stress test runs, to find the bottleneck.

Every --interval seconds it records, to a CSV:
  - total machine CPU %,
  - CPU % used by the API (uvicorn processes), PostgreSQL, and the load generator (stress.py),
  - connections to the stress database by state, and how many are waiting on a lock.

Run from backend/ in a second terminal while stress.py runs; stop with Ctrl+C or --seconds.
  python loadtests/monitor.py --database-url postgresql://...spendwise_stress --out monitor.csv
  python loadtests/monitor.py --summary monitor.csv      (peaks and averages of a finished CSV)
"""

from __future__ import annotations

import argparse
import csv
import sys
import time
from datetime import datetime
from urllib.parse import urlparse

import psutil

GROUPS = ("api", "postgres", "loadgen")
FIELDS = ["time", "cpu_total", "cpu_api", "cpu_postgres", "cpu_loadgen", "api_rss_mb",
          "db_total", "db_active", "db_idle", "db_idle_in_tx", "db_waiting_lock"]


def classify(p: psutil.Process) -> str | None:
    try:
        name = (p.name() or "").lower()
        if name.startswith("postgres"):
            return "postgres"
        if "python" in name:
            cmd = " ".join(p.cmdline()).lower()
            if "uvicorn" in cmd or "multiprocessing" in cmd:
                return "api"
            if "stress.py" in cmd:
                return "loadgen"
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        pass
    return None


def run(args: argparse.Namespace) -> int:
    import psycopg

    url = args.database_url.replace("postgresql+psycopg://", "postgresql://")
    dbname = urlparse(url).path.lstrip("/")
    conn = psycopg.connect(url, autocommit=True)
    procs: dict[int, psutil.Process] = {}
    psutil.cpu_percent(None)
    end = time.time() + args.seconds if args.seconds else None
    with open(args.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        try:
            while end is None or time.time() < end:
                for p in psutil.process_iter():
                    if p.pid not in procs and classify(p):
                        procs[p.pid] = p
                        p.cpu_percent(None)  # prime the counter
                time.sleep(args.interval)
                cpu = dict.fromkeys(GROUPS, 0.0)
                rss = 0.0
                for pid, p in list(procs.items()):
                    try:
                        g = classify(p)
                        if g:
                            cpu[g] += p.cpu_percent(None) / psutil.cpu_count()  # share of the whole machine
                            if g == "api":
                                rss += p.memory_info().rss / 1e6
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        procs.pop(pid, None)
                states = dict(conn.execute(
                    "SELECT coalesce(state, 'other'), count(*) FROM pg_stat_activity "
                    "WHERE datname = %s AND pid <> pg_backend_pid() GROUP BY 1", (dbname,)).fetchall())
                waiting = conn.execute(
                    "SELECT count(*) FROM pg_stat_activity WHERE datname = %s AND wait_event_type = 'Lock'",
                    (dbname,)).fetchone()[0]
                w.writerow({
                    "time": datetime.now().strftime("%H:%M:%S"), "cpu_total": psutil.cpu_percent(None),
                    "cpu_api": round(cpu["api"], 1), "cpu_postgres": round(cpu["postgres"], 1),
                    "cpu_loadgen": round(cpu["loadgen"], 1), "api_rss_mb": round(rss),
                    "db_total": sum(states.values()), "db_active": states.get("active", 0),
                    "db_idle": states.get("idle", 0), "db_idle_in_tx": states.get("idle in transaction", 0),
                    "db_waiting_lock": waiting,
                })
                f.flush()
        except KeyboardInterrupt:
            pass
    return 0


def summary(path: str) -> int:
    with open(path, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        print("empty")
        return 1
    print(f"{len(rows)} samples, {rows[0]['time']} to {rows[-1]['time']}")
    for k in FIELDS[1:]:
        vals = [float(r[k]) for r in rows]
        print(f"  {k:<16} avg {sum(vals) / len(vals):7.1f}   peak {max(vals):7.1f}")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--database-url")
    ap.add_argument("--out", default="monitor.csv")
    ap.add_argument("--interval", type=float, default=2.0)
    ap.add_argument("--seconds", type=float, default=0)
    ap.add_argument("--summary")
    a = ap.parse_args()
    if a.summary:
        sys.exit(summary(a.summary))
    if not a.database_url:
        ap.error("--database-url is required")
    sys.exit(run(a))
