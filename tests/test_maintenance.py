"""Tests for periodic aircraft maintenance tracking and the What's New popup."""
from __future__ import annotations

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
    payload = whats_new.notes_for("0.16.48", None)
    assert payload["version"] == "0.16.48"
    versions = [e["version"] for e in payload["entries"]]
    assert "0.16.48" in versions
    newer = whats_new.notes_for("0.16.48", "0.16.47")
    assert [e["version"] for e in newer["entries"]] == ["0.16.48"]
    assert whats_new.notes_for("0.16.48", "0.16.48")["entries"] == []
    generic = whats_new.notes_for("0.16.99", "0.16.48")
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
