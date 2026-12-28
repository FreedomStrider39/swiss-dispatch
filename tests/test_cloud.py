import json

from fastapi.testclient import TestClient

from app.db import session
from app.main import app

DAY = "2027-06-15"
AT = "2027-06-15T03:00:00Z"
USER_ID = "11111111-1111-1111-1111-111111111111"


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.text = str(payload)

    def json(self):
        return self._payload


class FakeSupabase:
    def __init__(self):
        self.tables = {"profiles": {}, "aircraft": {}, "flights": {}}
        self.auth_calls = []
        self.rest_calls = []
        self.metadata = {"display_name": "Etienne"}
        self.avatars = {}

    def request(self, method, url, *, headers, json=None, params=None):
        self.auth_calls.append((method, url, json))
        if "/avatars/" in url:
            path = url.split("/avatars/", 1)[1]
            if path == "me":
                if method == "PUT":
                    photo = str((json or {}).get("photo") or "")
                    if photo:
                        self.avatars[USER_ID] = photo
                    else:
                        self.avatars.pop(USER_ID, None)
                    return FakeResponse({"ok": True, "user_id": USER_ID})
                if method == "DELETE":
                    self.avatars.pop(USER_ID, None)
                    return FakeResponse({}, 204)
            if method == "GET":
                uid = path.strip("/")
                if self.avatars.get(uid):
                    return FakeResponse({"user_id": uid, "photo": self.avatars[uid]})
                return FakeResponse({"error": "not found"}, 404)
            raise AssertionError(f"Unexpected avatar call: {method} {url}")
        if url.endswith("/auth/v1/admin/users"):
            self.metadata = dict(json.get("user_metadata") or {})
            return FakeResponse({
                "id": USER_ID, "email": json["email"],
                "user_metadata": self.metadata,
            })
        if method == "PUT" and "/auth/v1/admin/users/" in url:
            self.metadata = dict(json.get("user_metadata") or {})
            return FakeResponse({"id": url.rsplit("/", 1)[-1], "user_metadata": self.metadata})
        if url.endswith("/auth/v1/logout"):
            return FakeResponse({}, 204)
        if "grant_type=password" in url:
            if json.get("password") == "wrong-password":
                return FakeResponse({"error_description": "Invalid login credentials"}, 400)
            return FakeResponse({
                "access_token": "access-1", "refresh_token": "refresh-1", "expires_in": 3600,
                "user": {
                    "id": USER_ID, "email": json["email"],
                    "user_metadata": dict(self.metadata),
                },
            })
        if "grant_type=refresh_token" in url:
            return FakeResponse({
                "access_token": "access-2", "refresh_token": "refresh-2", "expires_in": 3600,
                "user": {"id": USER_ID, "email": "pilot@test.ch", "user_metadata": dict(self.metadata)},
            })
        raise AssertionError(f"Unexpected auth call: {method} {url}")

    def rest(self, conn, method, path, *, params=None, json=None, prefer=None,
             service=False, retry_auth=True):
        params = params or {}
        table = path.strip("/")
        store = self.tables.setdefault(table, {})
        self.rest_calls.append((method, table, params, json))
        if method == "GET":
            items = list(store.values())
            offset = int(params.get("offset") or 0)
            limit = int(params.get("limit") or 1000)
            return FakeResponse(items[offset:offset + limit])
        if method == "POST":
            rows_in = json if isinstance(json, list) else [json]
            key = params.get("on_conflict") or ("reg" if table == "aircraft" else "id")
            for row in rows_in:
                merged = dict(store.get(row[key], {}))
                merged.update(row)
                store[row[key]] = merged
            return FakeResponse(rows_in)
        if method == "PATCH":
            for row in store.values():
                if table == "profiles" and params.get("id") == f"eq.{row['id']}":
                    row.update(json)
            return FakeResponse([])
        if method == "DELETE":
            if table == "flights" and str(params.get("id", "")).startswith("eq."):
                store.pop(params["id"][3:], None)
            if table == "aircraft" and str(params.get("reg", "")).startswith("eq."):
                store.pop(params["reg"][3:], None)
            return FakeResponse([])
        raise AssertionError(f"Unexpected REST call: {method} {table}")


def _flight_payload(**overrides):
    payload = {
        "aircraft": "HB-JBA", "flight_number": "LX1022", "origin": "LSZH",
        "dest": "EDDB", "date": DAY, "etd_local": "06:30", "block_min": 70,
    }
    payload.update(overrides)
    return payload


def test_supabase_signup_login_shared_fleet_and_flights(monkeypatch):
    from app import config
    from app.services import cloud as cloud_service

    fake = FakeSupabase()
    monkeypatch.setattr(config, "SUPABASE_URL", "https://test.supabase.co")
    monkeypatch.setattr(config, "SUPABASE_ANON_KEY", "anon-key")
    monkeypatch.setattr(config, "SUPABASE_SERVICE_ROLE_KEY", "service-key")
    monkeypatch.setattr(cloud_service, "_request", fake.request)
    monkeypatch.setattr(cloud_service, "rest", fake.rest)

    with TestClient(app) as client:
        status = client.get("/api/auth/status").json()
        assert status["configured"] is True and status["authenticated"] is False
        assert status["auto_confirm"] is True

        # Shared mutations require a signed-in pilot.
        blocked = client.post(f"/api/flights?at={AT}", json=_flight_payload())
        assert blocked.status_code == 401

        # Registration asks for full name + date of birth; both are mandatory.
        base_signup = {"email": "Pilot@Test.ch", "password": "secret1"}
        no_name = client.post("/api/auth/signup", json={**base_signup, "date_of_birth": "1990-05-12"})
        assert no_name.status_code == 400
        assert "full name" in no_name.json()["detail"].lower()
        no_dob = client.post("/api/auth/signup", json={**base_signup, "full_name": "Etienne Muster"})
        assert no_dob.status_code == 400
        assert "date of birth" in no_dob.json()["detail"].lower()
        future = client.post("/api/auth/signup", json={
            **base_signup, "full_name": "Etienne Muster", "date_of_birth": "2999-01-01",
        })
        assert future.status_code == 400
        assert client.get("/api/auth/status").json()["authenticated"] is False

        # Open sign-up: auto-confirmed with the service key, then signed in.
        created = client.post("/api/auth/signup", json={
            **base_signup, "full_name": "  Etienne   Muster ", "date_of_birth": "1990-05-12",
        })
        assert created.status_code == 200, created.text
        data = created.json()
        assert data["needs_confirmation"] is False
        assert data["user"]["email"] == "pilot@test.ch"
        assert data["user"]["display_name"] == "Etienne Muster"
        assert data["user"]["full_name"] == "Etienne Muster"
        assert data["user"]["date_of_birth"] == "1990-05-12"
        assert data["profile"]["full_name"] == "Etienne Muster"
        assert data["profile"]["date_of_birth"] == "1990-05-12"
        assert fake.metadata["full_name"] == "Etienne Muster"
        assert fake.metadata["date_of_birth"] == "1990-05-12"

        # First login seeded the shared fleet (139 aircraft) + profile.
        assert len(fake.tables["profiles"]) == 1
        assert fake.tables["profiles"][USER_ID]["display_name"] == "Etienne Muster"
        assert len(fake.tables["aircraft"]) == 139
        assert {a["airline_icao"] for a in fake.tables["aircraft"].values()} == {"SWR", "EDW", "OAW", "CSW"}
        assert fake.tables["aircraft"]["HB-IHA"]["type_icao"] == "A359"
        assert fake.tables["aircraft"]["HB-AZA"]["airline_icao"] == "OAW"

        meta = client.get("/api/meta").json()
        assert meta["auth"]["authenticated"] is True
        assert meta["auth"]["user"]["display_name"] == "Etienne Muster"
        assert meta["pilot_name"] == "Etienne Muster"
        assert meta["profile"]["signed_in"] is True
        assert meta["profile"]["full_name"] == "Etienne Muster"
        assert meta["profile"]["date_of_birth"] == "1990-05-12"
        assert meta["profile"]["simbrief_user"] == ""
        assert {a["icao"]: len(a["aircraft"]) for a in meta["airlines"]} == {
            "SWR": 87, "EDW": 25, "OAW": 22, "CSW": 5,
        }

        # Identity-card profile edit: SimBrief Pilot ID + photo, with validation.
        photo = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
        patched_profile = client.patch("/api/auth/profile", json={"simbrief_user": "497098", "photo": photo})
        assert patched_profile.status_code == 200, patched_profile.text
        prof = patched_profile.json()["profile"]
        assert prof["simbrief_user"] == "497098" and prof["photo"] == photo
        assert fake.metadata["simbrief_user"] == "497098" and fake.metadata["full_name"] == "Etienne Muster"
        # The profile photo is synced through the account metadata so it follows the
        # pilot to another device (the shared profiles table has no photo column).
        assert fake.metadata["photo"] == photo
        assert client.get("/api/settings").json()["values"]["simbrief_user"] == "497098"
        assert client.get("/api/meta").json()["auth"]["user"]["simbrief_user"] == "497098"
        assert client.patch("/api/auth/profile", json={"simbrief_user": "abc"}).status_code == 400
        assert client.patch("/api/auth/profile", json={"photo": "javascript:alert(1)"}).status_code == 400
        assert client.patch("/api/auth/profile", json={"date_of_birth": "2999-01-01"}).status_code == 400
        assert client.patch("/api/auth/profile", json={"full_name": "   "}).status_code == 400
        renamed = client.patch("/api/auth/profile", json={"full_name": "Etienne M. Pilot"}).json()
        assert renamed["profile"]["full_name"] == "Etienne M. Pilot"
        assert renamed["profile"]["display_name"] == "Etienne M. Pilot"
        assert fake.tables["profiles"][USER_ID]["display_name"] == "Etienne M. Pilot"
        assert fake.metadata["full_name"] == "Etienne M. Pilot"
        assert client.get("/api/meta").json()["pilot_name"] == "Etienne M. Pilot"

        # Filing a flight tags it with the pilot and pushes it to the shared table.
        filed = client.post(f"/api/flights?at={AT}", json=_flight_payload())
        assert filed.status_code == 200, filed.text
        assert filed.json()["cloud_error"] is None
        flight = filed.json()["flight"]
        assert flight["pilot"]["name"] == "Etienne M. Pilot"
        assert flight["pilot"]["id"] == USER_ID
        assert len(fake.tables["flights"]) == 1
        remote = next(iter(fake.tables["flights"].values()))
        assert remote["id"] == flight["cloud_id"]
        assert remote["aircraft_reg"] == "HB-JBA" and remote["owner_name"] == "Etienne M. Pilot"
        assert remote["origin_icao"] == "LSZH" and remote["dest_icao"] == "EDDB"
        assert remote["etd_utc"] == "2027-06-15T04:30:00Z"

        # Another pilot's flight appears after a pull and keeps its pilot name.
        fake.tables["flights"]["22222222-2222-2222-2222-222222222222"] = {
            "id": "22222222-2222-2222-2222-222222222222",
            "aircraft_reg": "HB-JCA", "owner_id": "other", "owner_name": "Second Pilot",
            "flight_number": "LX999", "callsign": "SWR999",
            "origin_icao": "LSZH", "dest_icao": "LSGG", "block_min": 45,
            "filed_etd_utc": "2027-06-15T05:00:00Z", "etd_utc": "2027-06-15T05:00:00Z",
            "eta_utc": "2027-06-15T05:45:00Z", "created_at": "2027-06-01T10:00:00Z",
            "updated_at": "2027-06-01T10:00:00Z",
        }
        listed = client.get(f"/api/flights?at={AT}&track=false").json()
        assert listed["cloud"]["error"] is None
        by_number = {f["flight_number"]: f for f in listed["flights"]}
        assert by_number["LX999"]["pilot"]["name"] == "Second Pilot"
        assert by_number["LX1022"]["pilot"]["name"] == "Etienne M. Pilot"

        # A friend's flight with an actual in-block time is completed here too, even
        # though local deboarding tracking is not shared: it leaves the phone live map.
        fake.tables["flights"]["22222222-2222-2222-2222-222222222222"].update({
            "actual_out_utc": "2027-06-15T05:05:00Z",
            "actual_off_utc": "2027-06-15T05:12:00Z",
            "actual_on_utc": "2027-06-15T05:40:00Z",
            "actual_in_utc": "2027-06-15T05:44:00Z",
            "track_status": "in_block",
            "updated_at": "2027-06-15T05:44:30Z",
        })
        later = client.get("/api/flights?at=2027-06-15T06:00:00Z&track=false").json()
        friend = next(f for f in later["flights"] if f["flight_number"] == "LX999")
        assert friend["status"] == "completed"
        assert friend["deboarding_required"] is False
        assert friend["track"]["in_utc"] == "2027-06-15T05:44:00Z"

        # Newer app versions sync the owner's GSX deboarding state through
        # simbrief_params_json (the shared flights table has no deboarding columns): while
        # the owner is still deboarding, the friend's flight stays LIVE at the stand; it
        # completes only when the owner finishes deboarding. (WK215P regression)
        remote_friend = fake.tables["flights"]["22222222-2222-2222-2222-222222222222"]
        remote_friend.update({
            "simbrief_params_json": json.dumps({"_deboarding_required": "1"}),
            "updated_at": "2027-06-15T05:50:00Z",
            "track_updated_at": "2027-06-15T05:50:00Z",
        })
        deboarding = client.get("/api/flights?at=2027-06-15T06:00:00Z&track=false").json()
        friend = next(f for f in deboarding["flights"] if f["flight_number"] == "LX999")
        assert friend["status"] == "live"
        assert friend["deboarding_required"] is True
        assert friend["deboarding_done_utc"] is None
        # The sync keys are split out and never kept in the local params copy.
        assert "_deboarding_required" not in (friend["simbrief_params"] or {})
        remote_friend.update({
            "simbrief_params_json": json.dumps({
                "_deboarding_required": "1",
                "_deboarding_done_utc": "2027-06-15T05:55:00Z",
            }),
            "updated_at": "2027-06-15T05:55:00Z",
            "track_updated_at": "2027-06-15T05:55:00Z",
        })
        finished = client.get("/api/flights?at=2027-06-15T06:00:00Z&track=false").json()
        friend = next(f for f in finished["flights"] if f["flight_number"] == "LX999")
        assert friend["status"] == "completed"
        assert friend["deboarding_required"] is True
        assert friend["deboarding_done_utc"] == "2027-06-15T05:55:00Z"

        # Our own GSX deboarding state is stamped into the pushed params.
        with session() as conn:
            conn.execute(
                "UPDATE flight SET deboarding_required = 1, track_updated_at = ?, updated_at = ? "
                "WHERE id = ?",
                ("2027-06-15T04:40:00Z", "2027-06-15T04:40:00Z", flight["id"]),
            )
            conn.commit()
        client.patch(f"/api/flights/{flight['id']}?at={AT}", json={"notes": "Shared edit"})
        own_remote = next(
            f for f in fake.tables["flights"].values() if f["id"] == flight["cloud_id"]
        )
        own_params = json.loads(own_remote["simbrief_params_json"])
        assert own_params["_deboarding_required"] == "1"
        assert "_deboarding_done_utc" not in own_params

        # Amending / deleting our flight pushes the change / removes it remotely.
        patched = client.patch(f"/api/flights/{flight['id']}?at={AT}", json={"notes": "Shared edit"})
        assert patched.status_code == 200, patched.text
        assert patched.json()["flight"]["notes"] == "Shared edit"
        assert next(
            f for f in fake.tables["flights"].values() if f["id"] == flight["cloud_id"]
        )["notes"] == "Shared edit"

        removed = client.delete(f"/api/flights/{flight['id']}?at={AT}")
        assert removed.status_code == 200
        assert flight["cloud_id"] not in fake.tables["flights"]
        assert "22222222-2222-2222-2222-222222222222" in fake.tables["flights"]

        # Audit display-name edit through Settings + logout / wrong password.
        saved = client.patch("/api/settings", json={"pilot_name": "Captain Test"})
        assert saved.status_code == 200
        assert fake.tables["profiles"][USER_ID]["display_name"] == "Captain Test"
        assert fake.metadata["display_name"] == "Captain Test"
        assert fake.metadata["full_name"] == "Etienne M. Pilot"  # profile full name is kept
        profile_meta = client.get("/api/meta").json()["profile"]
        assert profile_meta["display_name"] == "Captain Test"
        assert profile_meta["full_name"] == "Etienne M. Pilot"

        out = client.post("/api/auth/logout")
        assert out.json()["ok"] is True
        assert client.get("/api/auth/status").json()["authenticated"] is False

        wrong = client.post("/api/auth/login", json={"email": "pilot@test.ch", "password": "wrong-password"})
        assert wrong.status_code == 401
        # Simulate signing in on a fresh device: the local photo setting is gone, the
        # account metadata restores it on login.
        with session() as conn:
            conn.execute("DELETE FROM settings WHERE key = 'profile_photo'")
            conn.commit()
        good = client.post("/api/auth/login", json={"email": "pilot@test.ch", "password": "secret1"})
        assert good.status_code == 200
        login_user = good.json()["user"]
        assert login_user["photo"] == photo
        assert login_user["display_name"] == "Captain Test"
        assert login_user["full_name"] == "Etienne M. Pilot"
        assert login_user["date_of_birth"] == "1990-05-12"
        assert login_user["simbrief_user"] == "497098"
        relogged = client.get("/api/meta").json()["profile"]
        assert relogged["full_name"] == "Etienne M. Pilot" and relogged["date_of_birth"] == "1990-05-12"
        assert relogged["simbrief_user"] == "497098" and relogged["photo"] == photo
        # Removing the photo propagates through metadata and stays removed after re-login.
        removed = client.patch("/api/auth/profile", json={"photo": ""})
        assert removed.status_code == 200, removed.text
        assert removed.json()["profile"]["photo"] == ""
        assert fake.metadata["photo"] == ""
        client.post("/api/auth/logout")
        again = client.post("/api/auth/login", json={"email": "pilot@test.ch", "password": "secret1"})
        assert again.status_code == 200, again.text
        assert again.json()["user"]["photo"] == ""
        # Upgrade path: a device that already holds a local photo (account metadata has no
        # photo key yet) uploads it to the account on the next sign-in.
        fake.metadata.pop("photo", None)
        with session() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('profile_photo', ?)",
                (photo,),
            )
            conn.commit()
        client.post("/api/auth/logout")
        upgraded = client.post("/api/auth/login", json={"email": "pilot@test.ch", "password": "secret1"})
        assert upgraded.status_code == 200, upgraded.text
        assert fake.metadata["photo"] == photo
    # Session cleanup is handled by conftest; fake state is in-memory only.


def test_profile_photo_stored_on_edge_relay_not_supabase_metadata(monkeypatch):
    from app import config
    from app.services import cloud as cloud_service

    fake = FakeSupabase()
    monkeypatch.setattr(config, "SUPABASE_URL", "https://swiss-dispatch-relay.swissdispatch.workers.dev")
    monkeypatch.setattr(config, "SUPABASE_ANON_KEY", "anon-key")
    monkeypatch.setattr(config, "SUPABASE_SERVICE_ROLE_KEY", "service-key")
    monkeypatch.setattr(cloud_service, "_request", fake.request)
    monkeypatch.setattr(cloud_service, "rest", fake.rest)
    photo = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="

    with TestClient(app) as client:
        up = client.post("/api/auth/signup", json={
            "email": "pilot@test.ch", "password": "secret1",
            "full_name": "Etienne Muster", "date_of_birth": "1990-05-12",
        })
        assert up.status_code == 200, up.text
        patched = client.patch("/api/auth/profile", json={"photo": photo})
        assert patched.status_code == 200, patched.text
        assert patched.json()["profile"]["photo"] == photo
        # Stored in the edge avatar store; zero photo bytes in Supabase metadata.
        assert fake.avatars.get(USER_ID) == photo
        assert not fake.metadata.get("photo")

        # Fresh device sign-in restores the photo from the edge store.
        with session() as conn:
            conn.execute("DELETE FROM settings WHERE key = 'profile_photo'")
            conn.commit()
        client.post("/api/auth/logout")
        login = client.post("/api/auth/login", json={"email": "pilot@test.ch", "password": "secret1"})
        assert login.status_code == 200, login.text
        assert login.json()["user"]["photo"] == photo

        # Legacy photo still in Supabase metadata is migrated once to the edge store and
        # removed from the account metadata.
        fake.avatars.clear()
        fake.metadata["photo"] = photo
        with session() as conn:
            conn.execute("DELETE FROM settings WHERE key = 'profile_photo'")
            conn.commit()
        client.post("/api/auth/logout")
        migrated = client.post("/api/auth/login", json={"email": "pilot@test.ch", "password": "secret1"})
        assert migrated.status_code == 200, migrated.text
        assert migrated.json()["user"]["photo"] == photo
        assert fake.avatars.get(USER_ID) == photo
        assert fake.metadata.get("photo") == ""

        # Removing the photo clears the edge copy and keeps Supabase metadata empty.
        removed = client.patch("/api/auth/profile", json={"photo": ""})
        assert removed.status_code == 200, removed.text
        assert removed.json()["profile"]["photo"] == ""
        assert USER_ID not in fake.avatars
        assert fake.metadata.get("photo") == ""
