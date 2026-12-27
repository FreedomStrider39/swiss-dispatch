"""Read-only invariant diagnostics for maintenance checks and the swap planner.

Usage: python scripts/diag_maintenance_invariants.py <path-to-db>
"""
from __future__ import annotations

import os
import sys
from datetime import date

DB = sys.argv[1]
os.environ["DISPATCH_DB"] = DB
os.environ.setdefault("DISPATCH_UPDATE_FEED", "off")
os.environ.setdefault("DISPATCH_VOLANTA_PUBLIC", "0")
os.environ.setdefault("DISPATCH_AIRFRAMES_BACKGROUND", "0")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.db import rows, session  # noqa: E402
from app.services import maintenance  # noqa: E402


def run() -> list[str]:
    problems: list[str] = []
    with session() as conn:
        aircraft = rows(conn, "SELECT * FROM aircraft WHERE active = 1")
        for a in aircraft:
            checks = maintenance.all_checks(conn, a["id"])
            types = sorted(c["check_type"] for c in checks)
            if types != ["a", "c", "d", "weekly"]:
                problems.append(f"{a['reg']}: check rows {types}")
            for c in checks:
                tag = f"{a['reg']}/{c['check_type']}"
                if c["remaining_fh"] is None and c["remaining_seconds"] is None:
                    problems.append(f"{tag}: no due anchor")
                if c["fh_since"] < 0:
                    problems.append(f"{tag}: negative fh_since {c['fh_since']}")
                if c["landings_since"] < 0:
                    problems.append(f"{tag}: negative landings_since {c['landings_since']}")
                if c["status"] not in ("ok", "warning", "critical", "expired"):
                    problems.append(f"{tag}: bad status {c['status']}")

        plan = maintenance.plan_swaps(conn)
        seen: dict[str, str] = {}
        for g in plan["groups"]:
            if not g["chains"]:
                problems.append(f"{g['base']}: group with no periods")
            for ch in g["chains"]:
                for i, row_ in enumerate(ch):
                    reg = row_["reg"]
                    if reg in seen:
                        problems.append(f"{reg}: appears in two maintenance periods")
                    seen[reg] = g["base"]
                    try:
                        due = date.fromisoformat(row_["due_date"])
                        gin = date.fromisoformat(row_["go_in_date"])
                        out = date.fromisoformat(row_["out_date"])
                    except ValueError as exc:
                        problems.append(f"{reg}: bad date ({exc})")
                        continue
                    if row_["duration_days"] <= 0:
                        problems.append(f"{reg}: duration {row_['duration_days']}")
                    if (out - gin).days != row_["duration_days"]:
                        problems.append(f"{reg}: out != go_in + duration")
                    if gin > due:
                        problems.append(f"{reg}: goes in after due")
                    early = (due - gin).days
                    if early != row_["early_days"]:
                        problems.append(f"{reg}: early_days {row_['early_days']} != {early}")
                    if early > plan["early_limit_days"]:
                        problems.append(f"{reg}: early {early} > limit")
                    if i > 0:
                        prev = ch[i - 1]
                        if prev["out_date"] != row_["go_in_date"]:
                            problems.append(f"{reg}: not on prev out day")
                        if row_["brings_home"] != prev["reg"]:
                            problems.append(f"{reg}: brings_home mismatch")
                        if prev["flies_home_with"] != reg:
                            problems.append(f"{prev['reg']}: flies_home_with mismatch")
                    elif row_["brings_home"] is not None:
                        problems.append(f"{reg}: first in period has brings_home")
                    if i == len(ch) - 1 and row_["flies_home_with"] is not None:
                        problems.append(f"{reg}: last in period has flies_home_with")

        # Every planned aircraft must be non-idle (has at least one flight on file).
        with_flights = {r["aircraft_id"] for r in rows(conn, "SELECT DISTINCT aircraft_id FROM flight")}
        by_reg = {r["reg"]: r["id"] for r in rows(conn, "SELECT id, reg FROM aircraft")}
        for reg in seen:
            if by_reg.get(reg) not in with_flights:
                problems.append(f"{reg}: idle aircraft in swap plan")

    return problems


if __name__ == "__main__":
    found = run()
    print(f"DB: {DB}")
    if found:
        print(f"FAIL - {len(found)} problem(s):")
        for p in found[:40]:
            print("  -", p)
        raise SystemExit(1)
    print("PASS - maintenance checks and swap plan invariants hold.")
