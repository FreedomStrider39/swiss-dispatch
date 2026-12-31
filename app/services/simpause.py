"""MSFS pause detection through SimConnect.

ElevateX / Volanta stop publishing a frozen aircraft while the simulator is paused.
Without knowing that the sim is paused, Dispatch thinks the tracker was lost and asks
the pilot to start ElevateX / Volanta. This tiny background probe keeps one SimConnect
session open (only while MSFS is running) and mirrors the real simulator pause state
into the ``sim_paused`` setting, so desktop and phone show "MSFS paused" instead of a
tracker-lost warning. Tracking resumes automatically when the sim is unpaused.

Everything degrades gracefully: no MSFS / no SimConnect helper = no paused flag, and the
existing phone "Pause MSFS" command still works.
"""
from __future__ import annotations

import os
import threading
import time

from ..db import row, session, set_setting
from . import applog

_state: dict = {"paused": False, "connected": False}
_stop: threading.Event | None = None
_thread: threading.Thread | None = None


def enabled() -> bool:
    value = os.getenv("DISPATCH_SIMCONNECT", "1").strip().lower()
    return value not in ("0", "off", "false", "no", "disabled")


def paused() -> bool:
    return bool(_state.get("paused"))


def connected() -> bool:
    return bool(_state.get("connected"))


def detected() -> bool:
    """True only while a live SimConnect session is attached to the simulator."""
    return bool(_state.get("connected"))


def _write_detected(value: bool) -> None:
    """Persist whether SimConnect is currently attached (so UIs can say NOT DETECTED)."""
    try:
        with session() as conn:
            current = row(conn, "SELECT value FROM settings WHERE key = 'sim_detected'")
            current_value = str(current["value"] if current and current["value"] is not None else "").strip()
            wanted = "1" if value else "0"
            if current_value != wanted:
                set_setting(conn, "sim_detected", wanted)
                conn.commit()
    except Exception as exc:  # noqa: BLE001 - pause probe must never crash the app
        applog.log(f"SimConnect detection state could not be saved: {exc}", "WARNING")


def _write_paused(value: bool) -> None:
    """Persist the real sim pause state (only on change)."""
    try:
        with session() as conn:
            current = row(conn, "SELECT value FROM settings WHERE key = 'sim_paused'")
            current_value = str(current["value"] if current and current["value"] is not None else "").strip()
            wanted = "1" if value else "0"
            if current_value != wanted:
                set_setting(conn, "sim_paused", wanted)
                conn.commit()
                applog.log(
                    "MSFS pause detected via SimConnect - showing SIM PAUSED"
                    if value
                    else "MSFS resumed via SimConnect - tracking active again",
                    "INFO",
                )
    except Exception as exc:  # noqa: BLE001 - pause probe must never crash the app
        applog.log(f"SimConnect pause state could not be saved: {exc}", "WARNING")


def _set_paused(value: bool) -> None:
    _state["paused"] = bool(value)
    _write_paused(bool(value))


def _probe_loop(stop: threading.Event) -> None:
    while not stop.is_set():
        probe = None
        try:
            from SimConnect import SimConnect

            class _PauseProbe(SimConnect):
                _pause_event_id = 9101

                def handle_id_event(self, event):  # noqa: N802 - SimConnect API name
                    try:
                        if int(event.uEventID) == self._pause_event_id:
                            # System event "Pause": dwData 1 = paused, 0 = running (also sent once on subscribe).
                            self._pause_state = int(event.dwData)
                            return
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        super().handle_id_event(event)
                    except Exception:  # noqa: BLE001
                        pass

            probe = _PauseProbe()
            probe._pause_state = None
            # "Pause" (not the package's "Paused"/"Unpaused") reports the actual pause state
            # and immediately sends the current state when subscribed.
            probe.dll.SubscribeToSystemEvent(probe.hSimConnect, probe._pause_event_id, b"Pause")
            _state["connected"] = True
            _write_detected(True)
            last_subscribe = time.monotonic()
            while not stop.is_set():
                if probe._pause_state is not None:
                    is_paused = probe._pause_state != 0
                    if is_paused != bool(_state.get("paused")) or _state.get("seen") is None:
                        _state["seen"] = True
                        _set_paused(is_paused)
                elif time.monotonic() - last_subscribe > 5.0:
                    # No initial state received yet: ask again (the subscription re-sends it).
                    try:
                        probe.dll.SubscribeToSystemEvent(probe.hSimConnect, probe._pause_event_id, b"Pause")
                    except Exception:  # noqa: BLE001
                        break
                    last_subscribe = time.monotonic()
                if stop.wait(0.4):
                    break
        except ConnectionError:
            # MSFS is not running / SimConnect not reachable: not paused.
            pass
        except Exception:  # noqa: BLE001
            pass
        finally:
            if _state.get("connected"):
                _write_detected(False)
            _state["connected"] = False
            if probe is not None:
                try:
                    probe.exit()
                except Exception:  # noqa: BLE001
                    pass
        if _state.get("paused"):
            _state["seen"] = True
            _set_paused(False)
        # SimConnect helper missing / MSFS closed: try again later, cheaply.
        try:
            from SimConnect import SimConnect  # noqa: F401
        except Exception:  # noqa: BLE001
            stop.wait(15.0)
            continue
        stop.wait(4.0)


def start_background() -> bool:
    global _stop, _thread
    if not enabled():
        return False
    if _thread is not None and _thread.is_alive():
        return False
    # A new launch starts with no SimConnect session attached. Never leave a stale
    # sim_paused=1 flag from a previous run (the UI would wrongly say SIM PAUSED).
    _state["paused"] = False
    _state["connected"] = False
    _state["seen"] = False
    _write_detected(False)
    _write_paused(False)
    stop = threading.Event()
    _stop = stop
    thread = threading.Thread(target=_probe_loop, args=(stop,), name="simconnect-pause", daemon=True)
    _thread = thread
    thread.start()
    return True


def stop_background() -> None:
    global _stop, _thread
    stop = _stop
    _stop = None
    _thread = None
    if stop is not None:
        stop.set()
    if _state.get("connected"):
        _write_detected(False)
    _state["connected"] = False
    if _state.get("paused"):
        _state["paused"] = False
        _write_paused(False)


def set_paused_for_tests(value: bool) -> None:
    _state["paused"] = bool(value)
    _state["seen"] = True
