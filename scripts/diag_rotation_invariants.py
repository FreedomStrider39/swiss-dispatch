"""Read-only invariant diagnostics for the live-flight / rotation rules, My flight and Discord presence.

Usage: python scripts/diag_rotation_invariants.py <path-to-db>

Checks, against the same helpers the app uses:
  * one aircraft = one live leg: at most one LIVE flight per aircraft, and it is the aircraft's
    earliest open (live / upcoming) flight in chain order;
  * no blocked later rotation is ever reported LIVE;
  * the My flight pick (earliest open own flight by ETD) is the live own flight when one exists;
  * chain order (filed ETD) and ETD order agree for open flights (blocked set vs My flight pick);
  * Discord presence only uses the airborne lines when the chosen flight is actually airborne.
"""
from __future__ import annotations

import os
import sqlite3
import sys
from datetime import datetime, timezone

DB = sys.argv[1]
os.environ["DISPATCH_DB"] = DB
os.environ.setdefault("DISPATCH_UPDATE_FEED", "off")
os.environ.setdefault("DISPATCH_VOLANTA_PUBLIC", "0")
os.environ.setdefault("DISPATCH_AIRFRAMES_BACKGROUND", "0")
os.environ.setdefault("DISPATCH_CLOUD_SYNC", "off")
os.environ.setdefault("DISPATCH_MOBILE_RELAY", "off")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import chain, discord_rpc  # noqa: E402
from app.services import flights as flights_service  # noqa: E402
from app.services import opsmeta  # noqa: E402
from app.services.times import now_utc  # noqa: E402


def _open(conn: sqlite3.Connection, f: dict, now: datetime) -> bool:
    if opsmeta.is_cancelled(f.get("simbrief_params_json")):
        return False
    return flights_service._flight_status(now, f) in ("live", "upcoming")


def run() -> list[str]:
    problems: list[str] = []
    now = now_utc()
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        payloads = flights_service.list_flights(conn, now)
        by_id = {f["id"]: f for f in payloads}
        live = [f for f in payloads if f.get("status") == "live"]
        print(f"now={now.strftime('%Y-%m-%dT%H:%M:%SZ')} flights={len(payloads)} live={len(live)}")
        for f in live:
            print(f"  LIVE {f['flight_number']} {f['origin']['iata']}->{f['dest']['iata']} "
                  f"({f['aircraft']['reg']}) track={(f.get('track') or {}).get('status')}")

        # 1) one live leg per aircraft
        live_per_ac: dict[int, list[dict]] = {}
        for f in live:
            ac_id = f.get("aircraft", {}).get("id")
            live_per_ac.setdefault(ac_id, []).append(f)
        for ac_id, items in live_per_ac.items():
            if len(items) > 1:
                problems.append(f"aircraft {ac_id}: {len(items)} LIVE flights at once "
                                f"({', '.join(i['flight_number'] for i in items)})")

        # 2) per-aircraft chain rules
        aircraft = conn.execute("SELECT id, reg FROM aircraft").fetchall()
        uid = ""
        try:
            r = conn.execute("SELECT value FROM settings WHERE key = 'cloud_user_id'").fetchone()
            uid = str(r["value"] or "") if r else ""
        except Exception:  # noqa: BLE001
            uid = ""
        for ac in aircraft:
            legs = chain.chain_flights(conn, ac["id"])
            if not legs:
                continue
            blocked = flights_service.blocked_rotation_ids(conn, ac["id"], now)
            first_open = next((l for l in legs if _open(conn, l, now)), None)
            live_legs = [l for l in legs if by_id.get(l["id"], {}).get("status") == "live"]
            for leg in live_legs:
                if leg["id"] in blocked:
                    problems.append(f"{ac['reg']}: blocked later rotation {leg['flight_number']} reported LIVE")
                if first_open is not None and leg["id"] != first_open["id"]:
                    problems.append(
                        f"{ac['reg']}: LIVE flight {leg['flight_number']} is not the earliest open leg "
                        f"({first_open['flight_number']})"
                    )
            for leg in legs:
                if leg["id"] in blocked and by_id.get(leg["id"], {}).get("status") == "live":
                    problems.append(f"{ac['reg']}: blocked rotation {leg['flight_number']} LIVE (payload)")
                # stored raw tracker state on a blocked later rotation is stale
                if leg["id"] in blocked and str(leg.get("track_status") or "").lower() in ("scheduled", "boarding"):
                    if not leg.get("actual_out_utc") and not leg.get("actual_off_utc"):
                        problems.append(
                            f"{ac['reg']}: blocked rotation {leg['flight_number']} carries stale "
                            f"track_status={leg.get('track_status')}"
                        )
            # chain order (filed ETD) must agree with ETD order for the open legs (blocked set vs My flight pick)
            open_legs = [l for l in legs if _open(conn, l, now)]
            if len(open_legs) > 1:
                by_etd = sorted(open_legs, key=lambda l: (l.get("etd_utc") or l.get("filed_etd_utc") or "", l["id"]))
                if [l["id"] for l in by_etd] != [l["id"] for l in open_legs]:
                    problems.append(
                        f"{ac['reg']}: open legs ETD order {[l['flight_number'] for l in by_etd]} != "
                        f"filed order {[l['flight_number'] for l in open_legs]}"
                    )

        # 3) My flight pick (same rule as pickMyFlight in the desktop + phone clients)
        def my_pick(fs: list[dict]) -> dict | None:
            own = [f for f in fs if not uid or not (f.get("pilot") or {}).get("id") or (f.get("pilot") or {}).get("id") == uid]
            op = [f for f in own if f.get("status") in ("live", "upcoming")]
            op.sort(key=lambda f: (f.get("etd_utc") or f.get("filed_etd_utc") or "", f["id"]))
            return op[0] if op else None

        pick = my_pick(payloads)
        own_live = [f for f in live if not uid or not (f.get("pilot") or {}).get("id") or (f.get("pilot") or {}).get("id") == uid]
        if own_live and pick is not None and pick["id"] != own_live[0]["id"]:
            problems.append(
                f"My flight would pick {pick['flight_number']} but {own_live[0]['flight_number']} is LIVE"
            )
        if pick is not None:
            print(f"  My flight pick: {pick['flight_number']} ({pick['status']})")
        for f in payloads:
            if f.get("status") == "live" and f.get("flight_number") == (pick or {}).get("flight_number"):
                pass

        # 4) Discord presence sanity: the live/ground branch must match the chosen flight's reality
        own_for_presence = discord_rpc._own_flights_for_presence(payloads, uid)
        act = discord_rpc.build_activity(own_for_presence, now.timestamp() * 1000.0)
        print(f"  Discord presence: {act['details']} | {act['state']}")
        active = [f for f in own_for_presence if discord_rpc._is_live(f)]
        airborne_exists = False
        for f in active:
            try:
                from app.services.mobile import flight_forecast

                fc = flight_forecast(f, now.timestamp() * 1000.0) or {}
            except Exception:  # noqa: BLE001
                fc = {}
            if discord_rpc._flying(f, fc):
                airborne_exists = True
        if (not airborne_exists) and ("Overhead " in act["state"] or "NM remaining" in act["state"]):
            problems.append(f"Discord shows in-flight state without an airborne flight: {act['state']}")
    finally:
        conn.close()
    return problems


if __name__ == "__main__":
    issues = run()
    if issues:
        print(f"\nINVARIANT PROBLEMS ({len(issues)}):")
        for line in issues:
            print(" -", line)
        sys.exit(1)
    print("\nrotation / live / My flight / Discord invariants OK")
