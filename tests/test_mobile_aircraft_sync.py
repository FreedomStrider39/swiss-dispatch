import time
from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from app.db import session
from app.main import app
from app.services import mobile as mobile_service

REG = "HB-JZQ"
PNG = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAFgwJ/lQn4WQAAAABJRU5ErkJggg=="
AT = "2027-06-15T03:00:00Z"


def _cleanup():
    with session() as conn:
        conn.execute("DELETE FROM flight WHERE aircraft_id IN (SELECT id FROM aircraft WHERE reg = ?)", (REG,))
        conn.execute("DELETE FROM aircraft_photo WHERE reg = ?", (REG,))
        conn.execute("DELETE FROM aircraft WHERE reg = ?", (REG,))
        conn.execute("DELETE FROM airframe_db WHERE reg = ?", (REG,))
    mobile_service.clear_airframe_media_cache(REG)


def test_mobile_aircraft_media_follows_pc_airline_photo_and_custom_upload():
    try:
        with TestClient(app) as client:
            _cleanup()
            created = client.post(
                "/api/aircraft",
                json={"reg": REG, "airline_icao": "EDW", "type_icao": "A333", "type_name": "Airbus A330-343", "skip_lookup": True},
            )
            assert created.status_code == 201, created.text
            with session() as conn:
                conn.execute(
                    """INSERT OR REPLACE INTO airframe_db
                       (reg, type_icao, manufacturer, model, operator, operator_icao, photo_url, photo_thumb_url,
                        photo_credit, photo_page_url, source, enriched_at)
                       VALUES (?, 'A333', 'Airbus', 'A330-343', 'Old Airline', 'OLD', ?, ?, 'Old credit',
                               'https://example.test/photo', 'test', '2026-12-28T18:00:00Z')""",
                    (REG, "https://images.test/old-280.jpg", "https://images.test/old-t.jpg"),
                )
                conn.commit()
            mobile_service.clear_airframe_media_cache(REG)
            with session() as conn:
                media = mobile_service._airframe_media(conn, REG)
            # Fleet assignment (Edelweiss) wins over the airframe DB's old operator.
            assert media["operator"] == "Edelweiss Air"
            assert media["operator_icao"] == "EDW"
            assert media["airline_icao"] == "EDW" and media["airline_name"] == "Edelweiss Air"
            assert media["type_icao"] == "A333"
            assert media["photo_url"] == "https://images.test/old-280.jpg"

            # Manual PC fleet photo wins over the database photo and is sent to the phone.
            r = client.put(f"/api/aircraft/{REG}/photo", json={"data": PNG})
            assert r.status_code == 200, r.text
            with session() as conn:
                media = mobile_service._airframe_media(conn, REG)
            assert media["photo_url"] == PNG and media["photo_thumb_url"] == PNG
            assert media["photo_credit"] == "Custom photo" and media.get("photo_custom") is True
            assert "photo_page_url" not in media

            # Clearing the custom photo returns to the database photo.
            r = client.put(f"/api/aircraft/{REG}/photo", json={"data": ""})
            assert r.status_code == 200, r.text
            with session() as conn:
                media = mobile_service._airframe_media(conn, REG)
            assert media["photo_url"] == "https://images.test/old-280.jpg" and not media.get("photo_custom")

            # A PC airframe refresh changes the DB photo: bounded TTL means the phone catches
            # up even if no explicit cache clear happened, and the next snapshot has it.
            with session() as conn:
                conn.execute(
                    "UPDATE airframe_db SET photo_url = ?, photo_thumb_url = ? WHERE reg = ?",
                    ("https://images.test/new-280.jpg", "https://images.test/new-t.jpg", REG),
                )
                conn.commit()
                media = mobile_service._airframe_media(conn, REG)  # cache hit immediately
                assert media["photo_url"] == "https://images.test/old-280.jpg"
                cached_at, cached_media = mobile_service._media_cache[REG]
                mobile_service._media_cache[REG] = (cached_at - 60.0, cached_media)
                media = mobile_service._airframe_media(conn, REG)  # TTL expired -> refresh
            assert media["photo_url"] == "https://images.test/new-280.jpg"

            # Move the aircraft back to SWISS: media operator follows the fleet move.
            r = client.patch(f"/api/aircraft/{REG}", json={"airline_icao": "SWR"})
            assert r.status_code == 200, r.text
            with session() as conn:
                media = mobile_service._airframe_media(conn, REG)
            assert media["operator"] == "SWISS International Air Lines" or media["operator"] == "SWISS"
            assert media["operator_icao"] == "SWR" and media["airline_icao"] == "SWR"

            # The relay snapshot carries the synced airline + photo on the flight.
            filed = client.post(f"/api/flights?at={AT}", json={
                "aircraft": REG, "flight_number": "LX1022", "origin": "LSZH", "dest": "EDDB",
                "date": "2027-06-15", "etd_local": "06:30", "block_min": 70,
            })
            assert filed.status_code == 200, filed.text
            listed = client.get(f"/api/flights?at={AT}&track=false").json()["flights"]
            with session() as conn:
                snap = mobile_service.build_snapshot(conn, listed, None, datetime(2027, 6, 15, 3, 0, tzinfo=UTC), [])
            phone = next(f for f in snap["flights"] if (f.get("aircraft") or {}).get("reg") == REG)
            assert phone["airline"]["icao"] == "SWR"
            assert phone["aircraft"]["operator_icao"] == "SWR"
            assert phone["aircraft"]["photo_url"] == "https://images.test/new-280.jpg"
            assert phone["aircraft"]["operator"] == "SWISS International Air Lines"
    finally:
        _cleanup()


def test_phone_uses_flight_airline_and_cache_busted_assets():
    js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    html = Path("docs/mobile/index.html").read_text(encoding="utf-8")
    main_src = Path("app/main.py").read_text(encoding="utf-8")
    mobile_src = Path("app/services/mobile.py").read_text(encoding="utf-8")
    assert "(f.airline && f.airline.name) || ac.operator || ac.manufacturer" in js
    assert 'href="style.css?v=0.16.96"' in html and 'src="config.js?v=0.16.96"' in html and 'src="app.js?v=0.16.96"' in html
    assert "_MEDIA_CACHE_TTL_SEC = 15.0" in mobile_src
    assert "clear_airframe_media_cache" in main_src
    assert main_src.count("mobile_service.clear_airframe_media_cache(") >= 5
    assert "LEFT JOIN aircraft_photo ap ON UPPER(ap.reg) = UPPER(ac.reg)" in mobile_src
    assert 'media["photo_credit"] = "Custom photo"' in mobile_src
