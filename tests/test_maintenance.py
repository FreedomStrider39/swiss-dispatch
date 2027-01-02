"""Tests for periodic aircraft maintenance tracking and the What's New popup."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app import whats_new
from app.db import row, session
from app.main import app
from app.services import maintenance


def _add_aircraft(conn, reg="HB-TST", type_icao="A320", fh=0.0, landings=0):
    airline = conn.execute("SELECT id FROM airline WHERE icao = 'SWR'").fetchone()
    conn.execute(
        "INSERT INTO aircraft (airline_id, reg, type_icao, type_name, min_turn, category, active, "
        "flight_hours, landings) VALUES (?, ?, ?, ?, 45, 'medium', 1, ?, ?)",
        (airline["id"], reg, type_icao, type_icao, fh, landings),
    )
    conn.commit()
    return conn.execute("SELECT id FROM aircraft WHERE reg = ?", (reg,)).fetchone()["id"]


def test_intervals_by_type():
    assert maintenance.check_interval("weekly", "A320")["days"] == 8
    assert maintenance.check_interval("a", "A320")["hours"] == 750
    assert maintenance.check_interval("a", "A359")["hours"] == 1200
    assert maintenance.check_interval("a", "B77W")["hours"] == 1000
    assert maintenance.check_interval("a", "BCS3")["hours"] == 850
    assert maintenance.check_interval("a", "DH8D")["hours"] == 600
    assert maintenance.check_interval("a", "E195")["hours"] == 500
    assert maintenance.check_interval("a", "A333")["hours"] == 800
    assert maintenance.check_interval("c", "BCS3")["hours"] == 8500
    assert maintenance.check_interval("c", "DH8D")["hours"] == 6000
    assert maintenance.check_interval("c", "A320")["months"] == 36
    assert maintenance.check_interval("c", "A343")["months"] == 24
    assert maintenance.check_interval("d", "A320")["days"] == 8 * 365


def test_maintenance_bases():
    assert maintenance.maintenance_base_icao("BCS3") == "EHBK"     # Maastricht
    assert maintenance.maintenance_base_icao("A320") == "LMML"     # Malta
    assert maintenance.maintenance_base_icao("A359") == "VHHH"     # Hong Kong
    assert maintenance.maintenance_base_icao("DH8D") == "LZIB"     # Bratislava
    assert maintenance.maintenance_base_icao("E195") == "EGSH"     # Norwich
    assert maintenance.maintenance_base_icao("E195", "OAW") == "LSZH"  # Helvetic → Zurich


def test_check_locations():
    # Weekly and A: Zurich always; Geneva only for A320-family / A220 short-haul.
    assert maintenance.check_locations("weekly", "A320") == ["LSZH", "LSGG"]
    assert maintenance.check_locations("weekly", "BCS3") == ["LSZH", "LSGG"]
    assert maintenance.check_locations("a", "A20N") == ["LSZH", "LSGG"]
    assert maintenance.check_locations("weekly", "A359") == ["LSZH"]
    assert maintenance.check_locations("a", "B77W") == ["LSZH"]
    assert maintenance.check_locations("a", "E195", "OAW") == ["LSZH"]
    # C/D: the type's base (Helvetic → Zurich).
    assert maintenance.check_locations("c", "A320") == ["LMML"]
    assert maintenance.check_locations("d", "BCS3") == ["EHBK"]
    assert maintenance.check_locations("c", "E195", "OAW") == ["LSZH"]


def test_init_checks_and_status_ok():
    with TestClient(app):
        with session() as conn:
            ac_id = _add_aircraft(conn, "HB-MNT", "A320")
            maintenance.init_checks_for_aircraft(conn, ac_id, "A320")
            conn.commit()
            checks = {c["check_type"]: c for c in maintenance.all_checks(conn, ac_id)}
            assert set(checks) == {"weekly", "a", "c", "d"}
            assert all(c["status"] == "ok" for c in checks.values())
            assert checks["weekly"]["interval_days"] == 8
            assert checks["a"]["interval_hours"] == 750
            assert checks["c"]["interval_months"] == 36
            assert "est_due_utc" in checks["a"]


def test_flight_blocked_when_check_expires_before_landing():
    with TestClient(app):
        with session() as conn:
            ac_id = _add_aircraft(conn, "HB-BLK", "A320")
            maintenance.init_checks_for_aircraft(conn, ac_id, "A320")
            conn.commit()
            res = maintenance.flight_would_expire_check(conn, ac_id, 1200)
            assert res["blocked"] is False
            conn.execute("UPDATE aircraft SET flight_hours = 749 WHERE id = ?", (ac_id,))
            conn.commit()
            res = maintenance.flight_would_expire_check(conn, ac_id, 120)  # 2h > 1h left
            assert res["blocked"] is True


def test_completing_check_resets_smaller_checks():
    with TestClient(app):
        with session() as conn:
            ac_id = _add_aircraft(conn, "HB-RST", "A320", fh=700)
            maintenance.init_checks_for_aircraft(conn, ac_id, "A320")
            conn.execute(
                "UPDATE aircraft_check SET due_utc = '2000-01-01T00:00:00Z', due_fh = 0 "
                "WHERE aircraft_id = ?", (ac_id,))
            conn.commit()
            res = maintenance.complete_check(conn, ac_id, "c")
            assert res["ok"] is True
            after = {c["check_type"]: c for c in maintenance.all_checks(conn, ac_id)}
            assert after["c"]["status"] == "ok"       # C reset
            assert after["a"]["status"] == "ok"       # A reset (smaller)
            assert after["weekly"]["status"] == "ok"  # weekly reset (smaller)
            assert after["a"]["remaining_fh"] == 750.0  # full A interval from current FH
            # Reset smaller checks start counting from zero again (baseline = today's totals).
            assert after["a"]["fh_since"] == 0.0
            assert after["a"]["last_done_utc"] is not None
            # D is larger than C and must NOT be reset by a C check.
            assert after["d"]["status"] == "expired"


def test_completing_d_resets_everything():
    with TestClient(app):
        with session() as conn:
            ac_id = _add_aircraft(conn, "HB-DDD", "A320")
            maintenance.init_checks_for_aircraft(conn, ac_id, "A320")
            conn.execute(
                "UPDATE aircraft_check SET due_utc = '2000-01-01T00:00:00Z', due_fh = 0 "
                "WHERE aircraft_id = ?", (ac_id,))
            conn.commit()
            maintenance.complete_check(conn, ac_id, "d")
            after = {c["check_type"]: c for c in maintenance.all_checks(conn, ac_id)}
            assert all(c["status"] == "ok" for c in after.values())


def test_warning_at_ten_percent_remaining():
    with TestClient(app):
        with session() as conn:
            ac_id = _add_aircraft(conn, "HB-WRN", "A320", fh=690)
            maintenance.init_checks_for_aircraft(conn, ac_id, "A320")
            conn.commit()
            checks = {c["check_type"]: c for c in maintenance.all_checks(conn, ac_id)}
            a = checks["a"]
            assert a["remaining_fh"] == 60.0  # 8% remaining
            assert a["status"] == "warning"


def test_accrue_flight_adds_hours_and_landings():
    with TestClient(app):
        with session() as conn:
            ac_id = _add_aircraft(conn, "HB-ACC", "A320")
            maintenance.accrue_flight(conn, ac_id, 120, landings=1)
            rec = row(conn, "SELECT flight_hours, landings FROM aircraft WHERE id = ?", (ac_id,))
            assert rec["flight_hours"] == 2.0
            assert rec["landings"] == 1


def test_whats_new_notes_for_current_and_since():
    payload = whats_new.notes_for("0.18.12", None)
    assert payload["version"] == "0.18.12"
    versions = [e["version"] for e in payload["entries"]]
    assert "0.18.12" in versions
    newer = whats_new.notes_for("0.18.12", "0.18.11")
    assert [e["version"] for e in newer["entries"]] == ["0.18.12"]
    assert whats_new.notes_for("0.18.12", "0.18.12")["entries"] == []
    generic = whats_new.notes_for("0.19.0", "0.18.12")
    assert generic["entries"] and generic["entries"][0]["title"].startswith("Thanks for updating")


def test_whats_new_api():
    with TestClient(app) as client:
        res = client.get("/api/whats-new")
        assert res.status_code == 200
        body = res.json()
        assert body["version"]
        assert isinstance(body["entries"], list)


def test_maintenance_api_endpoints():
    with TestClient(app) as client:
        with session() as conn:
            _add_aircraft(conn, "HB-API", "A320")
        res = client.get("/api/maintenance")
        assert res.status_code == 200
        data = res.json()
        assert data["count"] >= 1
        reg = next(a for a in data["aircraft"] if a["reg"] == "HB-API")
        assert {c["check_type"] for c in reg["checks"]} == {"weekly", "a", "c", "d"}
        assert reg["maintenance_base"] == "LMML"
        weekly = next(c for c in reg["checks"] if c["check_type"] == "weekly")
        assert weekly["locations"] == ["LSZH", "LSGG"]  # A320: Zurich + Geneva
        ccheck = next(c for c in reg["checks"] if c["check_type"] == "c")
        assert ccheck["locations"] == ["LMML"]

        one = client.get("/api/maintenance/HB-API")
        assert one.status_code == 200
        assert one.json()["reg"] == "HB-API"

        done = client.post("/api/maintenance/HB-API/check/weekly")
        assert done.status_code == 200
        assert done.json()["ok"] is True

        chk = client.post("/api/maintenance/HB-API/check/bogus")
        assert chk.status_code == 400


# ---------------------------------------------------------------------------
# Served network / ferry logic / swap planner
# ---------------------------------------------------------------------------

def _add_aircraft_with_c_due(conn, reg, type_icao, due_iso, category="heavy"):
    airline = conn.execute("SELECT id FROM airline WHERE icao = 'SWR'").fetchone()
    conn.execute(
        "INSERT INTO aircraft (airline_id, reg, type_icao, type_name, min_turn, category, active, "
        "flight_hours, landings) VALUES (?, ?, ?, ?, 75, ?, 1, 0, 0)",
        (airline["id"], reg, type_icao, type_icao, category),
    )
    conn.commit()
    ac_id = conn.execute("SELECT id FROM aircraft WHERE reg = ?", (reg,)).fetchone()["id"]
    maintenance.init_checks_for_aircraft(conn, ac_id, type_icao)
    conn.execute(
        "UPDATE aircraft_check SET due_utc = ? WHERE aircraft_id = ? AND check_type = 'c'",
        (f"{due_iso}T00:00:00Z", ac_id),
    )
    # A flight on file so the aircraft is not idle (idle aircraft are excluded from maintenance).
    ap = conn.execute("SELECT id FROM airport WHERE icao = 'LSZH'").fetchone()["id"]
    conn.execute(
        "INSERT INTO flight (aircraft_id, flight_number, origin_id, dest_id, block_min, "
        "filed_etd_utc, etd_utc, eta_utc, actual_in_utc, created_at, updated_at) "
        "VALUES (?, 'LX900', ?, ?, 120, '2027-01-02T10:00:00Z', '2027-01-02T10:00:00Z', "
        "'2027-01-02T12:00:00Z', '2027-01-02T12:00:00Z', '2027-01-02T10:00:00Z', '2027-01-02T12:00:00Z')",
        (ac_id, ap, ap),
    )
    conn.commit()
    return ac_id


def test_network_served_airports():
    from app.services import network
    assert network.is_served("LSZH") and network.is_served("LSGG")
    assert network.is_served("VHHH") and network.is_served("LMML")
    assert not network.is_served("EHBK") and not network.is_served("LZIB") and not network.is_served("EGSH")
    assert network.flight_mode("VHHH") == "normal"
    assert network.flight_mode("EHBK") == "ferry"


def test_location_modes_ferry_vs_normal():
    # A350 C/D at Hong Kong (served) -> normal flight, stop for maintenance on arrival.
    modes = {m["icao"]: m["mode"] for m in maintenance.check_location_modes("c", "A359")}
    assert modes == {"VHHH": "normal"}
    # A220 C check at Maastricht (not served) -> ferry (empty positioning flight).
    modes = {m["icao"]: m["mode"] for m in maintenance.check_location_modes("c", "BCS3")}
    assert modes == {"EHBK": "ferry"}
    # A320 weekly line checks: ZRH and GVA both served -> normal.
    modes = {m["icao"]: m["mode"] for m in maintenance.check_location_modes("weekly", "A320")}
    assert modes == {"LSZH": "normal", "LSGG": "normal"}
    # Halifax-style unserved station for a small check would be a ferry too.
    assert maintenance.check_duration_days("c", "heavy") == 21
    assert maintenance.check_duration_days("c", "medium") == 10
    assert maintenance.check_duration_days("d", "heavy") == 42
    assert maintenance.check_duration_days("d", "medium") == 28


def test_flight_payload_marks_ferry_to_unserved_destination():
    with TestClient(app) as client:
        payload = {
            "aircraft": "HB-IJL", "flight_number": "LX1022", "origin": "LSZH", "dest": "EDDB",
            "date": "2027-06-15", "etd_local": "06:30", "block_min": 70,
        }
        r = client.post("/api/flights?at=2027-06-15T03:00:00Z", json=payload)
        assert r.status_code == 200, r.text
        assert r.json()["flight"]["ferry"] is False
        payload["dest"] = "EHBK"
        payload["origin"] = "EDDB"   # continue from where the aircraft landed
        payload["flight_number"] = "LX1023"
        payload["etd_local"] = "09:00"
        r2 = client.post("/api/flights?at=2027-06-15T06:00:00Z", json=payload)
        assert r2.status_code == 200, r2.text
        assert r2.json()["flight"]["ferry"] is True


def test_plan_swaps_backward_from_due_dates():
    from app.services.times import parse_iso
    with TestClient(app):
        with session() as conn:
            # Example: A due 1 Mar, B due 10 Apr, C due 1 May (A350, C check = 21 days at VHHH).
            _add_aircraft_with_c_due(conn, "HB-SWA", "A359", "2027-03-01")
            _add_aircraft_with_c_due(conn, "HB-SWB", "A359", "2027-04-10")
            _add_aircraft_with_c_due(conn, "HB-SWC", "A359", "2027-05-01")
            plan = maintenance.plan_swaps(conn, now=parse_iso("2027-01-01T00:00:00Z"))
            by_reg = {r["reg"]: r for g in plan["groups"] for ch in g["chains"] for r in ch}
            a, b, c = by_reg["HB-SWA"], by_reg["HB-SWB"], by_reg["HB-SWC"]
            # C goes in on 1 May — the day B comes out.
            assert b["go_in_date"] == "2027-04-10" and b["out_date"] == "2027-05-01"
            assert c["go_in_date"] == "2027-05-01" and c["out_date"] == "2027-05-22"
            # B is delivered with no aircraft coming out -> crew return as passengers;
            # C is delivered on B's out day -> crew fly B home.
            assert b["brings_home"] is None and b["flies_home_with"] == "HB-SWC"
            assert c["brings_home"] == "HB-SWB" and c["flies_home_with"] is None
            # A is too early to pair without going overdue -> alone.
            assert a["go_in_date"] == "2027-03-01" and a["out_date"] == "2027-03-22"
            assert a["brings_home"] is None and a["flies_home_with"] is None
            chain_b = next(ch for g in plan["groups"] for ch in g["chains"]
                           if any(r["reg"] == "HB-SWB" for r in ch))
            assert [r["reg"] for r in chain_b] == ["HB-SWB", "HB-SWC"]
            chain_a = next(ch for g in plan["groups"] for ch in g["chains"]
                           if any(r["reg"] == "HB-SWA" for r in ch))
            assert [r["reg"] for r in chain_a] == ["HB-SWA"]
            grp = next(g for g in plan["groups"] if any(r["reg"] == "HB-SWB" for ch in g["chains"] for r in ch))
            assert grp["base"] == "VHHH"


def test_plan_swaps_narrow_duration_and_early_days():
    from app.services.times import parse_iso
    with TestClient(app):
        with session() as conn:
            # A320 (narrow): C check = 10 days. Due dates 7 days apart -> go in 3 days early.
            _add_aircraft_with_c_due(conn, "HB-SWD", "A320", "2027-04-10", category="medium")
            _add_aircraft_with_c_due(conn, "HB-SWE", "A320", "2027-04-17", category="medium")
            plan = maintenance.plan_swaps(conn, now=parse_iso("2027-01-01T00:00:00Z"))
            by_reg = {r["reg"]: r for g in plan["groups"] for ch in g["chains"] for r in ch}
            d, e = by_reg["HB-SWD"], by_reg["HB-SWE"]
            assert e["go_in_date"] == "2027-04-17" and e["out_date"] == "2027-04-27"
            assert d["go_in_date"] == "2027-04-07" and d["out_date"] == "2027-04-17"
            assert d["early_days"] == 3
            assert d["duration_days"] == 10
            assert d["flies_home_with"] == "HB-SWE" and e["brings_home"] == "HB-SWD"
            grp = next(g for g in plan["groups"] if any(r["reg"] == "HB-SWD" for ch in g["chains"] for r in ch))
            assert grp["base"] == "LMML"


def test_maintenance_swaps_api():
    with TestClient(app) as client:
        r = client.get("/api/maintenance/swaps")
        assert r.status_code == 200
        body = r.json()
        assert "groups" in body and "early_limit_days" in body
        assert body["early_limit_days"] == 60


def test_aircraft_patch_stores_hangar_stand():
    with TestClient(app) as client:
        with session() as conn:
            _add_aircraft(conn, "HB-HNG", "A320")
        r = client.patch("/api/aircraft/HB-HNG", json={"maint_location": "Hangar 7 · Stand 42"})
        assert r.status_code == 200, r.text
        assert r.json()["aircraft"]["maint_location"] == "Hangar 7 · Stand 42"
        meta = client.get("/api/meta").json()
        ac = next(a for al in meta["airlines"] for a in al["aircraft"] if a["reg"] == "HB-HNG")
        assert ac["maint_location"] == "Hangar 7 · Stand 42"
        r2 = client.patch("/api/aircraft/HB-HNG", json={"maint_location": ""})
        assert r2.status_code == 200
        assert r2.json()["aircraft"]["maint_location"] == ""


def test_accrue_completed_flight_is_idempotent_and_covers_all_paths():
    with TestClient(app) as client:
        with session() as conn:
            ac_id = _add_aircraft(conn, "HB-ACR", "A320")
            ap = conn.execute("SELECT id FROM airport WHERE icao = 'LSZH'").fetchone()["id"]
            # (a) naturally completed flight: tracker in-block + GSX deboarding done
            conn.execute(
                "INSERT INTO flight (aircraft_id, flight_number, origin_id, dest_id, block_min, "
                "filed_etd_utc, etd_utc, eta_utc, actual_out_utc, actual_in_utc, "
                "deboarding_required, deboarding_done_utc, created_at, updated_at) "
                "VALUES (?, 'LX901', ?, ?, 125, '2026-12-20T10:00:00Z', '2026-12-20T10:00:00Z', "
                "'2026-12-20T12:05:00Z', '2026-12-20T10:00:00Z', '2026-12-20T12:10:00Z', 1, "
                "'2026-12-20T12:20:00Z', '2026-12-20T10:00:00Z', '2026-12-20T12:20:00Z')",
                (ac_id, ap, ap),
            )
            # (b) a flight still awaiting deboarding is not completed -> must not accrue
            conn.execute(
                "INSERT INTO flight (aircraft_id, flight_number, origin_id, dest_id, block_min, "
                "filed_etd_utc, etd_utc, eta_utc, actual_out_utc, actual_in_utc, "
                "deboarding_required, created_at, updated_at) "
                "VALUES (?, 'LX902', ?, ?, 60, '2026-12-21T10:00:00Z', '2026-12-21T10:00:00Z', "
                "'2026-12-21T11:00:00Z', '2026-12-21T10:00:00Z', '2026-12-21T11:00:00Z', 1, "
                "'2026-12-21T10:00:00Z', '2026-12-21T11:00:00Z')",
                (ac_id, ap, ap),
            )
            conn.commit()
            # The maintenance API syncs accruals; the completed flight is credited once.
            client.get("/api/maintenance/HB-ACR")
            rec = row(conn, "SELECT flight_hours, landings FROM aircraft WHERE id = ?", (ac_id,))
            assert abs(rec["flight_hours"] - 130 / 60.0) < 1e-6   # actual out→in = 130 min
            assert rec["landings"] == 1
            # Re-syncing must not double count.
            assert maintenance.sync_completed_flight_accruals(conn) == 0
            rec = row(conn, "SELECT flight_hours, landings FROM aircraft WHERE id = ?", (ac_id,))
            assert abs(rec["flight_hours"] - 130 / 60.0) < 1e-6 and rec["landings"] == 1


def test_filing_blocked_by_maintenance_check_via_api():
    with TestClient(app) as client:
        with session() as conn:
            # 749.9 FH flown on an A320 (A check due at 750 FH) -> 0.1 FH left.
            ac_id = _add_aircraft(conn, "HB-BLK", "A320", fh=749.9)
            maintenance.init_checks_for_aircraft(conn, ac_id, "A320")
            # The aircraft is active (has a flight on file), so its checks count down.
            ap = conn.execute("SELECT id FROM airport WHERE icao = 'LSZH'").fetchone()["id"]
            conn.execute(
                "INSERT INTO flight (aircraft_id, flight_number, origin_id, dest_id, block_min, "
                "filed_etd_utc, etd_utc, eta_utc, actual_in_utc, created_at, updated_at) "
                "VALUES (?, 'LX900', ?, ?, 120, '2027-01-02T10:00:00Z', '2027-01-02T10:00:00Z', "
                "'2027-01-02T12:00:00Z', '2027-01-02T12:00:00Z', '2027-01-02T10:00:00Z', "
                "'2027-01-02T12:00:00Z')",
                (ac_id, ap, ap),
            )
            conn.commit()
        # File for tomorrow so the fresh weekly check (due in 8 days) is still valid
        # after the A check is serviced; a fixed far-future date would legitimately
        # trip the next calendar check once the real clock catches up to it.
        tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).replace(
            hour=14, minute=0, second=0, microsecond=0)
        at = tomorrow.strftime("%Y-%m-%dT%H:%M:%SZ")
        payload = {
            "aircraft": "hb-blk", "flight_number": "LX1022", "origin": "LSZH", "dest": "EDDB",
            "date": tomorrow.strftime("%Y-%m-%d"), "etd_local": "15:00", "block_min": 70,
        }
        r = client.post(f"/api/flights?at={at}", json=payload)
        assert r.status_code == 400, r.text
        assert "maintenance" in r.text.lower() and "blocked" in r.text.lower()
        # Service the A check -> the aircraft is airworthy again and filing works.
        with session() as conn:
            maintenance.complete_check(conn, ac_id, "a")
        r2 = client.post(f"/api/flights?at={at}", json=payload)
        assert r2.status_code == 200, r2.text
        assert r2.json()["flight"]["ferry"] is False


def test_maintenance_assignment_roundtrip():
    with TestClient(app) as client:
        with session() as conn:
            _add_aircraft_with_c_due(conn, "HB-ASG", "A359", "2027-04-10")

        def plan_row():
            plan = client.get("/api/maintenance/swaps").json()
            return next(r for g in plan["groups"] for ch in g["chains"] for r in ch
                        if r["reg"] == "HB-ASG")

        assert plan_row()["assigned_to"] is None
        r = client.post("/api/maintenance/assignments", json={
            "reg": "HB-ASG", "check_type": "c", "user_id": "u-1", "user_name": "Etienne VERDET"})
        assert r.status_code == 200, r.text
        assert r.json()["assignment"]["user_name"] == "Etienne VERDET"
        row = plan_row()
        assert row["assigned_to"] == "Etienne VERDET" and row["assigned_user_id"] == "u-1"
        # Clearing with an empty name removes the assignment (registration is case-insensitive).
        r2 = client.post("/api/maintenance/assignments", json={
            "reg": "hb-asg", "check_type": "c", "user_name": ""})
        assert r2.status_code == 200
        assert plan_row()["assigned_to"] is None
        # Validation
        assert client.post("/api/maintenance/assignments", json={
            "reg": "HB-ASG", "check_type": "zzz", "user_name": "X"}).status_code == 400
        assert client.post("/api/maintenance/assignments", json={
            "reg": "NOPE", "check_type": "c", "user_name": "X"}).status_code == 404


def test_pilots_roster_endpoint():
    with TestClient(app) as client:
        with session() as conn:
            ac_id = _add_aircraft(conn, "HB-SBF", "A320")
            ap = conn.execute("SELECT id FROM airport WHERE icao = 'LSZH'").fetchone()["id"]
            conn.execute(
                "INSERT INTO flight (aircraft_id, flight_number, owner_id, owner_name, origin_id, "
                "dest_id, block_min, filed_etd_utc, etd_utc, eta_utc, simbrief_params_json, "
                "created_at, updated_at) VALUES (?, 'LX700', 'u-capt', 'Capt Example', ?, ?, 60, "
                "'2026-12-20T10:00:00Z', '2026-12-20T10:00:00Z', '2026-12-20T11:00:00Z', "
                "'{\"pid\": \"497098\"}', '2026-12-20T10:00:00Z', '2026-12-20T10:00:00Z')",
                (ac_id, ap, ap),
            )
            conn.commit()
        r = client.get("/api/pilots")
        assert r.status_code == 200
        body = r.json()
        assert "pilots" in body and body["count"] == len(body["pilots"])
        assert all(p.get("name") for p in body["pilots"])
        assert all("simbrief" in p for p in body["pilots"])
        names = [p["name"].lower() for p in body["pilots"]]
        assert "test pilot" in names  # configured pilot name is always offered
        capt = next(p for p in body["pilots"] if p["name"] == "Capt Example")
        assert capt["simbrief"] == "497098" and capt["id"] == "u-capt"


def test_idle_aircraft_enters_schedule_on_first_flight():
    with TestClient(app) as client:
        with session() as conn:
            ac_id = _add_aircraft(conn, "HB-IDL", "A320")
            maintenance.init_checks_for_aircraft(conn, ac_id, "A320")
            # Parked for ages: every check is overdue while it has no flights.
            conn.execute(
                "UPDATE aircraft_check SET due_utc='2020-01-01T00:00:00Z', due_fh=0 "
                "WHERE aircraft_id = ?", (ac_id,))
            conn.commit()
        # Idle aircraft are not in the swap plan.
        before = client.get("/api/maintenance/swaps").json()
        assert not any(r["reg"] == "HB-IDL" for g in before["groups"]
                       for ch in g["chains"] for r in ch)
        payload = {"aircraft": "HB-IDL", "flight_number": "LX2001", "origin": "LSZH",
                   "dest": "EDDB", "date": "2027-06-15", "etd_local": "06:30", "block_min": 70}
        r = client.post("/api/flights?at=2027-06-15T03:00:00Z", json=payload)
        assert r.status_code == 200, r.text
        # Its schedule started fresh at activation instead of being overdue.
        with session() as conn:
            checks = {c["check_type"]: c for c in maintenance.all_checks(conn, ac_id)}
        assert checks["weekly"]["status"] == "ok"
        assert checks["a"]["status"] == "ok"
        assert checks["c"]["status"] == "ok"
        # Now that it has a flight it appears in the swap plan.
        after = client.get("/api/maintenance/swaps").json()
        assert any(r["reg"] == "HB-IDL" for g in after["groups"]
                   for ch in g["chains"] for r in ch)
