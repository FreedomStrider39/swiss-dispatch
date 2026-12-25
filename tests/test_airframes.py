import asyncio
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from app.db import row, session
from app.main import app
from app.services import airframes as airframes_service
from app.services import flights as flights_service

DAY = "2027-06-15"
AT = "2027-06-15T03:00:00Z"  # 05:00 local in Zurich


def _file(client: TestClient, reg: str, number: str, etd_local: str, block_min: int = 70,
          origin: str = "LSZH", dest: str = "EDDB") -> dict:
    response = client.post(
        f"/api/flights?at={AT}",
        json={
            "aircraft": reg,
            "flight_number": number,
            "origin": origin,
            "dest": dest,
            "date": DAY,
            "etd_local": etd_local,
            "block_min": block_min,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["flight"]


def _cleanup_airframe(reg: str) -> None:
    with session() as conn:
        conn.execute("DELETE FROM aircraft WHERE reg = ?", (reg,))
        conn.execute("DELETE FROM airframe_db WHERE reg = ?", (reg,))


def test_seed_fleet_only_once_and_preserve_user_changes(tmp_path):
    from app import seed as seed_module

    conn = sqlite3.connect(tmp_path / "fresh.db")
    try:
        schema = (Path(__file__).resolve().parent.parent / "app" / "schema.sql").read_text(
            encoding="utf-8"
        )
        conn.executescript(schema)
        seed_module.seed(conn)
        from app.swiss_fleet import ALL_FLEET

        assert conn.execute("SELECT COUNT(*) FROM aircraft").fetchone()[0] == len(ALL_FLEET)
        assert conn.execute("SELECT COUNT(*) FROM airline").fetchone()[0] == 3

        # Simulate the pilot editing one example airframe and removing another.
        conn.execute(
            "UPDATE aircraft SET min_turn = 52, category = 'light', notes = 'mine' "
            "WHERE reg = 'HB-IJL'"
        )
        conn.execute("DELETE FROM aircraft WHERE reg = 'HB-JCA'")
        seed_module.seed(conn)

        edited = conn.execute(
            "SELECT min_turn, category, notes FROM aircraft WHERE reg = 'HB-IJL'"
        ).fetchone()
        assert tuple(edited) == (52, "light", "mine")
        assert conn.execute("SELECT COUNT(*) FROM aircraft WHERE reg = 'HB-JCA'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM aircraft").fetchone()[0] == len(ALL_FLEET) - 1
    finally:
        conn.close()


def test_airframe_database_is_seeded_and_meta_has_profiles():
    with TestClient(app) as client:
        meta = client.get("/api/meta").json()
        fleet = {ac["reg"]: ac for ac in meta["airline"]["aircraft"]}
        jba = fleet["HB-JBA"]
        assert jba["type_icao"] == "BCS1"
        assert jba["type_name"] == "Airbus A220-100"
        assert jba["icao24"] == "4b17de"
        assert jba["msn"] == "50010"
        assert jba["manufacturer"] == "Bombardier Inc."
        assert jba["model"] == "BD-500-1A10 (CS100)"
        assert "PW1524G" in jba["engines"]
        assert jba["built"] == "2016-01-01"
        assert jba["registered"] == "2016-06-29"
        assert jba["operator"] == "Swiss International Air Lines"
        assert jba["country"] == "Switzerland"
        assert jba["age_years"] == datetime.now(UTC).year - 2016
        assert jba["airfleets_url"] == "https://www.airfleets.net/ficheapp/plane-csr-50010.htm"
        assert "OpenSky Network" in jba["profile_source"]
        assert jba["photo_url"]
        assert jba["in_fleet"] is True
        assert jba["min_turn"] == 35 and jba["category"] == "light"
        # Current SWISS A320 example with bundled profile data.
        ijl = fleet["HB-IJL"]
        assert ijl["msn"] == "603"
        assert ijl["airfleets_url"].endswith("/plane-a320-603.htm")
        # Newer delivery added beyond the OpenSky snapshot.
        ifa = fleet["HB-IFA"]
        assert ifa["type_icao"] == "A359" and ifa["msn"] == "737"
        assert ifa["icao24"] == "4b15a2"

        exact = client.get("/api/airframes/search?q=HB-JBA").json()
        assert exact["count"] >= 1
        first = exact["airframes"][0]
        assert first["reg"] == "HB-JBA" and first["in_fleet"] is True
        assert first["msn"] == "50010"

        # Missing hyphen is tolerated.
        no_hyphen = client.get("/api/airframes/search?q=HBJBA").json()
        assert no_hyphen["airframes"][0]["reg"] == "HB-JBA"

        by_msn = client.get("/api/airframes/search?q=4673").json()
        assert any(a["reg"] == "HB-JLQ" and a["msn"] == "4673" for a in by_msn["airframes"])

        by_type = client.get("/api/airframes/search?q=A220").json()
        assert {a["type_icao"] for a in by_type["airframes"]} <= {"BCS1", "BCS3"}
        assert any(a["reg"] == "HB-JBA" for a in by_type["airframes"])

        assert client.get("/api/airframes/search?q=").json()["count"] == 0


def test_airframe_live_lookup_register_update_delete(monkeypatch):
    calls: list[str] = []

    async def fake_live(reg):
        calls.append(reg)
        return (
            {
                "reg": reg,
                "icao24": "4b18f2",
                "type_icao": "A320",
                "manufacturer": "Airbus",
                "model": "A320 214",
                "operator": "Swiss International Air Lines",
                "operator_icao": "SWR",
                "owner": "Swiss International Air Lines",
                "country": "Switzerland",
            },
            {
                "photo_url": "https://images.test/hb-jlq.jpg",
                "photo_thumb_url": "https://images.test/hb-jlq-t.jpg",
                "photo_credit": "Test Photographer / Planespotters",
                "photo_page_url": "https://www.planespotters.net/photo/123",
            },
            None,
        )

    monkeypatch.setattr(airframes_service, "_live_enrich", fake_live)
    try:
        with TestClient(app) as client:
            # Local data + live photo/operator enrichment, registration without hyphen.
            looked = client.get("/api/airframes/lookup?reg=hbijb")
            assert looked.status_code == 200, looked.text
            ac = looked.json()["airframe"]
            assert ac["reg"] == "HB-IJB" and ac["in_fleet"] is False
            assert ac["type_name"] == "Airbus A320-214"
            assert ac["msn"] == "545"
            assert ac["photo_url"] == "https://images.test/hb-jlq.jpg"
            assert ac["photo_credit"] == "Test Photographer / Planespotters"
            assert ac["airfleets_url"] == "https://www.airfleets.net/ficheapp/plane-a320-545.htm"
            assert ac["suggested_category"] == "medium"
            assert ac["suggested_min_turn"] == 45
            assert "OpenSky Network" in ac["profile_source"]
            assert "ADSBDB" in ac["profile_source"] and "Planespotters" in ac["profile_source"]
            assert calls == ["HB-IJB"]

            # Cached enrichment: a second lookup stays instant and makes no HTTP call.
            again = client.get("/api/airframes/lookup?reg=HB-IJB").json()["airframe"]
            assert again["photo_url"] == "https://images.test/hb-jlq.jpg"
            assert calls == ["HB-IJB"]

            # Register the airframe with custom dispatch settings.
            created = client.post(
                "/api/aircraft",
                json={
                    "reg": "HBIJB",
                    "category": "medium",
                    "min_turn": 50,
                    "notes": "Checked frame for short-haul",
                },
            )
            assert created.status_code == 201, created.text
            fleet_ac = created.json()["aircraft"]
            assert fleet_ac["reg"] == "HB-IJB" and fleet_ac["in_fleet"] is True
            assert fleet_ac["min_turn"] == 50
            assert fleet_ac["notes"] == "Checked frame for short-haul"
            assert fleet_ac["photo_url"] == "https://images.test/hb-jlq.jpg"

            meta = client.get("/api/meta").json()
            by_reg = {a["reg"]: a for a in meta["airline"]["aircraft"]}
            assert "HB-IJB" in by_reg
            assert by_reg["HB-IJB"]["msn"] == "545"
            assert by_reg["HB-IJB"]["photo_thumb_url"] == "https://images.test/hb-jlq-t.jpg"
            assert client.get("/api/airframes/search?q=HB-IJB").json()["airframes"][0]["in_fleet"] is True

            duplicate = client.post("/api/aircraft", json={"reg": "HB-IJB"})
            assert duplicate.status_code == 409
            assert "already registered" in duplicate.json()["detail"]

            patched = client.patch(
                "/api/aircraft/HB-IJB",
                json={"category": "heavy", "min_turn": 80, "notes": "Moved to heavy"},
            )
            assert patched.status_code == 200, patched.text
            updated = patched.json()["aircraft"]
            assert updated["category"] == "heavy" and updated["min_turn"] == 80
            assert updated["notes"] == "Moved to heavy"

            assert client.patch("/api/aircraft/HB-IJB", json={"min_turn": 5}).status_code == 400
            assert client.patch("/api/aircraft/HB-IJB", json={}).status_code == 400
            assert client.patch("/api/aircraft/HB-NOPE", json={"min_turn": 45}).status_code == 404

            removed = client.delete("/api/aircraft/HB-IJB")
            assert removed.status_code == 200 and removed.json()["removed"] == "HB-IJB"
            assert client.delete("/api/aircraft/HB-IJB").status_code == 404
            fleet_after = {a["reg"] for a in client.get("/api/meta").json()["airline"]["aircraft"]}
            assert "HB-IJB" not in fleet_after
    finally:
        _cleanup_airframe("HB-IJB")


def test_airframe_online_only_manual_and_error_paths(monkeypatch):
    async def online_only(reg):
        if reg == "HB-TST":
            return (
                {
                    "reg": reg,
                    "icao24": "4b9999",
                    "type_icao": "PC12",
                    "manufacturer": "Pilatus",
                    "model": "PC-12 NGX",
                    "operator": "Test Operator",
                    "operator_icao": "TST",
                    "owner": "Test Operator",
                    "country": "Switzerland",
                },
                {
                    "photo_url": "https://images.test/hb-tst.jpg",
                    "photo_thumb_url": "https://images.test/hb-tst-t.jpg",
                    "photo_credit": "Photo Tester / Planespotters",
                    "photo_page_url": "https://www.planespotters.net/photo/999",
                },
                None,
            )
        if reg == "HB-ERR":
            return None, None, "ADSBDB unreachable (ConnectError)"
        return None, None, None

    monkeypatch.setattr(airframes_service, "_live_enrich", online_only)
    try:
        with TestClient(app) as client:
            # Registering a registration not in the local database looks it up online.
            created = client.post("/api/aircraft", json={"reg": "HB-TST"})
            assert created.status_code == 201, created.text
            ac = created.json()["aircraft"]
            assert ac["reg"] == "HB-TST"
            assert ac["type_icao"] == "PC12"
            assert ac["type_name"] == "Pilatus PC-12"
            assert ac["category"] == "light" and ac["min_turn"] == 35
            assert ac["photo_url"] == "https://images.test/hb-tst.jpg"
            assert ac["operator"] == "Test Operator"
            assert ac["profile_source"] == "ADSBDB + Planespotters"
            assert ac["in_fleet"] is True

            # A registration with no online data returns a helpful 404 on lookup.
            missing = client.get("/api/airframes/lookup?reg=HB-NONE")
            assert missing.status_code == 404
            assert "register it manually" in missing.json()["detail"]
            no_type = client.post("/api/aircraft", json={"reg": "HB-NONE"})
            assert no_type.status_code == 400
            assert "aircraft type" in no_type.json()["detail"].lower()

            # Network failure surfaces a 502 rather than pretending there is no data.
            failed = client.get("/api/airframes/lookup?reg=HB-ERR")
            assert failed.status_code == 502
            assert "ADSBDB unreachable" in failed.json()["detail"]

            # Manual fallback registration stores its own reference row.
            manual = client.post(
                "/api/aircraft",
                json={
                    "reg": "HB-MAN",
                    "type_icao": "A320",
                    "type_name": "Airbus A320-214",
                    "manufacturer": "Airbus",
                    "model": "A320-214",
                    "msn": "9999",
                    "category": "medium",
                    "min_turn": 45,
                    "notes": "Manual test frame",
                    "skip_lookup": True,
                },
            )
            assert manual.status_code == 201, manual.text
            manual_ac = manual.json()["aircraft"]
            assert manual_ac["reg"] == "HB-MAN"
            assert manual_ac["msn"] == "9999"
            assert manual_ac["type_name"] == "Airbus A320-214"
            assert manual_ac["profile_source"] == "Manual entry"
            assert client.get("/api/airframes/search?q=HB-MAN").json()["airframes"][0]["in_fleet"] is True

            # Invalid registrations / fields are rejected.
            assert client.post("/api/aircraft", json={"reg": "?"}).status_code == 400
            bad_turn = client.post(
                "/api/aircraft",
                json={
                    "reg": "HB-BAD", "type_icao": "A320", "min_turn": 999,
                    "category": "medium", "skip_lookup": True,
                },
            )
            assert bad_turn.status_code == 400
            bad_type = client.post(
                "/api/aircraft",
                json={"reg": "HB-BAD", "type_icao": "TOOLONGTYPE", "skip_lookup": True},
            )
            assert bad_type.status_code == 400
    finally:
        for reg in ("HB-TST", "HB-MAN", "HB-NONE", "HB-ERR", "HB-BAD"):
            _cleanup_airframe(reg)


def test_flight_payload_distance_and_fuel_estimates():
    with TestClient(app) as client:
        # A320 LSZH→EDDB, 70 min: ~350 nm great-circle, 2400 kg/h => 2800 kg.
        flight = _file(client, "HB-IJL", "LX1022", "06:30", 70)
        assert 330 <= flight["distance_nm"] <= 370
        assert flight["fuel_flow_kg_h"] == 2400
        assert flight["fuel_burn_kg"] == 2800

        # B777-300ER, 8 h block: 7500 kg/h => 60,000 kg.
        heavy = _file(client, "HB-JNA", "LX9002", "09:00", 480)
        assert heavy["distance_nm"] == flight["distance_nm"]
        assert heavy["fuel_flow_kg_h"] == 7500
        assert heavy["fuel_burn_kg"] == 60000

        # Unknown types fall back by category; zero block time burns nothing.
        assert flights_service.estimate_fuel_burn_kg(60, "ZZZZ", "light") == 1600
        assert flights_service.estimate_fuel_burn_kg(60, "ZZZZ", "medium") == 2400
        assert flights_service.estimate_fuel_burn_kg(0, "A320", "medium") == 0
        # Totals in the list endpoint expose the same per-flight estimates.
        listed = client.get(f"/api/flights?at={AT}&track=false").json()["flights"]
        by_number = {f["flight_number"]: f for f in listed}
        assert by_number["LX1022"]["distance_nm"] == flight["distance_nm"]
        assert by_number["LX9002"]["fuel_burn_kg"] == 60000


def test_airframe_min_gap_change_recalculates_chain_and_delete_is_blocked():
    with TestClient(app) as client:
        # First flight LSZH -> LSGG (both SWISS home bases, so the LSGG turn uses the base gap).
        first = _file(client, "HB-IJL", "LX1022", "06:30", 70, dest="LSGG")
        second = _file(client, "HB-IJL", "LX1023", "08:00", 70, origin="LSGG", dest="LSZH")
        # 06:30 local = 04:30Z, lands 05:40Z; +45 min => 06:25Z coordinated push,
        # even though LX1023 was filed for 08:00 local (06:00Z) => delayed 25 min.
        assert first["etd_utc"] == "2027-06-15T04:30:00Z"
        assert second["filed_etd_utc"] == "2027-06-15T06:00:00Z"
        assert second["etd_utc"] == "2027-06-15T06:25:00Z"
        assert second["timing"]["code"] == "delayed"

        patched = client.patch("/api/aircraft/HB-IJL", json={"min_turn": 30})
        assert patched.status_code == 200, patched.text
        shifts = patched.json()["shifts"]
        assert len(shifts) == 1
        assert shifts[0]["flight_number"] == "LX1023"
        assert shifts[0]["new_etd_utc"] == "2027-06-15T06:10:00Z"

        flights = client.get(f"/api/flights?at={AT}&track=false").json()["flights"]
        lx1023 = next(f for f in flights if f["flight_number"] == "LX1023")
        assert lx1023["etd_utc"] == "2027-06-15T06:10:00Z"
        assert lx1023["timing"]["code"] == "on_time"

        # The airframe cannot be removed while flights are still filed on it.
        blocked = client.delete("/api/aircraft/HB-IJL")
        assert blocked.status_code == 409
        assert "2 flights are filed" in blocked.json()["detail"]


def test_planelogger_profile_parsing_and_date_format():
    import httpx
    html = (
        '<td id="serial">055010</td>'
        '<td id="lineNumber">1234</td>'
        '<td id="firstFlight">28.04.17</td>'
        '<a id="modelLink">A220-300</a>'
    )

    def handler(request):
        return httpx.Response(200, text=html)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await airframes_service._fetch_planelogger(client, "HB-JCA")

    data = asyncio.run(run())
    assert data == {
        "first_flight": "2017-04-28",
        "msn": "55010",
        "line_number": "1234",
        "model": "A220-300",
    }
    assert airframes_service._planelogger_date("21.02.11") == "2011-02-21"
    assert airframes_service._planelogger_date("bad") == ""
