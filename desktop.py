"""Desktop launcher for SWISS Dispatch (used for the Windows .exe).

Shows a red SWISS loading splash with a plane flying in circles while the
local server starts, then opens Dispatch in its own native desktop window
(WebView2 via pywebview). No browser tab or address bar is involved. If the
native window cannot start it falls back to a chromeless Chrome/Edge app
window, and only as a last resort to the default browser.

Closing the app window stops the local server and exits. The console window
is only used for logs (it is minimized while the app window is open).
"""
from __future__ import annotations

import argparse
import gc
import json
import math
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser

SPLASH_W, SPLASH_H = 560, 420
SPLASH_MIN_MS = 2100
SPLASH_ALREADY_RUNNING_MS = 1000
SPLASH_TIMEOUT_MS = 45000

# Top-down airliner silhouette, nose at (0, -20), scaled/rotated at runtime.
PLANE_POINTS = (
    (0, -20), (3, -11), (3, -4), (17, 4), (17, 7.4), (3, 3.4), (3, 11),
    (8, 15), (8, 17.4), (0, 15), (-8, 17.4), (-8, 15), (-3, 11), (-3, 3.4),
    (-17, 7.4), (-17, 4), (-3, -4), (-3, -11),
)

SW_HIDE = 0
SW_SHOW = 5
SW_MINIMIZE = 6


def _is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def _log(message: str) -> None:
    """Append a small startup/runtime line to dispatch.log for remote troubleshooting."""
    try:
        from app.services import applog

        applog.log(message)
        return
    except Exception:  # noqa: BLE001
        pass
    try:
        base = os.getenv("LOCALAPPDATA") or os.path.expanduser("~")
        folder = os.path.join(base, "SWISSDispatch") if _is_frozen() else os.path.dirname(os.path.abspath(__file__))
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "dispatch.log")
        try:
            if os.path.isfile(path) and os.path.getsize(path) > 2 * 1024 * 1024:
                with open(path, "r", encoding="utf-8", errors="replace") as fh:
                    tail = fh.read()[-512 * 1024:]
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(tail)
        except Exception:  # noqa: BLE001
            pass
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
    except Exception:  # noqa: BLE001
        pass


def _ensure_standard_streams() -> None:
    """Windowed (no-console) builds have sys.stdout/stderr = None; give them a sink."""
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            try:
                setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
            except Exception:  # noqa: BLE001
                pass


def _configure_console() -> None:
    _ensure_standard_streams()
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:  # noqa: BLE001
                pass


def _own_console_window():
    """Return the console window handle only if it belongs to this exe alone.

    When double-clicked, the one-file bootloader and the app process share a
    fresh console (2 processes). If launched from cmd/PowerShell the shell is
    also attached, so we leave that console untouched.
    """
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetConsoleWindow.restype = wintypes.HWND
        kernel32.GetConsoleProcessList.argtypes = [ctypes.POINTER(wintypes.DWORD), wintypes.DWORD]
        kernel32.GetConsoleProcessList.restype = wintypes.DWORD
        hwnd = kernel32.GetConsoleWindow()
        if not hwnd:
            return None
        buffer = (wintypes.DWORD * 8)()
        count = int(kernel32.GetConsoleProcessList(buffer, 8))
        if 0 < count <= 2:
            return hwnd
    except Exception:  # noqa: BLE001
        return None
    return None


def _set_window(hwnd, command: int) -> None:
    if os.name != "nt" or not hwnd:
        return
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.ShowWindow(hwnd, int(command))
    except Exception:  # noqa: BLE001
        pass


def _port_available(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


def _dispatch_running(host: str, port: int) -> bool:
    """True when the preferred port is already serving this Dispatch app."""
    try:
        with urllib.request.urlopen(
            f"http://{host}:{port}/api/health", timeout=0.8
        ) as response:
            data = json.loads(response.read().decode("utf-8"))
        return isinstance(data, dict) and data.get("ok") is True and "tracker" in data
    except Exception:  # noqa: BLE001
        return False


def _find_port(host: str, preferred: int) -> int:
    for port in range(preferred, preferred + 50):
        if _port_available(host, port):
            return port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


# ---------- single instance guard ----------
# A named Windows mutex guarantees only ONE SWISS Dispatch launcher runs at a time
# (two instances used to mean two local servers writing the same database and two
# competing relay/cloud publishers). Launching it again brings the existing window
# to the front and exits immediately.

_INSTANCE_MUTEX_NAME = "Local\\SWISSDispatchDesktopSingleInstance"
_INSTANCE_LOCK_HANDLE: object | None = None
_NO_LOCK_SENTINEL = object()


def _acquire_instance_lock(wait_seconds: float = 0.0) -> object | None:
    """Return a lock handle when this process is the only instance, else None.

    ``wait_seconds`` lets the auto-update restart wait for the outgoing instance to
    exit and release the mutex; normal launches wait 0 s and exit at once.
    """
    global _INSTANCE_LOCK_HANDLE
    if os.name != "nt":
        _INSTANCE_LOCK_HANDLE = _NO_LOCK_SENTINEL
        return _INSTANCE_LOCK_HANDLE
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
    except Exception:  # noqa: BLE001
        _INSTANCE_LOCK_HANDLE = _NO_LOCK_SENTINEL
        return _INSTANCE_LOCK_HANDLE
    deadline = time.time() + max(0.0, float(wait_seconds or 0.0))
    while True:
        handle = kernel32.CreateMutexW(None, False, _INSTANCE_MUTEX_NAME)
        err = ctypes.get_last_error()
        if not handle:
            # Never block startup if the mutex itself cannot be created.
            _INSTANCE_LOCK_HANDLE = _NO_LOCK_SENTINEL
            return _INSTANCE_LOCK_HANDLE
        if err != 183:  # ERROR_ALREADY_EXISTS
            _INSTANCE_LOCK_HANDLE = handle
            return handle
        kernel32.CloseHandle(handle)
        if time.time() >= deadline:
            return None
        time.sleep(0.15)


def _release_instance_lock(handle: object | None = None) -> None:
    """Close this process's mutex handle (Windows also frees it when the process exits)."""
    global _INSTANCE_LOCK_HANDLE
    current = handle if handle is not None else _INSTANCE_LOCK_HANDLE
    _INSTANCE_LOCK_HANDLE = None
    if os.name != "nt" or current is None or current is _NO_LOCK_SENTINEL:
        return
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.CloseHandle(current)
    except Exception:  # noqa: BLE001
        pass


def _focus_existing_window() -> bool:
    """Bring the already-running SWISS Dispatch window (also from the tray) to the front."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows.argtypes = [EnumProc, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        found: list[int] = []

        def _visit(hwnd, _lparam):
            try:
                length = user32.GetWindowTextLengthW(hwnd)
                if length > 0:
                    buf = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buf, length + 1)
                    title = buf.value.strip()
                    if title == "SWISS Dispatch" or title.startswith("SWISS Dispatch "):
                        found.append(hwnd)
            except Exception:  # noqa: BLE001
                pass
            return True

        user32.EnumWindows(EnumProc(_visit), 0)
        if not found:
            return False
        hwnd = found[0]
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.ShowWindow(hwnd, SW_SHOW)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:  # noqa: BLE001
        return False


def _find_running_instance(host: str, preferred: int, span: int = 20) -> int:
    """Port of an already-running Dispatch server (also one started on a fallback port)."""
    for port in range(preferred, preferred + span):
        if _dispatch_running(host, port):
            return port
    return 0


def _window_icon() -> str | None:
    """Path to the SWISS cross icon for the native window (bundled or from the source tree)."""
    candidates = []
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        candidates.append(os.path.join(bundle, "assets", "dispatch.ico"))
    here = os.path.dirname(os.path.abspath(__file__))
    candidates.append(os.path.join(here, "assets", "dispatch.ico"))
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def _cleanup_webview_children() -> None:
    """Kill any WebView2 child processes tied to Dispatch's own profile after exit.

    Only processes whose command line contains %LOCALAPPDATA%\\SWISSDispatch\\webview are
    touched, so Windows Search / Widgets / other WebView2 apps are never affected.
    """
    if os.name != "nt":
        return
    profile = _storage_dir("webview")
    if not profile:
        return
    profile_esc = profile.replace("'", "''")
    script = (
        "Get-CimInstance Win32_Process -Filter \"Name='msedgewebview2.exe'\" | "
        f"Where-Object {{ $_.CommandLine -like '*{profile_esc}*' }} | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:  # noqa: BLE001
        pass


def _storage_dir(name: str) -> str:
    """Persistent profile folder for the app window (keeps localStorage: briefing notes, chat).

    Always lives in %LOCALAPPDATA%\\SWISSDispatch (both the exe and `python desktop.py`),
    never inside the source tree, so source runs and the exe share one window profile.
    """
    local = os.getenv("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    path = os.path.join(local, "SWISSDispatch", name)
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        return ""
    return path


class _TrayIcon:
    """Windows notification-area icon (pure ctypes) for minimize-to-tray.

    Clicking the tray icon restores Dispatch; right-click offers Open / Quit.
    """

    _CLASS_NAME = "SWISSDispatchTrayWindow"

    def __init__(self, title: str, icon_path: str | None, on_restore, on_quit) -> None:
        self.title = (title or "SWISS Dispatch")[:127]
        self.icon_path = icon_path
        self.on_restore = on_restore
        self.on_quit = on_quit
        self.ok = False
        self._hwnd = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._stop = False
        self._wndproc_ref = None
        self._nid = None
        self._nid_cls = None
        self._tray_msg = None
        self._taskbar_msg = None
        self._ctypes = None
        self._user32 = None
        self._shell32 = None

    def start(self) -> bool:
        if os.name != "nt":
            return False
        self._thread = threading.Thread(target=self._run, name="dispatch-tray", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.5)
        return bool(self.ok)

    def stop(self) -> None:
        if os.name != "nt" or not self._hwnd:
            return
        try:
            import ctypes
            from ctypes import wintypes as wt

            self._stop = True
            ctypes.windll.user32.PostMessageW(wt.HWND(self._hwnd), 0x0010, 0, 0)  # WM_CLOSE
        except Exception:  # noqa: BLE001
            pass
        if self._thread:
            self._thread.join(timeout=1.5)

    def _run(self) -> None:
        try:
            import ctypes
            from ctypes import wintypes as wt

            user32 = ctypes.WinDLL("user32", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            shell32 = ctypes.WinDLL("shell32", use_last_error=True)
            self._ctypes = ctypes
            self._user32 = user32
            self._shell32 = shell32

            LRESULT = ctypes.c_ssize_t
            WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

            class GUID(ctypes.Structure):
                _fields_ = [
                    ("Data1", wt.DWORD),
                    ("Data2", wt.WORD),
                    ("Data3", wt.WORD),
                    ("Data4", ctypes.c_ubyte * 8),
                ]

            class WNDCLASSEXW(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wt.UINT),
                    ("style", wt.UINT),
                    ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wt.HINSTANCE),
                    ("hIcon", wt.HICON),
                    ("hCursor", wt.HANDLE),
                    ("hbrBackground", wt.HBRUSH),
                    ("lpszMenuName", wt.LPCWSTR),
                    ("lpszClassName", wt.LPCWSTR),
                    ("hIconSm", wt.HICON),
                ]

            class NOTIFYICONDATAW(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wt.DWORD),
                    ("hWnd", wt.HWND),
                    ("uID", wt.UINT),
                    ("uFlags", wt.UINT),
                    ("uCallbackMessage", wt.UINT),
                    ("hIcon", wt.HICON),
                    ("szTip", wt.WCHAR * 128),
                    ("dwState", wt.DWORD),
                    ("dwStateMask", wt.DWORD),
                    ("szInfo", wt.WCHAR * 256),
                    ("uVersion", wt.UINT),
                    ("szInfoTitle", wt.WCHAR * 64),
                    ("dwInfoFlags", wt.DWORD),
                    ("guidItem", GUID),
                    ("hBalloonIcon", wt.HICON),
                ]

            user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
            user32.DefWindowProcW.restype = LRESULT
            user32.CreateWindowExW.argtypes = [
                wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
            ]
            user32.CreateWindowExW.restype = wt.HWND
            user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
            user32.RegisterClassExW.restype = wt.ATOM
            user32.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT]
            user32.LoadImageW.restype = wt.HANDLE
            user32.LoadIconW.argtypes = [wt.HINSTANCE, ctypes.c_void_p]
            user32.LoadIconW.restype = wt.HICON
            user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
            user32.GetMessageW.restype = ctypes.c_int
            user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
            user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
            user32.DispatchMessageW.restype = LRESULT
            user32.PostQuitMessage.argtypes = [ctypes.c_int]
            user32.DestroyWindow.argtypes = [wt.HWND]
            user32.CreatePopupMenu.restype = wt.HMENU
            user32.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
            user32.TrackPopupMenu.argtypes = [
                wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, wt.LPVOID,
            ]
            user32.TrackPopupMenu.restype = ctypes.c_int
            user32.DestroyMenu.argtypes = [wt.HMENU]
            user32.SetForegroundWindow.argtypes = [wt.HWND]
            user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
            kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
            kernel32.GetModuleHandleW.restype = wt.HMODULE
            shell32.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
            shell32.Shell_NotifyIconW.restype = wt.BOOL

            self._nid_cls = NOTIFYICONDATAW
            WM_APP = 0x8000
            WM_CLOSE = 0x0010
            WM_LBUTTONUP = 0x0202
            WM_LBUTTONDBLCLK = 0x0203
            WM_RBUTTONUP = 0x0205
            self._tray_msg = WM_APP + 17
            try:
                user32.RegisterWindowMessageW.argtypes = [wt.LPCWSTR]
                user32.RegisterWindowMessageW.restype = wt.UINT
                self._taskbar_msg = int(user32.RegisterWindowMessageW("TaskbarCreated"))
            except Exception:  # noqa: BLE001
                self._taskbar_msg = None

            hinst = kernel32.GetModuleHandleW(None)

            def wndproc(hwnd, msg, wparam, lparam):
                try:
                    if msg == self._tray_msg:
                        if lparam in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                            threading.Thread(target=self.on_restore, daemon=True).start()
                        elif lparam == WM_RBUTTONUP:
                            menu = user32.CreatePopupMenu()
                            user32.AppendMenuW(menu, 0x0000, 1, "Open SWISS Dispatch")
                            user32.AppendMenuW(menu, 0x0000, 2, "Quit SWISS Dispatch")
                            pt = wt.POINT()
                            user32.GetCursorPos(ctypes.byref(pt))
                            user32.SetForegroundWindow(hwnd)
                            cmd = user32.TrackPopupMenu(menu, 0x0100 | 0x0002, pt.x, pt.y, 0, hwnd, None)
                            user32.DestroyMenu(menu)
                            if cmd == 1:
                                threading.Thread(target=self.on_restore, daemon=True).start()
                            elif cmd == 2:
                                threading.Thread(target=self.on_quit, daemon=True).start()
                        return 0
                    if self._taskbar_msg and msg == self._taskbar_msg:
                        self._add_icon(hwnd, shell32)
                        return 0
                    if msg == WM_CLOSE:
                        self._delete_icon(shell32)
                        user32.DestroyWindow(hwnd)
                        return 0
                    if msg == 0x0002:  # WM_DESTROY
                        user32.PostQuitMessage(0)
                        return 0
                except Exception:  # noqa: BLE001
                    pass
                return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

            self._wndproc_ref = WNDPROC(wndproc)
            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.lpfnWndProc = self._wndproc_ref
            wc.hInstance = hinst
            wc.lpszClassName = self._CLASS_NAME
            user32.RegisterClassExW(ctypes.byref(wc))
            # HWND_MESSAGE = -3: hidden message-only window for tray callbacks.
            hwnd = user32.CreateWindowExW(0, self._CLASS_NAME, "SWISS Dispatch Tray", 0, 0, 0, 0, 0, wt.HWND(-3), None, hinst, None)
            if not hwnd:
                self._ready.set()
                return
            self._hwnd = int(hwnd)
            self.ok = self._add_icon(hwnd, shell32)
            self._ready.set()
            msg = wt.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception:  # noqa: BLE001
            self.ok = False
            self._ready.set()

    def _make_nid(self, hwnd):
        ctypes = self._ctypes
        user32 = self._user32
        hicon = None
        if self.icon_path and os.path.isfile(self.icon_path):
            hicon = user32.LoadImageW(None, self.icon_path, 1, 0, 0, 0x0010 | 0x0040)
        if not hicon:
            hicon = user32.LoadIconW(None, ctypes.c_void_p(32512))
        nid = self._nid_cls()
        nid.cbSize = ctypes.sizeof(self._nid_cls)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = 0x0001 | 0x0002 | 0x0004  # NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = self._tray_msg
        nid.hIcon = hicon
        nid.szTip = self.title
        self._nid = nid
        return nid

    def _add_icon(self, hwnd, shell32) -> bool:
        try:
            nid = self._make_nid(hwnd)
            return bool(shell32.Shell_NotifyIconW(0, self._ctypes.byref(nid)))  # NIM_ADD
        except Exception:  # noqa: BLE001
            return False

    def _delete_icon(self, shell32) -> None:
        try:
            if self._nid is not None:
                shell32.Shell_NotifyIconW(2, self._ctypes.byref(self._nid))  # NIM_DELETE
        except Exception:  # noqa: BLE001
            pass


class _DispatchApi:
    """Small JS bridge exposed as window.pywebview.api for window controls."""

    def __init__(self) -> None:
        # Keep the window reference private (underscore) so pywebview's JS-API
        # introspection does not recursively walk the whole Window/EventContainer graph.
        self._window = None
        self._icon = None
        self._tray: _TrayIcon | None = None
        self._state_cb = None
        self._force_close = False
        self._maximized = True
        self._fullscreen = False
        self._window_mode = "fullscreen"

    def _set_state(self, minimized: bool) -> None:
        try:
            if callable(self._state_cb):
                self._state_cb(minimized)
        except Exception:  # noqa: BLE001
            pass

    def _restore_from_tray(self) -> None:
        try:
            if self._window is not None:
                self._window.show()
                self._window.restore()
        except Exception:  # noqa: BLE001
            pass
        finally:
            self._set_state(False)

    def _quit_from_tray(self) -> None:
        self._force_close = True
        try:
            if self._window is not None:
                self._window.destroy()
        except Exception:  # noqa: BLE001
            pass

    def _ensure_tray(self) -> _TrayIcon | None:
        if os.name != "nt":
            return None
        if self._tray is not None:
            return self._tray
        tray = _TrayIcon("SWISS Dispatch", self._icon, self._restore_from_tray, self._quit_from_tray)
        if tray.start():
            self._tray = tray
            return tray
        return None

    def _stop_tray(self) -> None:
        if self._tray is not None:
            try:
                self._tray.stop()
            except Exception:  # noqa: BLE001
                pass
            self._tray = None

    def set_window_mode(self, mode: str = "fullscreen") -> bool:
        """Apply one of: fullscreen (maximized, taskbar visible), fullscreen_nobar
        (true fullscreen covering the taskbar, no title bar) or windowed."""
        try:
            if self._window is None:
                return False
            raw = str(mode or "").strip().lower()
            mode = (
                "windowed" if raw == "windowed"
                else "fullscreen_nobar" if raw in ("fullscreen_nobar", "fullscreen-no-bar")
                else "fullscreen"
            )
            want_fs = mode == "fullscreen_nobar"
            if want_fs != bool(self._fullscreen):
                self._window.toggle_fullscreen()
                self._fullscreen = want_fs
            if not want_fs:
                if mode == "fullscreen":
                    self._window.maximize()
                    self._maximized = True
                else:
                    self._window.restore()
                    self._maximized = False
            else:
                self._maximized = False
            self._window_mode = mode
            return True
        except Exception:  # noqa: BLE001
            return False

    def set_fullscreen(self, enabled: bool = True) -> bool:
        """Legacy two-mode entry point (maximized with taskbar vs windowed)."""
        return self.set_window_mode("fullscreen" if enabled else "windowed")

    def minimize(self) -> bool:
        """Minimize to the Windows notification area (like Steam's tray icon)."""
        try:
            if self._window is None:
                return False
            tray = self._ensure_tray()
            if tray is not None:
                self._window.hide()
                self._set_state(True)
                return True
            # Tray unavailable: fall back to a normal taskbar minimize.
            self._window.minimize()
            return True
        except Exception:  # noqa: BLE001
            return False


def _close_to_tray_setting() -> bool:
    """Read the user's app-close preference from the Dispatch settings table."""
    try:
        import sqlite3
        from app import config

        conn = sqlite3.connect(config.DB_PATH)
        try:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = 'app_close_behavior'"
            ).fetchone()
        finally:
            conn.close()
        return bool(row and str(row[0] or "").strip().lower() == "tray")
    except Exception:  # noqa: BLE001 - default to closing the app normally
        return False


def _window_mode_setting() -> str:
    """Read the desktop window preference: fullscreen (default), fullscreen_nobar or windowed."""
    try:
        import sqlite3
        from app import config

        conn = sqlite3.connect(config.DB_PATH)
        try:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = 'window_mode'"
            ).fetchone()
        finally:
            conn.close()
        value = str(row[0] or "").strip().lower() if row else ""
        if value == "windowed":
            return "windowed"
        if value in ("fullscreen_nobar", "fullscreen-no-bar"):
            return "fullscreen_nobar"
        return "fullscreen"
    except Exception:  # noqa: BLE001
        return "fullscreen"


_WEBVIEW_MEMORY_ARGS = (
    "--js-flags=--max-old-space-size=256",
    "--disable-background-networking",
    "--disable-component-update",
    "--disable-default-apps",
    "--disable-sync",
    "--disable-extensions",
    "--no-first-run",
    "--disable-features=Translate,MediaRouter,OptimizationHints,InterestFeedContentSuggestions",
    "--disable-gpu-shader-disk-cache",
    "--disk-cache-size=52428800",
    "--media-cache-size=16777216",
)


def _webview_browser_args() -> list[str]:
    # Hardware acceleration (GPU) stays permanently on.
    return list(_WEBVIEW_MEMORY_ARGS)


def _configure_webview_memory() -> None:
    """Keep the embedded WebView2 / Chromium footprint lean without changing the UI."""
    if os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "").strip():
        return
    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = " ".join(_webview_browser_args())


def _open_native_window(url: str, icon: str | None = None) -> bool:
    """Show Dispatch in its own native window (WebView2 / EdgeChromium via pywebview).

    Blocks until the window is closed; returns True when the native window was used.
    """
    _configure_webview_memory()
    try:
        import webview
    except Exception as exc:  # noqa: BLE001
        print(f"Native window unavailable ({exc}).", flush=True)
        return False
    try:
        api = _DispatchApi()
        window_mode = _window_mode_setting()
        fullscreen = window_mode == "fullscreen_nobar"
        maximized = window_mode == "fullscreen"
        api._window_mode = window_mode
        api._fullscreen = fullscreen
        api._maximized = maximized
        window = webview.create_window(
            "SWISS Dispatch",
            url,
            width=1440,
            height=920,
            min_size=(1000, 660),
            fullscreen=fullscreen,
            maximized=maximized,
            background_color="#f2f2f2",
            text_select=True,
            zoomable=True,
            js_api=api,
        )
        api._window = window
        api._icon = icon

        def push_window_state(minimized: bool) -> None:
            """Tell the UI it was minimised/restored so it can pause/resume timers and animations."""
            def run() -> None:
                try:
                    flag = "true" if minimized else "false"
                    window.evaluate_js(
                        "window.dispatchEvent(new CustomEvent('dispatch:window-state', "
                        f"{{ detail: {{ minimized: {flag} }} }}));"
                    )
                except Exception:  # noqa: BLE001
                    pass

            threading.Thread(target=run, name="dispatch-window-state", daemon=True).start()

        api._state_cb = push_window_state

        if window is not None and getattr(window, "events", None) is not None:
            window.events.minimized += lambda: push_window_state(True)
            window.events.restored += lambda: push_window_state(False)
            window.events.maximized += lambda: push_window_state(False)

            def on_closing():
                """Close completely, or hide to the tray, based on the app setting."""
                if not api._force_close and _close_to_tray_setting():
                    tray = api._ensure_tray()
                    if tray is not None:
                        try:
                            window.hide()
                        except Exception:  # noqa: BLE001
                            pass
                        api._set_state(True)
                        return False
                return True

            try:
                window.events.closing += on_closing
            except Exception:  # noqa: BLE001
                pass
        storage = _storage_dir("webview")
        try:
            webview.start(
                gui="edgechromium",
                private_mode=False,  # keep localStorage (briefing notes, UI preferences)
                storage_path=storage or None,
                icon=icon,
            )
        finally:
            api._stop_tray()
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"Native window failed ({exc}).", flush=True)
        return False


def _find_chromium_browser() -> str | None:
    """Locate Chrome/Edge for the chromeless --app= fallback window."""
    candidates = [os.getenv("DISPATCH_APP_BROWSER", "")]
    for base in (
        os.getenv("PROGRAMFILES", ""),
        os.getenv("PROGRAMFILES(X86)", ""),
        os.getenv("LOCALAPPDATA", ""),
    ):
        if base:
            candidates.extend([
                os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"),
                os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"),
            ])
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def _open_app_mode_window(url: str) -> bool:
    """Fallback: Chrome/Edge in --app mode (own window, no tabs, no address bar)."""
    exe = _find_chromium_browser()
    if not exe:
        return False
    profile = _storage_dir("app-window")
    args = [
        exe,
        f"--app={url}",
        "--window-size=1440,920",
        "--no-first-run",
        "--no-default-browser-check",
        *_webview_browser_args(),
    ]
    if profile:
        args.append(f"--user-data-dir={profile}")
    try:
        proc = subprocess.Popen(args)
    except Exception as exc:  # noqa: BLE001
        print(f"App-mode window failed ({exc}).", flush=True)
        return False
    try:
        proc.wait()
    except KeyboardInterrupt:
        pass
    return True


def _open_ui(url: str) -> str:
    """Open Dispatch: native window first, then app-mode window, then the default browser."""
    icon = _window_icon()
    if _open_native_window(url, icon):
        return "native"
    if _open_app_mode_window(url):
        return "app"
    try:
        webbrowser.open(url)
        return "browser"
    except Exception:  # noqa: BLE001
        return "none"


def _mix_color(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> str:
    return "#%02x%02x%02x" % tuple(
        max(0, min(255, round(a + (b - a) * t))) for a, b in zip(c1, c2)
    )


def run_splash(server, thread, state, *, minimum_ms: int = SPLASH_MIN_MS,
               timeout_ms: int = SPLASH_TIMEOUT_MS) -> bool | None:
    """Red SWISS loading screen with an orbiting plane.

    ``server`` may be None when Dispatch is already running; otherwise the
    splash stays up until ``server.started`` (and at least ``minimum_ms``).
    Returns True when ready, False on error/timeout, or None if Tk is unavailable.
    """
    try:
        import tkinter as tk
        from tkinter import font as tkfont
    except Exception:  # noqa: BLE001
        return None
    try:
        root = tk.Tk()
    except Exception:  # noqa: BLE001
        return None

    root.title("SWISS Dispatch")
    root.overrideredirect(True)
    try:
        root.attributes("-topmost", True)
        root.attributes("-alpha", 0.0)
    except Exception:  # noqa: BLE001
        pass
    screen_w = root.winfo_screenwidth()
    screen_h = root.winfo_screenheight()
    pos_x = max(0, (screen_w - SPLASH_W) // 2)
    pos_y = max(0, (screen_h - SPLASH_H) // 2 - 16)
    root.geometry(f"{SPLASH_W}x{SPLASH_H}+{pos_x}+{pos_y}")

    canvas = tk.Canvas(
        root, width=SPLASH_W, height=SPLASH_H, highlightthickness=0, bd=0, bg="#e30613"
    )
    canvas.pack(fill="both", expand=True)

    # --- SWISS red gradient background ---
    top_rgb, bottom_rgb = (227, 6, 19), (147, 4, 13)
    bg = tk.PhotoImage(width=SPLASH_W, height=SPLASH_H)
    row_colors: list[tuple[int, int, int]] = []
    for row in range(SPLASH_H):
        t = row / (SPLASH_H - 1)
        rgb = tuple(round(a + (b - a) * t) for a, b in zip(top_rgb, bottom_rgb))
        bg.put("#%02x%02x%02x" % rgb, to=(0, row, SPLASH_W, row + 1))
        row_colors.append(rgb)
    canvas.create_image(0, 0, image=bg, anchor="nw")
    canvas.image = bg  # keep a reference

    cx = SPLASH_W // 2
    orbit_cy = 264
    orbit_r = 48

    # Subtle concentric circles around the flight path.
    for radius, color in ((orbit_r + 32, "#d60a16"), (orbit_r + 84, "#ca0813"),
                          (orbit_r + 146, "#bd0610"), (orbit_r + 214, "#b2050f")):
        canvas.create_oval(
            cx - radius, orbit_cy - radius, cx + radius, orbit_cy + radius,
            outline=color, width=1,
        )

    families = set(tkfont.families(root))
    sans = next(
        (name for name in ("Helvetica Neue", "Arial", "Segoe UI", "Helvetica") if name in families),
        "Arial",
    )

    # --- SWISS wordmark + cross for the splash (white version of the tailfin mark) ---
    logo_font = tkfont.Font(root=root, family=sans, size=58, weight="bold")
    letters = "SWISS"
    spacing = 4
    widths = [logo_font.measure(ch) for ch in letters]
    total_w = sum(widths) + spacing * (len(letters) - 1)
    x = cx - total_w / 2
    word_top = 42
    for ch, width in zip(letters, widths):
        canvas.create_text(x, word_top, text=ch, font=logo_font, fill="#ffffff", anchor="nw")
        x += width + spacing

    cross_size, cross_arm = 40, 13
    cross_x, cross_y = cx + 72, 140
    canvas.create_rectangle(
        cross_x - cross_size / 2, cross_y - cross_arm / 2,
        cross_x + cross_size / 2, cross_y + cross_arm / 2,
        fill="#ffffff", outline="",
    )
    canvas.create_rectangle(
        cross_x - cross_arm / 2, cross_y - cross_size / 2,
        cross_x + cross_arm / 2, cross_y + cross_size / 2,
        fill="#ffffff", outline="",
    )

    # --- orbit ring, trail dots and plane ---
    canvas.create_oval(
        cx - orbit_r, orbit_cy - orbit_r, cx + orbit_r, orbit_cy + orbit_r,
        outline="#ff9ea3", width=1, dash=(2, 6),
    )
    orbit_bg = row_colors[min(SPLASH_H - 1, orbit_cy)]
    trail_count = 9
    trail_ids: list[int] = []
    for k in range(1, trail_count + 1):
        strength = max(0.0, 1.0 - k / (trail_count + 1.5)) ** 1.35
        color = _mix_color(orbit_bg, (255, 255, 255), strength)
        radius = 0.5 + 2.5 * strength
        trail_ids.append(
            canvas.create_oval(
                cx - radius, orbit_cy - radius, cx + radius, orbit_cy + radius,
                fill=color, outline="",
            )
        )
    plane_scale = 1.05

    def plane_coords(angle: float, offset_x: float = 0.0, offset_y: float = 0.0) -> list[float]:
        ox = cx + orbit_r * math.cos(angle)
        oy = orbit_cy + orbit_r * math.sin(angle)
        theta = angle + math.pi  # nose follows the clockwise orbit tangent
        cos_t, sin_t = math.cos(theta), math.sin(theta)
        coords: list[float] = []
        for px, py in PLANE_POINTS:
            sx, sy = px * plane_scale, py * plane_scale
            coords.extend((
                ox + sx * cos_t - sy * sin_t + offset_x,
                oy + sx * sin_t + sy * cos_t + offset_y,
            ))
        return coords

    zero = [0.0] * (len(PLANE_POINTS) * 2)
    shadow_id = canvas.create_polygon(zero, fill="#7d020a", outline="", joinstyle="round")
    plane_id = canvas.create_polygon(zero, fill="#ffffff", outline="#ffffff", width=1, joinstyle="round")

    def update_plane(angle: float) -> None:
        canvas.coords(plane_id, *plane_coords(angle))
        canvas.coords(shadow_id, *plane_coords(angle, 2.4, 3.0))
        for index, dot_id in enumerate(trail_ids, start=1):
            trail_angle = angle - index * 0.115
            tx = cx + orbit_r * math.cos(trail_angle)
            ty = orbit_cy + orbit_r * math.sin(trail_angle)
            radius = 0.45 + 2.5 * max(0.0, 1.0 - index / (trail_count + 1.5)) ** 1.35
            canvas.coords(dot_id, tx - radius, ty - radius, tx + radius, ty + radius)

    update_plane(0.0)

    # --- loading text ---
    label_font = tkfont.Font(root=root, family="Segoe UI" if "Segoe UI" in families else sans, size=11)
    label_x, label_y = cx, 364
    label_id = canvas.create_text(
        label_x, label_y, text="Starting SWISS Dispatch", font=label_font, fill="#ffe5e7"
    )
    sub_font = tkfont.Font(
        root=root, family="Segoe UI" if "Segoe UI" in families else sans, size=8, weight="bold"
    )

    def draw_spaced(text: str, y: float, font, gap: float, fill: str) -> None:
        widths = [font.measure(ch) for ch in text]
        total = sum(widths) + gap * max(0, len(text) - 1)
        tx = cx - total / 2
        for ch, width in zip(text, widths):
            canvas.create_text(tx, y, text=ch, font=font, fill=fill, anchor="nw")
            tx += width + gap

    draw_spaced("SWISS OPERATIONS CONTROL  ·  LSZH", 390, sub_font, 1.4, "#ffb9be")

    started = time.perf_counter()
    last_tick = started
    angle = -0.7
    alpha = 0.0
    fade_started: float | None = None
    result = {"done": False, "ok": False}

    def finish(ok: bool) -> None:
        if result["done"]:
            return
        result["ok"] = ok
        result["done"] = True
        try:
            root.quit()
        except Exception:  # noqa: BLE001
            pass

    def startup_failed() -> bool:
        if server is None:
            return False
        if state.get("error"):
            return True
        if not server.started and not thread.is_alive():
            state["error"] = state.get("error") or "The local server stopped unexpectedly."
            return True
        return False

    def tick() -> None:
        nonlocal last_tick, angle, alpha, fade_started
        now = time.perf_counter()
        dt = min(0.06, max(0.0, now - last_tick))
        last_tick = now
        if fade_started is None and alpha < 1.0:
            alpha = min(1.0, alpha + dt * 4.8)
            try:
                root.attributes("-alpha", alpha)
            except Exception:  # noqa: BLE001
                alpha = 1.0
        angle += dt * 2.55
        update_plane(angle)
        dots = "." * (1 + int(now * 2.8) % 3)
        canvas.itemconfigure(label_id, text=f"Starting SWISS Dispatch{dots}")

        if fade_started is None:
            if startup_failed():
                finish(False)
                return
            ready_now = True if server is None else bool(server.started)
            elapsed_ms = (now - started) * 1000.0
            if ready_now:
                state["ready"] = True
                if elapsed_ms >= minimum_ms:
                    fade_started = now
            elif elapsed_ms >= timeout_ms:
                state["error"] = "Timed out waiting for Dispatch to start."
                finish(False)
                return
        else:
            elapsed = (now - fade_started) * 1000.0
            if elapsed >= 240:
                finish(True)
                return
            try:
                root.attributes("-alpha", max(0.0, 1.0 - elapsed / 240.0))
            except Exception:  # noqa: BLE001
                pass
        root.after(16, tick)

    root.after(16, tick)
    try:
        root.mainloop()
    except KeyboardInterrupt:
        finish(False)
    # Clean up Tk strictly on the main thread. Otherwise Tcl/Tk objects
    # (PhotoImage / canvas callbacks) can be garbage-collected later on the
    # server thread, aborting the process with Tcl_AsyncDelete.
    try:
        canvas.delete("all")
        canvas.image = None
    except Exception:  # noqa: BLE001
        pass
    try:
        root.destroy()
    except Exception:  # noqa: BLE001
        pass
    tick = None  # type: ignore[assignment]
    bg = None  # type: ignore[assignment]
    canvas = None  # type: ignore[assignment]
    root = None  # type: ignore[assignment]
    gc.collect()
    return result["ok"]


def _start_server(app, host: str, port: int, state: dict):
    import uvicorn

    config = uvicorn.Config(app, host=host, port=port, log_level="warning", access_log=False)
    server = uvicorn.Server(config)

    def run() -> None:
        try:
            server.run()
        except BaseException as exc:  # noqa: BLE001
            if not isinstance(exc, SystemExit):
                state["error"] = f"{exc.__class__.__name__}: {exc}"
                _log(f"Server error: {state['error']}")

    thread = threading.Thread(target=run, name="dispatch-server", daemon=True)
    thread.start()
    return server, thread


def _wait_plain(server, thread, state: dict, timeout_ms: int = 60000) -> bool:
    deadline = time.time() + timeout_ms / 1000.0
    while True:
        if state.get("error"):
            return False
        if server.started:
            state["ready"] = True
            return True
        if not thread.is_alive():
            state["error"] = state.get("error") or "The local server stopped unexpectedly."
            return False
        if time.time() > deadline:
            state["error"] = "Timed out waiting for Dispatch to start."
            return False
        time.sleep(0.05)


def main(argv: list[str] | None = None) -> int:
    _configure_console()
    parser = argparse.ArgumentParser(description="SWISS Dispatch desktop launcher")
    parser.add_argument("--host", default=os.getenv("DISPATCH_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("DISPATCH_PORT", "8000")))
    parser.add_argument(
        "--no-browser", "--no-window", dest="no_browser", action="store_true",
        help="serve only (headless): do not open the app window",
    )
    parser.add_argument("--no-splash", action="store_true", help="skip the loading screen")
    parser.add_argument("--after-update", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--discord-bridge", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--bridge-port", type=int, default=0, help=argparse.SUPPRESS)
    parser.add_argument("--bridge-token", default="", help=argparse.SUPPRESS)
    parser.add_argument("--parent-pid", type=int, default=0, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args.discord_bridge:
        from app.services.discord_rpc import run_bridge

        return run_bridge(args.bridge_port, args.bridge_token, args.parent_pid)

    # Imported after arguments: config resolves the frozen data folder on import.
    from app import config
    from app import updater

    # Single instance: only one launcher/server may run at a time. The auto-update
    # restart (--after-update) waits for the outgoing instance to release the mutex.
    lock = _acquire_instance_lock(wait_seconds=20.0 if args.after_update else 0.0)
    if lock is None:
        focused = _focus_existing_window()
        print(
            "SWISS Dispatch is already running - "
            + ("switched to the existing window." if focused else "only one instance is allowed."),
            flush=True,
        )
        return 0

    host = args.host
    preferred = args.port

    # Auto-update: a downloaded update replaces this exe on launch, then the new version starts.
    updater.cleanup_old_exe()
    if not args.after_update and updater.apply_pending_update():
        print("Update installed - starting the new SWISS Dispatch...", flush=True)
        subprocess.Popen(
            [sys.executable, *(argv if argv is not None else sys.argv[1:]), "--after-update"],
            close_fds=True,
        )
        return 0
    if args.after_update:
        # The previous instance may still be shutting down after the swap: wait for its port.
        deadline = time.time() + 20.0
        while time.time() < deadline and not _port_available(host, preferred):
            time.sleep(0.2)

    running_port = _find_running_instance(host, preferred)
    if running_port:
        # An older build (without the mutex) is already serving. Never start a second
        # server/window: just bring the existing window forward and exit.
        url = f"http://{host}:{running_port}"
        focused = _focus_existing_window()
        print(
            f"SWISS Dispatch is already running at {url}"
            + (" - switched to the existing window." if focused else " - only one instance is allowed."),
            flush=True,
        )
        return 0

    if _port_available(host, preferred):
        port = preferred
    else:
        port = _find_port(host, preferred)
        print(f"Port {preferred} is busy; starting on {port} instead.", flush=True)

    from app.main import app

    url = f"http://{host}:{port}"
    print("", flush=True)
    print("  SWISS Dispatch", flush=True)
    print(f"  Web app : {url}", flush=True)
    print(f"  Data    : {config.RUNTIME_DIR}", flush=True)
    print(f"  Database: {config.DB_PATH}", flush=True)
    print("", flush=True)

    state: dict = {"ready": False, "error": None}
    server, thread = _start_server(app, host, port, state)

    console_hwnd = None
    splash_result: bool | None = None
    if not args.no_splash:
        console_hwnd = _own_console_window()
        if console_hwnd:
            _set_window(console_hwnd, SW_HIDE)
        splash_result = run_splash(server, thread, state)

    if splash_result is None:
        # No splash (disabled or Tk unavailable): wait for the server directly.
        if console_hwnd:
            _set_window(console_hwnd, SW_SHOW)
        _wait_plain(server, thread, state)

    if state.get("error") or not server.started:
        if console_hwnd:
            _set_window(console_hwnd, SW_SHOW)
        message = state.get("error") or "The local server did not start."
        print(f"\nSWISS Dispatch could not start: {message}", flush=True)
        try:
            server.should_exit = True
        except Exception:  # noqa: BLE001
            pass
        thread.join(timeout=3)
        _cleanup_webview_children()
        if _is_frozen() and sys.stdin is not None:
            try:
                input("Press Enter to close...")
            except Exception:  # noqa: BLE001
                pass
        return 1

    if console_hwnd:
        _set_window(console_hwnd, SW_MINIMIZE)

    _log(f"Server ready on {url} (pid {os.getpid()})")
    mode = "none"
    if args.no_browser:
        print("  Ready. Headless mode — press Ctrl+C to stop.", flush=True)
    else:
        print("  Ready. Close the SWISS Dispatch window to quit.", flush=True)
    print("", flush=True)

    try:
        if not args.no_browser:
            # Native desktop window (WebView2) — blocks until the window is closed.
            mode = _open_ui(url)
            _log(f"UI opened: {mode}")
        if args.no_browser or mode in ("browser", "none"):
            # Headless serving, or browser fallback where we cannot detect the tab closing:
            # keep the server up until Ctrl+C / the console is closed.
            while thread.is_alive():
                thread.join(timeout=0.5)
    except KeyboardInterrupt:
        print("\nStopping SWISS Dispatch...", flush=True)
    server.should_exit = True
    try:
        thread.join(timeout=8)
    except KeyboardInterrupt:
        pass
    # Make sure closing the window leaves no WebView2/renderer children behind.
    _cleanup_webview_children()
    return 0


if __name__ == "__main__":
    sys.exit(main())
