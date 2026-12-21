import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from app import config
from app import updater
from app.main import app
from app.version import app_version


def _release_files(exe_bytes: bytes, version: str, *, sha256: str | None = None, notes: str = "Test notes"):
    digest = hashlib.sha256(exe_bytes).hexdigest() if sha256 is None else sha256
    manifest = {
        "version": version,
        "tag": f"v{version}",
        "asset": "SWISS-Dispatch.exe",
        "sha256": digest,
        "size": len(exe_bytes),
        "notes": notes,
    }
    return {
        "/latest.json": json.dumps(manifest).encode("utf-8"),
        "/SWISS-Dispatch.exe": exe_bytes,
    }


class _FeedServer:
    """Tiny local stand-in for GitHub Releases 'latest/download'."""

    def __init__(self, files: dict[str, bytes]):
        self.files = files
        self.requests: list[str] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                owner.requests.append(self.path)
                body = owner.files.get(self.path)
                if body is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):  # silence test output
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def update_env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RUNTIME_DIR", tmp_path / "runtime")
    monkeypatch.setenv("DISPATCH_UPDATE_REPO", "")
    updater.clear_pending()
    with updater._lock:
        for key in ("checking", "downloading", "checked_at", "latest", "available", "notes", "error"):
            updater._state[key] = None if key in ("checked_at", "latest", "error") else False
    yield tmp_path
    updater.clear_pending()


def test_version_compare_handles_v_prefix_and_segments():
    assert updater.is_newer("0.3.0", "0.2.0") is True
    assert updater.is_newer("v0.10.0", "0.9.9") is True
    assert updater.is_newer("0.2.1", "0.2.0") is True
    assert updater.is_newer("1.0", "0.9.9") is True
    assert updater.is_newer("0.2.0", "0.2.0") is False
    assert updater.is_newer("0.2.0", "0.2.0-rc1") is False
    assert updater.is_newer("0.2.0", "0.2.0.1") is False
    assert updater.is_newer("", "0.1.0") is False
    assert updater.is_newer("bogus", "0.1.0") is False


def test_unconfigured_build_reports_no_updates():
    assert updater.feed_base() == ""
    st = updater.status()
    assert st["configured"] is False and st["available"] is False and st["ready"] is False
    assert st["current"] == app_version()
    assert updater.check_for_update()["configured"] is False
    # A dev/source run cannot swap exes or restart from the web UI.
    with pytest.raises(updater.UpdateError):
        updater.install_and_restart()


def test_check_downloads_newer_release_verifies_and_marks_ready(update_env, monkeypatch):
    payload = b"MZ" + b"new-dispatch-exe-" * 256
    feed = _FeedServer(_release_files(payload, "9.9.9", notes="Big new release"))
    with feed:
        monkeypatch.setenv("DISPATCH_UPDATE_FEED", feed.base)
        st = updater.status()
        assert st["configured"] is True
        assert st["ready"] is False and st["available"] is False

        st = updater.status(refresh=True)
        assert st["error"] is None
        assert st["available"] is True and st["ready"] is True
        assert st["latest"] == "9.9.9" and st["version"] == "9.9.9"
        assert st["notes"] == "Big new release"
        assert st["current"] == app_version()
        assert "/latest.json" in feed.requests and "/SWISS-Dispatch.exe" in feed.requests

        # The exe landed in %RUNTIME%/updates with the exact bytes, and pending.json is valid.
        pending = updater.pending_update()
        assert pending is not None and pending["version"] == "9.9.9"
        downloaded = update_env / "runtime" / "updates" / "SWISS Dispatch 9.9.9.exe"
        assert downloaded.read_bytes() == payload
        assert pending["sha256"] == hashlib.sha256(payload).hexdigest()
        assert pending["size"] == len(payload)

        # A second check does not download the same version again.
        before = len(feed.requests)
        st2 = updater.check_for_update()
        assert st2["ready"] is True
        assert feed.requests.count("/SWISS-Dispatch.exe") == 1
        assert len(feed.requests) - before <= 1   # at most the latest.json re-read


def test_feed_newer_than_installed_but_not_current_does_not_download(update_env, monkeypatch):
    payload = b"MZ-old"
    with _FeedServer(_release_files(payload, "0.0.1")) as feed:
        monkeypatch.setenv("DISPATCH_UPDATE_FEED", feed.base)
        st = updater.status(refresh=True)
        assert st["available"] is False and st["ready"] is False
        assert st["latest"] == "0.0.1"
        assert updater.pending_update() is None
        assert "/SWISS-Dispatch.exe" not in feed.requests


def test_bad_checksum_is_rejected_and_nothing_is_left_ready(update_env, monkeypatch):
    payload = b"MZ" + b"corrupted-update" * 128
    files = _release_files(payload, "9.9.9", sha256="0" * 64)
    with _FeedServer(files) as feed:
        monkeypatch.setenv("DISPATCH_UPDATE_FEED", feed.base)
        st = updater.status(refresh=True)
        assert st["ready"] is False
        assert st["error"] and "checksum" in st["error"].lower()
        assert updater.pending_update() is None
        folder = update_env / "runtime" / "updates"
        assert not list(folder.glob("*.exe")) and not list(folder.glob("*.part"))


def test_wrong_size_is_rejected(update_env, monkeypatch):
    payload = b"MZ" + b"x" * 500
    files = _release_files(payload, "9.9.9")
    manifest = json.loads(files["/latest.json"])
    manifest["size"] = 10
    files["/latest.json"] = json.dumps(manifest).encode("utf-8")
    with _FeedServer(files) as feed:
        monkeypatch.setenv("DISPATCH_UPDATE_FEED", feed.base)
        st = updater.status(refresh=True)
        assert st["ready"] is False and "size" in (st["error"] or "").lower()


def test_pending_update_rejects_missing_or_truncated_file(update_env, monkeypatch):
    payload = b"MZ" + b"y" * 100
    with _FeedServer(_release_files(payload, "9.9.9")) as feed:
        monkeypatch.setenv("DISPATCH_UPDATE_FEED", feed.base)
        assert updater.status(refresh=True)["ready"] is True
    pending_file = update_env / "runtime" / "updates" / "SWISS Dispatch 9.9.9.exe"
    pending_file.write_bytes(b"short")     # truncated download on disk
    assert updater.pending_update() is None
    pending_file.unlink()
    assert updater.pending_update() is None


def test_apply_pending_update_swaps_exe_and_clears_pending(update_env, monkeypatch):
    payload = b"MZ" + b"z" * 200
    with _FeedServer(_release_files(payload, "9.9.9")) as feed:
        monkeypatch.setenv("DISPATCH_UPDATE_FEED", feed.base)
        assert updater.status(refresh=True)["ready"] is True
    exe = update_env / "app" / "SWISS Dispatch.exe"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(b"old-running-exe")

    assert updater.apply_pending_update(exe) is True
    assert exe.read_bytes() == payload
    old = exe.with_name(exe.name + ".old")
    assert old.read_bytes() == b"old-running-exe"
    assert updater.pending_update() is None

    # Nothing left to apply.
    assert updater.apply_pending_update(exe) is False


def test_apply_pending_update_never_downgrades(update_env, monkeypatch):
    # A pending file older than/equal to the running build is discarded, not installed.
    folder = update_env / "runtime" / "updates"
    folder.mkdir(parents=True, exist_ok=True)
    source = folder / "SWISS Dispatch 0.0.1.exe"
    source.write_bytes(b"older-build")
    (folder / "pending.json").write_text(json.dumps({
        "version": "0.0.1", "file": str(source), "size": source.stat().st_size,
    }), encoding="utf-8")
    exe = update_env / "SWISS Dispatch.exe"
    exe.write_bytes(b"current-build")
    assert updater.apply_pending_update(exe) is False
    assert exe.read_bytes() == b"current-build"
    assert updater.pending_update() is None


def _pending_release(update_env, version="9.9.9", payload=b"MZ" + b"n" * 200):
    folder = update_env / "runtime" / "updates"
    folder.mkdir(parents=True, exist_ok=True)
    source = folder / f"SWISS Dispatch {version}.exe"
    source.write_bytes(payload)
    (folder / "pending.json").write_text(json.dumps({
        "version": version, "file": str(source), "size": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(), "notes": "test",
    }), encoding="utf-8")
    return payload, source


def test_install_and_restart_swaps_in_process_and_launches_new_exe(update_env, monkeypatch):
    payload, _source = _pending_release(update_env)
    exe = update_env / "app" / "SWISS Dispatch.exe"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(b"old-running-exe")
    spawned = []
    timers = []

    def fake_popen(cmd, **kwargs):
        spawned.append((cmd, kwargs))
        return object()

    class FakeTimer:
        def __init__(self, delay, fn):
            timers.append((delay, fn))

        def start(self):
            pass

    monkeypatch.setattr(updater.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(updater.threading, "Timer", FakeTimer)
    monkeypatch.setattr(updater.sys, "argv", ["SWISS Dispatch.exe", "--no-browser", "--port", "8163"])

    result = updater.install_and_restart(exe_path=exe)
    assert result == {"ok": True, "restarting": True, "version": "9.9.9"}
    # The exe was swapped in place right away; the previous build is kept as .old.
    assert exe.read_bytes() == payload
    assert exe.with_name(exe.name + ".old").read_bytes() == b"old-running-exe"
    assert updater.pending_update() is None
    # The new exe (same path) is started detached with the launch args + --after-update once.
    assert len(spawned) == 1
    cmd, kwargs = spawned[0]
    assert cmd == [str(exe), "--no-browser", "--port", "8163", "--after-update"]
    assert kwargs["close_fds"] is True and kwargs["cwd"] == str(exe.parent)
    # PyInstaller bootloader markers must not leak into the restarted exe (it would reuse the
    # dying instance's _MEI extraction instead of unpacking its own).
    assert "_PYI_ARCHIVE_FILE" not in kwargs["env"] and "_MEIPASS2" not in kwargs["env"]
    monkeypatch.setenv("_PYI_ARCHIVE_FILE", r"C:\tmp\old.pyz")
    monkeypatch.setenv("_PYI_PARENT_PROCESS_LEVEL", "1")
    monkeypatch.setenv("DISPATCH_UPDATE_FEED", "http://example.test/feed")
    env = updater._clean_child_env()
    assert "_PYI_ARCHIVE_FILE" not in env and "_PYI_PARENT_PROCESS_LEVEL" not in env
    assert env.get("DISPATCH_UPDATE_FEED") == "http://example.test/feed"
    assert len(timers) == 1 and timers[0][0] == 0.7
    json.dumps(cmd)   # paths with spaces stay a single argv entry


def test_install_and_restart_errors(update_env, monkeypatch):
    # No pending download -> clean error, nothing started.
    exe = update_env / "SWISS Dispatch.exe"
    exe.write_bytes(b"current")
    with pytest.raises(updater.UpdateError) as exc:
        updater.install_and_restart(exe_path=exe)
    assert "No downloaded update" in str(exc.value)

    # Swap impossible (e.g. read-only folder): clean error and the pending stays for later.
    _payload, source = _pending_release(update_env)
    monkeypatch.setattr(updater, "swap_in_update", lambda a, b: False)
    with pytest.raises(updater.UpdateError) as exc:
        updater.install_and_restart(exe_path=exe)
    assert "Could not replace" in str(exc.value)
    assert exe.read_bytes() == b"current" and source.exists()
    assert updater.pending_update() is not None


def test_pending_for_the_running_or_older_version_is_not_offered(update_env, monkeypatch):
    folder = update_env / "runtime" / "updates"
    folder.mkdir(parents=True, exist_ok=True)
    current = app_version()
    for stale_version in (current, "0.0.1"):
        source = folder / f"SWISS Dispatch {stale_version}.exe"
        source.write_bytes(b"build-" + stale_version.encode())
        (folder / "pending.json").write_text(json.dumps({
            "version": stale_version, "file": str(source), "size": source.stat().st_size,
        }), encoding="utf-8")
        # Raw pending exists, but it is not an *active* update for this build.
        assert updater.pending_update() is not None
        assert updater.active_pending() is None
        st = updater.status()
        assert st["ready"] is False and st["available"] is False
        assert st["latest"] is None
    # A refresh with a feed on the same version clears the stale marker and downloads nothing.
    payload = b"MZ" + b"same-version" * 50
    with _FeedServer(_release_files(payload, current)) as feed:
        monkeypatch.setenv("DISPATCH_UPDATE_FEED", feed.base)
        st = updater.status(refresh=True)
        assert st["available"] is False and st["ready"] is False
        assert "/SWISS-Dispatch.exe" not in feed.requests
        assert updater.pending_update() is None


def test_api_update_endpoints(update_env, monkeypatch):
    monkeypatch.setenv("DISPATCH_UPDATE_FEED", "off")
    with TestClient(app) as client:
        health = client.get("/api/health").json()
        assert health["version"] == app_version()
        st = client.get("/api/update").json()
        assert st["current"] == app_version() and st["configured"] is False
        r = client.post("/api/update/apply")
        assert r.status_code == 400

    payload = b"MZ" + b"api-update" * 128
    with _FeedServer(_release_files(payload, "9.9.9", notes="API release")) as feed:
        monkeypatch.setenv("DISPATCH_UPDATE_FEED", feed.base)
        with TestClient(app) as client:
            st = client.get("/api/update?refresh=true").json()
            assert st["configured"] is True and st["ready"] is True
            assert st["version"] == "9.9.9" and st["notes"] == "API release"
            # pending exists; applying from the test client must refuse to spawn a swap of
            # the test process (not the packaged exe).
            called = {}
            monkeypatch.setattr(updater, "install_and_restart", lambda: called.setdefault("x", True) and {"ok": True, "restarting": True, "version": "9.9.9"})
            r = client.post("/api/update/apply")
            assert r.status_code == 200 and r.json()["restarting"] is True
            assert called.get("x") is True
