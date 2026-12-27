"""Diagnostic: run the maintenance migration + backfill on a DB file and report.

Usage: python scripts/diag_maintenance_migrate.py <path-to-db>
"""
from __future__ import annotations

import os
import sqlite3
import sys

DB = sys.argv[1]
os.environ["DISPATCH_DB"] = DB
os.environ.setdefault("DISPATCH_UPDATE_FEED", "off")
os.environ.setdefault("DISPATCH_VOLANTA_PUBLIC", "0")
os.environ.setdefault("DISPATCH_AIRFRAMES_BACKGROUND", "0")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.db import init_db, row, rows, session  # noqa: E402
from app.services import maintenance  # noqa: E402
from app.services.times import now_utc  # noqa: E402


def main() -> None:
    print("DB:", DB)
    init_db()
    with session() as conn:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(aircraft)")]
        fcols = [r[1] for r in conn.execute("PRAGMA table_info(flight)")]
        print("aircraft maint cols:",
              [c for c in ("flight_hours", "landings", "maint_location") if c in cols])
        print("flight maintenance_accrued:", "maintenance_accrued" in fcols)
        print("aircraft_check table:",
              bool(row(conn, "SELECT name FROM sqlite_master WHERE type='table' AND name='aircraft_check'")))

        before_fh = row(conn, "SELECT ROUND(SUM(flight_hours),1) AS fh, SUM(landings) AS l FROM aircraft")
        credited = maintenance.sync_completed_flight_accruals(conn)
        after = row(conn, "SELECT ROUND(SUM(flight_hours),1) AS fh, SUM(landings) AS l FROM aircraft")
        print(f"synced completed flights: {credited} | total FH {before_fh['fh']} -> {after['fh']} | landings {before_fh['l']} -> {after['l']}")

        aircraft = rows(conn, "SELECT id, reg, type_icao FROM aircraft WHERE active = 1")
        for ac in aircraft:
            maintenance.ensure_checks(conn, ac["id"], ac["type_icao"])
        conn.commit()

        n_checks = conn.execute("SELECT COUNT(*) FROM aircraft_check").fetchone()[0]
        print("active aircraft:", len(aircraft), "| aircraft_check rows:", n_checks)
        missing = rows(conn, """SELECT ac.reg FROM aircraft ac
            WHERE ac.active = 1 AND (SELECT COUNT(*) FROM aircraft_check c WHERE c.aircraft_id = ac.id) <> 4""")
        print("aircraft without exactly 4 checks:", len(missing))

        # Status distribution
        dist: dict[str, int] = {}
        no_due = []
        for ac in aircraft:
            for c in maintenance.all_checks(conn, ac["id"]):
                dist[c["status"]] = dist.get(c["status"], 0) + 1
                if c["due_utc"] is None and c["remaining_fh"] is None:
                    no_due.append((ac["reg"], c["check_type"]))
        print("check status distribution:", dict(sorted(dist.items())))
        print("checks with no due anchor:", len(no_due), no_due[:5])

        # Which aircraft show up as due-soon (maintenance tab)
        by_reg = {}
        interesting = []
        for ac in aircraft:
            checks = maintenance.all_checks(conn, ac["id"])
            worst = "ok"
            order = {"ok": 1, "warning": 2, "critical": 3, "expired": 4}
            for c in checks:
                if order[c["status"]] > order[worst]:
                    worst = c["status"]
            if worst != "ok":
                due = [f"{c['check_type']}:{c['status']}" for c in checks if c["status"] != "ok"]
                interesting.append((ac["reg"], worst, due))
        print("aircraft with a check due/warning/expired:", len(interesting))
        for item in interesting[:20]:
            print("  ", item)

        plan = maintenance.plan_swaps(conn)
        print("swap plan groups:", [(g["base"], g["aircraft_count"], len(g["chains"])) for g in plan["groups"]],
              "| skipped:", len(plan["skipped"]))
        integ = conn.execute("PRAGMA integrity_check").fetchone()[0]
        print("integrity_check:", integ)


if __name__ == "__main__":
    main()
