import os
from pathlib import Path


def test_desktop_single_instance_guard_wiring():
    src = Path("desktop.py").read_text(encoding="utf-8")
    # Windows named mutex + focus helper + multi-port running-instance scan exist.
    assert 'Local\\\\SWISSDispatchDesktopSingleInstance' in src or "Local\\\\\\\\SWISSDispatchDesktopSingleInstance" in src
    assert "kernel32.CreateMutexW" in src and "ERROR_ALREADY_EXISTS" in src
    assert "def _acquire_instance_lock(wait_seconds: float = 0.0)" in src
    assert "def _release_instance_lock(" in src
    assert "def _focus_existing_window()" in src
    assert "def _find_running_instance(host: str, preferred: int, span: int = 20)" in src
    main = src.split("def main(argv: list[str] | None = None) -> int:")[1]
    # The guard is taken BEFORE any update swap or server start, and waits for the outgoing
    # instance only on the auto-update restart.
    acquire = main.index("lock = _acquire_instance_lock(wait_seconds=20.0 if args.after_update else 0.0)")
    assert "if lock is None:" in main[acquire:acquire + 400]
    assert acquire < main.index("updater.apply_pending_update()")
    assert acquire < main.index("_start_server(")
    assert main.index("_find_running_instance(host, preferred)") < main.index("_start_server(")
    # A second launch must NOT open another UI window onto the existing server: it only
    # focuses the existing window and exits.
    already = main.split("if lock is None:")[1].split("host = args.host")[0]
    assert "_focus_existing_window()" in already and "return 0" in already
    running = main.split("running_port = _find_running_instance(host, preferred)")[1].split("if _port_available(host, preferred):")[0]
    assert "_focus_existing_window()" in running and "_open_ui(" not in running and "return 0" in running
    assert "The server of the first instance stays up" not in src


def test_single_instance_mutex_runtime_on_windows(monkeypatch):
    if os.name != "nt":
        return
    import time
    import desktop

    # Use a unique mutex name so the real running SWISS Dispatch (or a parallel test) does
    # not interfere with this runtime check.
    monkeypatch.setattr(desktop, "_INSTANCE_MUTEX_NAME", f"Local\\SWISSDispatchTest-{os.getpid()}-{time.time_ns()}")
    desktop._release_instance_lock()
    h1 = desktop._acquire_instance_lock(0.0)
    try:
        assert h1 is not None
        # A second acquire while the first is held must be refused (another instance).
        assert desktop._acquire_instance_lock(0.0) is None
        # A short wait still refuses while held.
        assert desktop._acquire_instance_lock(0.25) is None
    finally:
        desktop._release_instance_lock(h1)
    # Released -> a new instance can acquire.
    h2 = desktop._acquire_instance_lock(0.0)
    assert h2 is not None
    desktop._release_instance_lock(h2)
