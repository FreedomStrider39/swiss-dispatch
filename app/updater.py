"""Auto-update for the packaged SWISS Dispatch.exe (GitHub Releases, or any static feed).

How it works
------------
* A release publishes two assets: the installer-less exe (``SWISS-Dispatch.exe``) and a tiny
  ``latest.json`` manifest (version, sha256, size, notes). The feed base URL is either
  ``DISPATCH_UPDATE_FEED`` (any URL serving ``latest.json`` + the exe beside it, e.g. a local
  test server or Supabase Storage) or, by default, the latest GitHub Release of the repository
  baked into the build:
  ``https://github.com/<owner>/<repo>/releases/latest/download``.
* A background thread checks the feed at startup and every few hours, downloads the new exe
  into ``%LOCALAPPDATA%/SWISSDispatch/updates`` and verifies its SHA-256 and size. Nothing is
  installed while Dispatch is running: the UI shows a "Restart to update" pill as soon as the
  download is ready.
* Restarting (or simply closing and reopening Dispatch) swaps the exe on disk: the old file is
  renamed to ``.old`` while it is still running, the downloaded exe is moved in its place and
  the new version starts. User data (database, .env, WebView2 profile) lives outside the exe
  and is never touched.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

from . import config
from .version import app_version, build_repo

DEFAULT_ASSET = "SWISS-Dispatch.exe"
CHECK_INTERVAL_SEC = int(os.getenv("DISPATCH_UPDATE_INTERVAL", str(6 * 3600)))
PENDING_NAME = "pending.json"

_state: dict = {
    "checking": False,
    "downloading": False,
    "checked_at": None,
    "latest": None,
    "available": False,
    "notes": "",
    "error": None,
}
_lock = threading.Lock()


class UpdateError(Exception):
    """A user-presentable update problem."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------- version helpers -------------------------------------------------------------

def parse_version(value) -> tuple[int, ...]:
    text = str(value or "").strip().lstrip("vV")
    main = re.split(r"[-+]", text, 1)[0]
    parts: list[int] = []
    for piece in main.split("."):
        try:
            parts.append(int(piece))
        except ValueError:
            break
    return tuple(parts)


def is_newer(candidate, current) -> bool:
    """True when version ``candidate`` is strictly newer than ``current``."""
    a, b = parse_version(candidate), parse_version(current)
    if not a:
        return False
    width = max(len(a), len(b))
    return a + (0,) * (width - len(a)) > b + (0,) * (width - len(b))


# ---------- feed ------------------------------------------------------------------------

def feed_base() -> str:
    """Base URL serving ``latest.json`` + the exe (empty when auto-update is not configured)."""
    explicit = os.getenv("DISPATCH_UPDATE_FEED", "").strip().rstrip("/")
    if explicit:
        return explicit if explicit.startswith(("http://", "https://")) else ""
    repo = (os.getenv("DISPATCH_UPDATE_REPO", "").strip().strip("/") or build_repo())
    if not repo:
        return ""
    return f"https://github.com/{repo}/releases/latest/download"


def updates_dir() -> Path:
    return Path(config.RUNTIME_DIR) / "updates"


def pending_path() -> Path:
    return updates_dir() / PENDING_NAME


def pending_update() -> dict | None:
    """The downloaded update waiting for a restart, if any (file verified to exist)."""
    path = pending_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("version") or not data.get("file"):
        return None
    file = Path(str(data["file"]))
    try:
        if not file.is_file():
            return None
        size = file.stat().st_size
    except OSError:
        return None
    expected = data.get("size")
    if expected not in (None, "") and int(expected) != size:
        return None
    data["file"] = str(file)
    return data


def active_pending() -> dict | None:
    """The pending download only counts while it is newer than the running build."""
    pending = pending_update()
    if pending and is_newer(pending.get("version"), app_version()):
        return pending
    return None


def clear_pending() -> None:
    try:
        pending_path().unlink()
    except OSError:
        pass


# ---------- check + download ------------------------------------------------------------

def fetch_latest(timeout: float = 10.0) -> dict:
    """Read ``latest.json`` from the feed. Raises UpdateError on any problem."""
    base = feed_base()
    if not base:
        raise UpdateError("Auto-update is not configured for this build.")
    url = f"{base}/latest.json"
    try:
        response = httpx.get(
            url, timeout=timeout, follow_redirects=True,
            headers={"Accept": "application/json", "Cache-Control": "no-cache"},
        )
    except httpx.HTTPError as exc:
        raise UpdateError(f"Update check failed: {exc}") from exc
    if response.status_code != 200:
        raise UpdateError(f"Update feed returned HTTP {response.status_code}")
    try:
        data = response.json()
    except ValueError as exc:
        raise UpdateError("Update feed is not valid JSON.") from exc
    if not isinstance(data, dict) or not str(data.get("version") or "").strip():
        raise UpdateError("Update feed has no version.")
    version = str(data.get("version") or "").strip().lstrip("vV")
    asset = str(data.get("asset") or DEFAULT_ASSET).strip()
    exe_url = str(data.get("url") or "").strip()
    if not exe_url.startswith(("http://", "https://")):
        exe_url = f"{base}/{asset}"
    size = data.get("size")
    try:
        size = int(size) if size not in (None, "") else None
    except (TypeError, ValueError):
        size = None
    return {
        "version": version,
        "notes": str(data.get("notes") or "").strip(),
        "sha256": str(data.get("sha256") or "").strip().lower(),
        "size": size,
        "exe_url": exe_url,
        "tag": str(data.get("tag") or "").strip(),
    }


def download_exe(info: dict) -> dict:
    """Download the new exe next to ``pending.json``; checksum + size are verified."""
    version = str(info.get("version") or "").strip()
    if not version:
        raise UpdateError("No update version to download.")
    folder = updates_dir()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"SWISS Dispatch {version}.exe"
    part = folder / f"SWISS Dispatch {version}.exe.part"
    digest = hashlib.sha256()
    try:
        with httpx.stream(
            "GET", info["exe_url"], follow_redirects=True,
            timeout=httpx.Timeout(20.0, read=120.0),
        ) as response:
            if response.status_code != 200:
                raise UpdateError(f"Update download returned HTTP {response.status_code}")
            with open(part, "wb") as fh:
                for chunk in response.iter_bytes(65536):
                    if chunk:
                        fh.write(chunk)
                        digest.update(chunk)
    except httpx.HTTPError as exc:
        part.unlink(missing_ok=True)
        raise UpdateError(f"Update download failed: {exc}") from exc
    except UpdateError:
        part.unlink(missing_ok=True)
        raise
    actual = digest.hexdigest().lower()
    expected = str(info.get("sha256") or "").strip().lower()
    if expected and actual != expected:
        part.unlink(missing_ok=True)
        raise UpdateError("The downloaded update failed its checksum check.")
    size = part.stat().st_size
    if info.get("size") and int(info["size"]) != size:
        part.unlink(missing_ok=True)
        raise UpdateError("The downloaded update has the wrong size.")
    os.replace(part, target)
    pending = {
        "version": version,
        "notes": str(info.get("notes") or ""),
        "file": str(target),
        "sha256": actual,
        "size": size,
        "downloaded_at": _utc_now(),
    }
    pending_path().write_text(json.dumps(pending, indent=2), encoding="utf-8")
    for old in folder.glob("SWISS Dispatch *.exe"):
        if old.name != target.name:
            try:
                old.unlink()
            except OSError:
                pass
    return pending


def check_for_update(download: bool = True) -> dict:
    """Check the feed; when a newer version exists download it in the background state."""
    base = feed_base()
    if not base:
        return status()
    stale = pending_update()
    if stale and not is_newer(stale.get("version"), app_version()):
        clear_pending()   # e.g. the download that installed this very build
    with _lock:
        if _state["checking"] or _state["downloading"]:
            return status()
        _state["checking"] = True
        _state["error"] = None
    try:
        info = fetch_latest()
        newer = is_newer(info["version"], app_version())
        with _lock:
            _state["checked_at"] = _utc_now()
            _state["latest"] = info["version"]
            _state["notes"] = info["notes"]
            _state["available"] = newer
        if newer and download:
            ready = active_pending()
            if ready and ready.get("version") == info["version"]:
                return status()
            with _lock:
                _state["downloading"] = True
            try:
                download_exe(info)
            finally:
                with _lock:
                    _state["downloading"] = False
    except UpdateError as exc:
        with _lock:
            _state["error"] = str(exc)
            _state["checked_at"] = _utc_now()
    except Exception as exc:  # noqa: BLE001 - never let the updater break the app
        with _lock:
            _state["error"] = f"Update check failed: {exc}"
            _state["checked_at"] = _utc_now()
    finally:
        with _lock:
            _state["checking"] = False
    return status()


def status(refresh: bool = False) -> dict:
    """Compact update state for the UI (``GET /api/update``)."""
    if refresh:
        return check_for_update(download=True)
    pending = active_pending()
    with _lock:
        st = dict(_state)
    current = app_version()
    latest = (pending or {}).get("version") or st.get("latest") or ""
    available = bool(pending) or bool(st.get("available"))
    return {
        "current": current,
        "configured": bool(feed_base()),
        "latest": latest or None,
        "available": available,
        "ready": bool(pending),
        "version": latest or None,
        "notes": (pending or {}).get("notes") or st.get("notes") or "",
        "downloading": bool(st.get("downloading")),
        "checking": bool(st.get("checking")),
        "checked_at": st.get("checked_at"),
        "error": st.get("error"),
    }


# ---------- install ---------------------------------------------------------------------

def cleanup_old_exe() -> None:
    """Best-effort removal of the previous exe left behind by an update swap."""
    if not getattr(sys, "frozen", False):
        return
    exe = Path(sys.executable)
    for leftover in exe.parent.glob(exe.name + ".old*"):
        try:
            leftover.unlink()
        except OSError:
            pass


def swap_in_update(exe_path: str | Path, source_path: str | Path) -> bool:
    """Replace ``exe_path`` with ``source_path`` even while ``exe_path`` is running.

    Windows allows renaming a running executable: the old file becomes ``<exe>.old`` and the
    downloaded one takes its place. Rolls back if the second move fails.
    """
    exe = Path(exe_path)
    source = Path(source_path)
    if not exe.is_file() or not source.is_file():
        return False
    old = exe.with_name(exe.name + ".old")
    try:
        if old.exists():
            old.unlink()
    except OSError:
        old = exe.with_name(f"{exe.name}.old{os.getpid()}")
    try:
        os.replace(exe, old)
    except OSError:
        return False
    try:
        os.replace(source, exe)
    except OSError:
        try:
            os.replace(old, exe)   # rollback
        except OSError:
            pass
        return False
    return True


def apply_pending_update(exe_path: str | Path | None = None) -> bool:
    """At startup: install a downloaded update in place. True means "start the new exe".

    A release build launches the freshly swapped exe with ``--after-update`` and exits. When
    the pending version is not newer than this build (already updated), it is only cleared.
    """
    if not getattr(sys, "frozen", False) and exe_path is None:
        return False
    pending = pending_update()
    if not pending:
        return False
    if not is_newer(pending["version"], app_version()):
        clear_pending()
        return False
    exe = Path(exe_path or sys.executable)
    if exe.suffix.lower() != ".exe":
        return False
    if not swap_in_update(exe, pending["file"]):
        return False
    clear_pending()
    return True


def _cmd_arg(value: str) -> str:
    text = str(value)
    if text and not any(ch in text for ch in ' \t"&|<>^'):
        return text
    return '"' + text.replace('"', '""') + '"'


def build_restart_script(
    exe_path: Path, source_path: Path, pid: int | None = None, args: list[str] | None = None
) -> str:
    """The tiny cmd script that swaps the exe after this process has exited and restarts it.

    A PyInstaller one-file exe runs as a bootloader parent + child process: after the child
    exits, the parent still holds the exe for a moment while it cleans up its temp folder, so
    the moves are retried for up to ~30 s until Windows lets go of the file. If the swap
    keeps failing, the existing exe is simply started again.
    """
    pid = pid or os.getpid()
    exe = exe_path.resolve()
    source = source_path.resolve()
    old = exe.with_name(exe.name + ".old")
    extra = " ".join(_cmd_arg(a) for a in (args or []) if a != "--after-update")
    launch = 'start "" "%EXE%" --after-update' + (f" {extra}" if extra else "")
    launch_plain = 'start "" "%EXE%"' + (f" {extra}" if extra else "")
    lines = [
        "@echo off",
        "setlocal",
        f'set "EXE={exe}"',
        f'set "NEW={source}"',
        f'set "OLD={old}"',
        "set tries=0",
        ":wait",
        f'tasklist /FI "PID eq {pid}" 2>nul | find "{pid}" >nul',
        "if not errorlevel 1 (",
        "  ping -n 2 127.0.0.1 >nul",
        "  goto wait",
        ")",
        "ping -n 2 127.0.0.1 >nul",
        ":retry",
        "set /a tries+=1",
        'if exist "%OLD%" del /f /q "%OLD%" >nul 2>&1',
        'move /y "%EXE%" "%OLD%" >nul 2>&1',
        'if exist "%OLD%" goto first_ok',
        "if %tries% GEQ 30 goto giveup",
        "ping -n 2 127.0.0.1 >nul",
        "goto retry",
        ":first_ok",
        'move /y "%NEW%" "%EXE%" >nul 2>&1',
        'if not exist "%NEW%" goto swapped',
        'if not exist "%EXE%" move /y "%OLD%" "%EXE%" >nul 2>&1',
        "if %tries% GEQ 30 goto giveup",
        "ping -n 2 127.0.0.1 >nul",
        "goto retry",
        ":swapped",
        launch,
        "ping -n 4 127.0.0.1 >nul",
        'del /f /q "%OLD%" >nul 2>&1',
        'del /f /q "%~f0" >nul 2>&1',
        "exit /b 0",
        ":giveup",
        'if exist "%OLD%" if not exist "%EXE%" move /y "%OLD%" "%EXE%" >nul 2>&1',
        f'if exist "%EXE%" {launch_plain}',
        'del /f /q "%~f0" >nul 2>&1',
        "exit /b 0",
        "",
    ]
    return "\n".join(lines)


def install_and_restart(exe_path: str | Path | None = None) -> dict:
    """Apply the downloaded update and restart Dispatch (packaged exe only)."""
    frozen = bool(getattr(sys, "frozen", False))
    if not frozen and exe_path is None:
        raise UpdateError("Auto-update restart is only available in the packaged SWISS Dispatch.exe.")
    pending = pending_update()
    if not pending:
        raise UpdateError("No downloaded update is ready yet.")
    if not is_newer(pending["version"], app_version()):
        clear_pending()
        raise UpdateError("This build is already up to date.")
    exe = Path(exe_path or sys.executable)
    if exe.suffix.lower() != ".exe" or not exe.is_file():
        raise UpdateError("Auto-update restart is only available in the packaged SWISS Dispatch.exe.")
    folder = updates_dir()
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / "apply_update.cmd"
    script.write_text(
        build_restart_script(exe, Path(pending["file"]), args=list(sys.argv[1:])),
        encoding="ascii", errors="replace",
    )
    creation = 0
    if os.name == "nt":
        creation = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(
        ["cmd.exe", "/c", str(script)],
        creationflags=creation,
        close_fds=True,
    )
    # The cmd helper has every path hard-coded: the pending marker can go now so the new
    # version starts clean. Give the HTTP response a moment to reach the UI, then stop this
    # instance; the helper waits for this PID to disappear before swapping the exe.
    clear_pending()
    threading.Timer(0.7, lambda: os._exit(0)).start()
    return {"ok": True, "restarting": True, "version": pending["version"]}


# ---------- background checks -----------------------------------------------------------

def start_background_checks(interval_sec: int | None = None) -> threading.Thread | None:
    """Daemon thread: check the feed shortly after launch, then every few hours."""
    if not feed_base():
        return None
    interval = CHECK_INTERVAL_SEC if interval_sec is None else max(60, int(interval_sec))

    def _loop() -> None:
        wait = 1.5
        while True:
            try:
                time.sleep(wait)
                check_for_update(download=True)
            except Exception:  # noqa: BLE001
                pass
            wait = float(interval)

    thread = threading.Thread(target=_loop, name="dispatch-updater", daemon=True)
    thread.start()
    return thread
