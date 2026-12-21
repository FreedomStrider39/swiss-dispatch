import asyncio
import base64
import hashlib
import json
import re
import socket
import struct
import threading
import time

from fastapi.testclient import TestClient

from app.main import app
from app.tracking import gsx as gsx_service

SERVICES = [
    {"id": "Boarding", "stateRaw": 5, "canTrigger": False, "operator": "Swissport International",
     "progressText": "Boarding passengers in 4m"},
    {"id": "Catering", "stateRaw": 5, "canTrigger": False, "operator": "Gate Gourmet", "progressText": ""},
    {"id": "Refueling", "stateRaw": 6, "canTrigger": True, "operator": "Swissport International",
     "progressText": "Refueling completed"},
    {"id": "GPU", "stateRaw": 1, "canTrigger": True, "operator": "", "progressText": ""},
    {"id": "OperateJetways", "stateRaw": 2, "canTrigger": False, "operator": "", "progressText": ""},
    {"id": "Cleaning", "stateRaw": 4, "canTrigger": False, "operator": "", "progressText": ""},
]


def _write_virtuali(tmp_path, *, remote_enabled=0, port=8744, log_text=""):
    (tmp_path / "CouatlAddons.ini").write_text(
        "[gsx]\nremote_server_enabled = %d\nremote_server_port = %d\n" % (remote_enabled, port),
        encoding="utf-8",
    )
    if log_text:
        (tmp_path / "Couatl.err").write_text(log_text, encoding="utf-8")
    (tmp_path / "GSX").mkdir(exist_ok=True)
    return tmp_path


def test_gsx_settings_and_couatl_log_fallback(tmp_path, monkeypatch):
    log_text = "\n".join([
        "[21:00:00.000] [Common] onSimStart",
        "[21:00:01.000] GSX SimStart",
        "[21:05:12.250] AssistanceServices.showMessage() Baggage loading in progress WHITE",
        "[21:06:30.500] AssistanceServices.showMessage() Boarding completed GREEN",
        "[21:07:00.000] GSX SimStop",
        "[21:07:00.100] Stopping Application...",
    ])
    _write_virtuali(tmp_path, remote_enabled=0, log_text=log_text)
    monkeypatch.setenv("DISPATCH_GSX_DIR", str(tmp_path))

    assert gsx_service.gsx_installed() is True
    assert gsx_service.read_settings() == {"remote_enabled": False, "port": 8744}
    log = gsx_service.read_couatl_log()
    assert log["sim_running"] is False
    assert log["last_message"] == "Boarding completed"
    assert log["last_message_time"] == "21:06:30.500"

    gsx_service.clear_cache()
    status = asyncio.run(gsx_service.get_gsx_status())
    assert status["installed"] is True and status["available"] is False
    assert status["source"] == "gsx-log" and status["running"] is False
    assert status["remote_enabled"] is False
    assert status["phase"] == "GSX not running"
    assert status["message"] == "Boarding completed"
    assert "Remote control server is off" in status["note"]

    # A session that started and has not stopped counts as running.
    (tmp_path / "Couatl.err").write_text(
        "[22:00:00.000] GSX SimStart\n[22:01:00.000] AssistanceServices.showMessage() Boarding requested WHITE\n",
        encoding="utf-8",
    )
    log = gsx_service.read_couatl_log()
    assert log["sim_running"] is True and log["last_message"] == "Boarding requested"
    gsx_service.clear_cache()
    status = asyncio.run(gsx_service.get_gsx_status())
    assert status["running"] is True and status["phase"] == "GSX running"
    assert status["detail"] == "Boarding requested"

    # Port override in the ini is honoured.
    (tmp_path / "CouatlAddons.ini").write_text(
        "[gsx]\nremote_server_enabled = 1\nremote_server_port = 8899\n", encoding="utf-8"
    )
    assert gsx_service.read_settings() == {"remote_enabled": True, "port": 8899}


def test_gsx_not_installed_is_reported_cleanly(tmp_path, monkeypatch):
    monkeypatch.setenv("DISPATCH_GSX_DIR", str(tmp_path / "missing"))
    gsx_service.clear_cache()
    status = asyncio.run(gsx_service.get_gsx_status())
    assert status["installed"] is False and status["available"] is False
    assert status["phase"] == "Not detected" and status["services"] == []


def test_gsx_normalize_snapshot_services_and_phase():
    status = gsx_service.normalize_snapshot(
        {"gsxRunning": True}, {"state": 5, "services": SERVICES}
    )
    assert status["running"] is True and status["phase"] == "Boarding"
    assert status["detail"] == "Boarding passengers in 4m"
    ids = [s["id"] for s in status["services"]]
    # GPU (callable) and OperateJetways (not available) are dropped; running services come first.
    assert "GPU" not in ids and "OperateJetways" not in ids
    assert ids[0] == "Boarding" and ids[1] == "Catering"
    assert ids[2] == "Cleaning" and ids[3] == "Refueling"
    boarding = status["services"][0]
    assert boarding["name"] == "Boarding" and boarding["state"] == "In progress" and boarding["active"] is True
    refuel = next(s for s in status["services"] if s["id"] == "Refueling")
    assert refuel["state"] == "Completed" and refuel["active"] is False

    # Pushback wins the headline when the tug is requested/running.
    push = gsx_service.normalize_snapshot({"gsxRunning": True}, {"state": 5, "services": [
        {"id": "Departure", "stateRaw": 5, "progressText": "Pushback in progress"},
        {"id": "Boarding", "stateRaw": 6, "progressText": "Boarding completed"},
    ]})
    assert push["phase"] == "Pushback" and push["detail"] == "Pushback in progress"

    # Nothing running -> "On stand" (or "Services completed" when only finished ones remain).
    idle = gsx_service.normalize_snapshot({"gsxRunning": True}, {"state": 1, "services": [
        {"id": "Boarding", "stateRaw": 1, "progressText": ""},
    ]})
    assert idle["phase"] == "On stand" and idle["services"] == []
    done = gsx_service.normalize_snapshot({"gsxRunning": True}, {"state": 1, "services": [
        {"id": "Boarding", "stateRaw": 6, "progressText": "Boarding completed"},
    ]})
    assert done["phase"] == "Services completed"


def test_gsx_normalize_real_state_text_status_html_and_service_words():
    # Shape sent by the real GSX Pro 4.1.2 API: stateText/statusHtml describe what GSX is
    # doing; services carry a word in `state` (available / requested / active / completed).
    state = {
        "state": 10,
        "stateText": "Our airplane is cruising",
        "aircraft": "Fenix A320",
        "statusHtml": (
            '<div class="status-line status-state">Our Fenix A320 is cruising</div>\n'
            '<div class="status-line">Swiss Air Transport Co. Ltd. (Swissair)</div>\n'
            '<div class="status-line">LSGG &rarr; LSZH &bull; SWR 2819</div>'
        ),
        "operators": {"handling": "Swissport International", "fuel": "Jetaviation"},
        "services": [
            {"id": "Deboarding", "displayName": "Deboard", "state": "available", "stateRaw": 1,
             "stateText": "Deboarding service can be requested", "progressText": ""},
            {"id": "Boarding", "displayName": "Board", "state": "available", "stateRaw": 1,
             "stateText": "Boarding service can be requested", "progressText": ""},
        ],
    }
    status = gsx_service.normalize_snapshot({"gsxRunning": True}, state)
    assert status["running"] is True
    # GSX's "Our airplane is cruising" is shown with Dispatch's own wording.
    assert status["phase"] == "Airborne" and status["detail"] == "Aircraft airborne"
    assert status["services"] == []  # only "available" services -> nothing in play
    assert status["lines"] == [
        "Aircraft airborne",
        "Swiss Air Transport Co. Ltd. (Swissair)",
        "LSGG \u2192 LSZH \u2022 SWR 2819",
    ]
    assert status["state_text"] == "Aircraft airborne"
    # "Our airplane is in flight" is the same phase.
    for text in ("Our airplane is in flight", "Our airplane is flying", "Our Fenix A320 is cruising"):
        st = gsx_service.normalize_snapshot({"gsxRunning": True}, {"stateText": text, "services": []})
        assert st["phase"] == "Airborne" and st["detail"] == "Aircraft airborne"
    # Other GSX sentences are kept as GSX wrote them.
    assert gsx_service._friendly_state_text("Our airplane is at the gate") == "Our airplane is at the gate"
    assert status["operators"] == {"handling": "Swissport International", "fuel": "Jetaviation"}

    # At the gate with services available only -> "On stand" (no more guessing from empty data).
    gate = gsx_service.normalize_snapshot({"gsxRunning": True}, {
        "stateText": "Our airplane is at the gate", "aircraft": "Fenix A320",
        "services": [{"id": "Boarding", "state": "available", "stateRaw": 1}],
    })
    assert gate["phase"] == "On stand" and gate["detail"] == "Our airplane is at the gate"

    # Boarding/refuelling running -> service drives the headline, state text stays as detail.
    active = gsx_service.normalize_snapshot({"gsxRunning": True}, {
        "stateText": "Our airplane is at the gate", "aircraft": "Fenix A320",
        "services": [
            {"id": "Boarding", "displayName": "Board", "state": "active", "stateRaw": 5,
             "stateText": "Boarding in progress", "progressText": "Boarding passengers in 4m",
             "operator": "Swissport International"},
            {"id": "Refueling", "displayName": "Refuel", "state": "requested", "stateRaw": 4,
             "stateText": "Refueling requested", "progressText": "", "operator": "Jetaviation"},
            {"id": "Catering", "state": "completed", "stateRaw": 6, "progressText": "Catering completed"},
            {"id": "GPU", "state": "available", "stateRaw": 1},
        ],
    })
    assert active["phase"] == "Boarding" and active["detail"] == "Boarding passengers in 4m"
    assert [(s["name"], s["state"], s["active"]) for s in active["services"]] == [
        ("Board", "In progress", True),
        ("Refuel", "Requested", True),
        ("Catering", "Completed", False),
    ]
    assert active["services"][0]["state_text"] == "Boarding in progress"
    assert active["services"][0]["operator"] == "Swissport International"


def _recv_exact(conn, n):
    data = b""
    while len(data) < n:
        chunk = conn.recv(n - len(data))
        if not chunk:
            raise ConnectionError("closed")
        data += chunk
    return data


def _ws_send(conn, obj):
    data = json.dumps(obj).encode("utf-8")
    header = bytearray([0x81])
    n = len(data)
    if n < 126:
        header.append(n)
    elif n < 65536:
        header.append(126)
        header += struct.pack(">H", n)
    else:
        header.append(127)
        header += struct.pack(">Q", n)
    conn.sendall(bytes(header) + data)


def _ws_recv(conn):
    first, second = _recv_exact(conn, 2)
    length = second & 0x7F
    if length == 126:
        length = struct.unpack(">H", _recv_exact(conn, 2))[0]
    elif length == 127:
        length = struct.unpack(">Q", _recv_exact(conn, 8))[0]
    mask = _recv_exact(conn, 4) if (second & 0x80) else None
    payload = _recv_exact(conn, length)
    if mask:
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return json.loads(payload.decode("utf-8"))


def _fake_gsx_server(listener, received):
    """Mimics GSX Pro 4.1.2: hello + small snapshot, full state on state.get, then patches."""
    try:
        conn, _ = listener.accept()
        conn.settimeout(5.0)
        request = b""
        while b"\r\n\r\n" not in request:
            request += conn.recv(4096)
        key = re.search(rb"Sec-WebSocket-Key:\s*(\S+)", request, re.I).group(1).decode("ascii")
        accept = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        conn.sendall((
            "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
        ).encode("ascii"))
        _ws_send(conn, {"v": 1, "type": "hello", "ts": 1, "protocol": 1, "engine": "couatl",
                        "sim": "MSFS", "gsxRunning": True, "authRequired": False,
                        "capabilities": ["state", "services"]})
        received.append(_ws_recv(conn))  # subscribe
        _ws_send(conn, {"v": 1, "type": "result", "ts": 1, "ok": True, "id": "subscribe"})
        _ws_send(conn, {"v": 1, "type": "snapshot", "ts": 1, "menuShown": False,
                        "menu": {"title": "", "entries": []}, "message": {"text": "", "visible": False}})
        command = _ws_recv(conn)         # state.get command
        received.append(command)
        _ws_send(conn, {"v": 1, "type": "result", "ts": 2, "ok": True, "id": command.get("id")})
        _ws_send(conn, {
            "v": 1, "type": "snapshot", "ts": 2,
            "state": 5, "stateText": "Our airplane is cruising", "aircraft": "Fenix A320",
            "statusHtml": '<div class="status-line status-state">Our Fenix A320 is cruising</div>',
            "services": [
                {"id": "Boarding", "displayName": "Board", "state": "available", "stateRaw": 1,
                 "stateText": "Boarding service can be requested", "progressText": "", "canTrigger": True},
            ],
        })
        # Follow-up patches: the aircraft reaches the gate and deboarding starts.
        _ws_send(conn, {"v": 1, "type": "patch", "ts": 3, "path": "/stateText",
                        "value": "Our airplane is at the gate"})
        _ws_send(conn, {"v": 1, "type": "patch", "ts": 3, "path": "/services", "value": [
            {"id": "Boarding", "displayName": "Board", "state": "available", "stateRaw": 1,
             "stateText": "Boarding service can be requested", "progressText": "", "canTrigger": True},
            {"id": "Refueling", "displayName": "Refuel", "state": "active", "stateRaw": 5,
             "stateText": "Refueling in progress", "progressText": "Refueling 40%", "operator": "Jetaviation"},
        ]})
        try:
            conn.recv(1024)
        except Exception:
            pass
        conn.close()
    except Exception:
        pass


def test_gsx_remote_api_websocket_state_stream(tmp_path, monkeypatch):
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    received = []
    thread = threading.Thread(target=_fake_gsx_server, args=(listener, received), daemon=True)
    thread.start()
    try:
        _write_virtuali(tmp_path, remote_enabled=1, port=port)
        monkeypatch.setenv("DISPATCH_GSX_DIR", str(tmp_path))
        gsx_service.clear_cache()
        status = asyncio.run(gsx_service.get_gsx_status())
    finally:
        listener.close()

    assert status["installed"] is True and status["available"] is True
    assert status["source"] == "gsx-api" and status["running"] is True
    # Patches were applied on top of the state.get snapshot: refuelling is now running.
    assert status["phase"] == "Refueling"
    assert status["detail"] == "Refueling 40%"
    assert status["state_text"] == "Our airplane is at the gate"
    assert status["aircraft"] == "Fenix A320"
    assert status["services"] == [{
        "id": "Refueling", "name": "Refuel", "state": "In progress", "state_raw": 5, "active": True,
        "progress": "Refueling 40%", "state_text": "Refueling in progress",
        "status_text": "", "operator": "Jetaviation", "can_trigger": False,
    }]
    assert status["note"] is None
    assert received[0] == {"type": "subscribe", "id": "subscribe", "channels": ["state", "prompts", "toasts"]}
    assert received[1]["type"] == "command" and received[1]["verb"] == "state.get"

    # Cached for the next call (no second server connection is needed).
    again = asyncio.run(gsx_service.get_gsx_status())
    assert again["available"] is True and again["phase"] == "Refueling"


def test_gsx_api_endpoint(tmp_path, monkeypatch):
    monkeypatch.setenv("DISPATCH_GSX_DIR", str(tmp_path / "nothing-here"))
    gsx_service.clear_cache()
    with TestClient(app) as client:
        r = client.get("/api/gsx")
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["installed"] is False and data["available"] is False
        assert data["services"] == []


def test_gsx_api_endpoint(tmp_path, monkeypatch):
    monkeypatch.setenv("DISPATCH_GSX_DIR", str(tmp_path / "nothing-here"))
    gsx_service.clear_cache()
    with TestClient(app) as client:
        r = client.get("/api/gsx")
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["installed"] is False and data["available"] is False
        assert data["services"] == []


def test_gsx_pax_progress_uses_real_total_not_gsx_fraction():
    # Real GSX Pro 4.1.2 Deboarding service: progress/progressText say "76/76" while the
    # real cabin count is detail.pax = 76 of 173 (statusText "pax 76/173").
    state = {
        "state": 5,
        "stateText": "Our airplane is Parked",
        "aircraft": "Fenix A320",
        "simBrief": {"passengers": 173},
        "services": [
            {
                "id": "Deboarding", "displayName": "Deboard", "state": "performing", "stateRaw": 5,
                "stateText": "Deboarding service is being performed",
                "operator": "Swissport International",
                "detail": {"busPhase": "in position", "pax": {"done": 76, "total": 173}, "bagsPercent": 100},
                "statusText": "bus in position\npax 76/173\nfront hold 3/3 ULDs (idle)",
                "progress": {"current": 76, "total": 76, "unit": "pax"},
                "progressText": "76/76",
            },
        ],
    }
    status = gsx_service.normalize_snapshot({"gsxRunning": True}, state)
    assert status["phase"] == "Deboarding"
    assert status["detail"] == "76/173 pax"
    svc = status["services"][0]
    assert svc["name"] == "Deboard"
    assert svc["state"] == "In progress" and svc["active"] is True
    assert svc["progress"] == "76/173 pax"
    assert svc["status_text"].startswith("bus in position")

    # 0/173 while boarding starts, and statusText as fallback when detail.pax is absent.
    boarding = gsx_service.normalize_snapshot({"gsxRunning": True}, {"state": 5, "services": [
        {"id": "Boarding", "displayName": "Board", "state": "performing", "stateRaw": 5,
         "statusText": "pax 0/173\nrear hold 0/2 ULDs",
         "progress": {"current": 0, "total": 0, "unit": "pax"}, "progressText": "0/0"},
    ]})
    assert boarding["services"][0]["progress"] == "0/173 pax"
    assert boarding["detail"] == "0/173 pax"

    # A pax count that is only in progressText is kept; other services keep GSX's text.
    plain = gsx_service.normalize_snapshot({"gsxRunning": True}, {"state": 5, "services": [
        {"id": "Refueling", "displayName": "Refuel", "state": "performing", "stateRaw": 5,
         "progressText": "1200/3000 kg", "progress": {"current": 1200, "total": 3000, "unit": "kg"}},
        {"id": "Boarding", "displayName": "Board", "state": "performing", "stateRaw": 5,
         "progressText": "42/173"},
    ]})
    progress = {s["id"]: s["progress"] for s in plain["services"]}
    assert progress == {"Refueling": "1200/3000 kg", "Boarding": "42/173"}


def test_gsx_normalize_gate_and_airport():
    # Real GSX Pro 4.1.2 shape: parking label + airport + gate properties.
    status = gsx_service.normalize_snapshot(
        {"gsxRunning": True},
        {
            "state": 5,
            "stateText": "Our airplane is Parked",
            "airport": {"icao": "LSZH", "name": "Zurich", "country": "Switzerland"},
            "parking": "Dock A | Gate A 48",
            "gateProperties": ["Gate Medium", "jetway", "underground fuel"],
            "services": [],
        },
    )
    assert status["gate"] == "A48"
    assert status["gate_raw"] == "Dock A | Gate A 48"
    assert status["airport"]["icao"] == "LSZH"
    assert status["gate_properties"][:2] == ["Gate Medium", "jetway"]

    assert gsx_service.normalize_gate_name("Dock A | Gate A 48") == "A48"
    assert gsx_service.normalize_gate_name("Stand 24") == "24"
    assert gsx_service.normalize_gate_name("Gate B12") == "B12"
    assert gsx_service.normalize_gate_name("Gate C 6") == "C6"
    assert gsx_service.normalize_gate_name("") == ""

    # Parking missing from the snapshot: read it from the GSX status line.
    fallback = gsx_service.normalize_snapshot(
        {"gsxRunning": True},
        {
            "state": 5,
            "stateText": "Our airplane is Parked",
            "airport": {"icao": "LSGG", "name": "Geneva"},
            "statusHtml": (
                '<div class="status-line">LSGG - Geneva &bull; Switzerland &bull; Dock C | Gate C 6</div>'
            ),
            "services": [],
        },
    )
    assert fallback["gate"] == "C6"
    assert fallback["airport"]["icao"] == "LSGG"
