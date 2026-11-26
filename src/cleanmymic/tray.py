"""Windows tray icon, context menu, global hotkey and single-instance guard, in plain ctypes (no extra dependencies).

One hidden window owns everything: the tray icon callback, the popup menu, `WM_HOTKEY` and a 1 s timer that refreshes the
tooltip/icon and runs the app's health check. All of it runs on the thread that calls `TrayUI.run()`.
"""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
from collections.abc import Callable
from ctypes import wintypes as wt

import numpy as np

from . import autostart, i18n
from .app import FilterApp
from .i18n import t
from .settings import app_dir

log = logging.getLogger("cleanmymic")

if sys.platform != "win32":  # pragma: no cover
    raise ImportError("the tray UI is Windows-only")

user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

WM_DESTROY, WM_TIMER, WM_HOTKEY, WM_APP, WM_NULL = 0x0002, 0x0113, 0x0312, 0x8000, 0x0000
WM_LBUTTONUP, WM_RBUTTONUP, WM_CONTEXTMENU = 0x0202, 0x0205, 0x007B
WM_TRAY = WM_APP + 1
WM_QUIT_REQUEST = WM_APP + 2
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 0x1, 0x2, 0x4, 0x10
MF_STRING, MF_CHECKED, MF_GRAYED, MF_POPUP, MF_SEPARATOR = 0x0, 0x8, 0x1, 0x10, 0x800
TPM_RETURNCMD, TPM_RIGHTBUTTON, TPM_NONOTIFY = 0x100, 0x2, 0x80
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
ERROR_ALREADY_EXISTS = 183


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR)]


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD), ("Data4", ctypes.c_ubyte * 8)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT), ("uFlags", wt.UINT),
                ("uCallbackMessage", wt.UINT), ("hIcon", wt.HICON), ("szTip", wt.WCHAR * 128),
                ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD), ("szInfo", wt.WCHAR * 256),
                ("uTimeoutOrVersion", wt.UINT), ("szInfoTitle", wt.WCHAR * 64), ("dwInfoFlags", wt.DWORD),
                ("guidItem", GUID), ("hBalloonIcon", wt.HICON)]


class ICONINFO(ctypes.Structure):
    _fields_ = [("fIcon", wt.BOOL), ("xHotspot", wt.DWORD), ("yHotspot", wt.DWORD),
                ("hbmMask", wt.HBITMAP), ("hbmColor", wt.HBITMAP)]


def _sig(fn, restype, *argtypes):
    fn.restype, fn.argtypes = restype, list(argtypes)


_sig(user32.RegisterClassW, wt.ATOM, ctypes.POINTER(WNDCLASSW))
_sig(user32.UnregisterClassW, wt.BOOL, wt.LPCWSTR, wt.HINSTANCE)
_sig(user32.CreateWindowExW, wt.HWND, wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
     ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID)
_sig(user32.DestroyWindow, wt.BOOL, wt.HWND)
_sig(user32.DefWindowProcW, LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_sig(user32.GetMessageW, wt.BOOL, ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT)
_sig(user32.TranslateMessage, wt.BOOL, ctypes.POINTER(wt.MSG))
_sig(user32.DispatchMessageW, LRESULT, ctypes.POINTER(wt.MSG))
_sig(user32.PostMessageW, wt.BOOL, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_sig(user32.PostQuitMessage, None, ctypes.c_int)
_sig(user32.RegisterWindowMessageW, wt.UINT, wt.LPCWSTR)
_sig(user32.CreatePopupMenu, wt.HMENU)
_sig(user32.DestroyMenu, wt.BOOL, wt.HMENU)
_sig(user32.AppendMenuW, wt.BOOL, wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR)
_sig(user32.TrackPopupMenu, wt.UINT, wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, wt.LPVOID)
_sig(user32.GetCursorPos, wt.BOOL, ctypes.POINTER(wt.POINT))
_sig(user32.SetForegroundWindow, wt.BOOL, wt.HWND)
_sig(user32.RegisterHotKey, wt.BOOL, wt.HWND, ctypes.c_int, wt.UINT, wt.UINT)
_sig(user32.UnregisterHotKey, wt.BOOL, wt.HWND, ctypes.c_int)
_sig(user32.SetTimer, ctypes.c_size_t, wt.HWND, ctypes.c_size_t, wt.UINT, wt.LPVOID)
_sig(user32.KillTimer, wt.BOOL, wt.HWND, ctypes.c_size_t)
_sig(user32.CreateIconIndirect, wt.HICON, ctypes.POINTER(ICONINFO))
_sig(user32.DestroyIcon, wt.BOOL, wt.HICON)
_sig(gdi32.CreateBitmap, wt.HBITMAP, ctypes.c_int, ctypes.c_int, wt.UINT, wt.UINT, wt.LPVOID)
_sig(gdi32.DeleteObject, wt.BOOL, wt.HGDIOBJ)
_sig(shell32.Shell_NotifyIconW, wt.BOOL, wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW))
_sig(kernel32.GetModuleHandleW, wt.HMODULE, wt.LPCWSTR)
_sig(kernel32.CreateMutexW, wt.HANDLE, wt.LPVOID, wt.BOOL, wt.LPCWSTR)
_sig(kernel32.CloseHandle, wt.BOOL, wt.HANDLE)

COLORS = {"on": (46, 160, 67), "off": (128, 128, 128), "error": (200, 50, 50), "idle": (70, 130, 200)}


def parse_hotkey(spec: str) -> tuple[int, int] | None:
    """'ctrl+alt+m' -> (modifiers, virtual key). Letters, digits and F1-F12 are supported."""
    if not spec:
        return None
    mods, vk = 0, 0
    for part in (p.strip().lower() for p in spec.split("+")):
        if part in ("ctrl", "control"):
            mods |= MOD_CONTROL
        elif part == "alt":
            mods |= MOD_ALT
        elif part == "shift":
            mods |= MOD_SHIFT
        elif part in ("win", "meta"):
            mods |= MOD_WIN
        elif len(part) == 1 and part.isalnum():
            vk = ord(part.upper())
        elif part.startswith("f") and part[1:].isdigit() and 1 <= int(part[1:]) <= 12:
            vk = 0x6F + int(part[1:])
        else:
            raise ValueError(f"unsupported key {part!r} in hotkey {spec!r}")
    if not vk or not mods:
        raise ValueError(f"hotkey {spec!r} needs at least one modifier and one key")
    return mods, vk


def make_icon(rgb: tuple[int, int, int]) -> int:
    """32x32 round icon with a white microphone glyph; returns an HICON (caller destroys it)."""
    n = 32
    yy, xx = np.mgrid[0:n, 0:n].astype(np.float32)
    cx = cy = (n - 1) / 2
    r2 = (xx - cx) ** 2 + (yy - cy) ** 2
    disk = r2 <= 15.2**2
    body = (np.abs(xx - cx) <= 3.6) & (yy >= 7) & (yy <= 17)
    body |= ((xx - cx) ** 2 + (yy - 7) ** 2) <= 3.6**2
    holder = (r2 >= 6.6**2) & (r2 <= 8.4**2) & (yy >= 15) & (np.abs(xx - cx) <= 8.4)
    stem = (np.abs(xx - cx) <= 1.0) & (yy >= 22.5) & (yy <= 25.5)
    base = (np.abs(xx - cx) <= 4.2) & (yy >= 25.5) & (yy <= 26.8)
    glyph = (body | holder | stem | base) & disk
    bgra = np.zeros((n, n, 4), dtype=np.uint8)
    for c, v in enumerate((rgb[2], rgb[1], rgb[0])):
        bgra[..., c] = np.where(disk, v, 0)
    bgra[glyph, 0:3] = 255
    bgra[..., 3] = np.where(disk, 255, 0)
    bits = np.ascontiguousarray(bgra).tobytes()
    buf = ctypes.create_string_buffer(bits, len(bits))
    color = gdi32.CreateBitmap(n, n, 1, 32, buf)
    mask = gdi32.CreateBitmap(n, n, 1, 1, None)
    info = ICONINFO(True, 0, 0, mask, color)
    hicon = user32.CreateIconIndirect(ctypes.byref(info))
    gdi32.DeleteObject(color)
    gdi32.DeleteObject(mask)
    return hicon


class SingleInstance:
    """Named mutex: a second copy of the app detects the first and exits."""

    def __init__(self, name: str = "Local\\CleanMyMic.SingleInstance") -> None:
        self.handle = kernel32.CreateMutexW(None, False, name)
        self.already_running = ctypes.get_last_error() == ERROR_ALREADY_EXISTS

    def release(self) -> None:
        if self.handle:
            kernel32.CloseHandle(self.handle)
            self.handle = None


class TrayUI:
    CLASS_NAME = "CleanMyMicTrayWindow"
    HOTKEY_ID = 1
    TIMER_ID = 1

    def __init__(self, app: FilterApp, show_icon: bool = True, on_tick: Callable[[FilterApp], None] | None = None) -> None:
        self.app = app
        self.show_icon = show_icon
        self.on_tick = on_tick
        self.hwnd = None
        self._icons: dict[str, int] = {}
        self._icon_added = False
        self._menu_actions: dict[int, Callable[[], None]] = {}
        self._wndproc = WNDPROC(self._proc)  # keep a reference: ctypes callbacks are garbage collected otherwise
        self._taskbar_msg = user32.RegisterWindowMessageW("TaskbarCreated")
        self.hotkey_registered = False
        self._warned = False
        self._shown_enrol_message = ""
        self._shown_model_message = ""
        from .record_dialog import (
            RecordDialog,  # imports this module's ctypes prototypes: not at the top
        )

        self._record_dialog = RecordDialog(app)
        self._last_state: tuple[str, str] = ("", "")

    # ---- window ------------------------------------------------------------------------------
    def _create_window(self) -> None:
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSW()
        wc.lpfnWndProc, wc.hInstance, wc.lpszClassName = self._wndproc, hinst, self.CLASS_NAME
        user32.RegisterClassW(ctypes.byref(wc))
        self.hwnd = user32.CreateWindowExW(0, self.CLASS_NAME, "CleanMyMic", 0, 0, 0, 0, 0, None, None, hinst, None)
        if not self.hwnd:
            raise OSError(ctypes.get_last_error(), "CreateWindowExW failed")

    def _nid(self, flags: int, tip: str = "", icon: int = 0) -> NOTIFYICONDATAW:
        nid = NOTIFYICONDATAW()
        nid.cbSize, nid.hWnd, nid.uID = ctypes.sizeof(NOTIFYICONDATAW), self.hwnd, 1
        nid.uFlags, nid.uCallbackMessage, nid.hIcon = flags, WM_TRAY, icon
        nid.szTip = tip[:127]
        return nid

    def _add_icon(self) -> None:
        if not self.show_icon:
            return
        icon = self._icons["off"]
        nid = self._nid(NIF_MESSAGE | NIF_ICON | NIF_TIP, "CleanMyMic", icon)
        self._icon_added = bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))
        if self._icon_added:
            log.info("tray icon added")
        else:
            log.warning("could not add the tray icon (error %s)", ctypes.get_last_error())

    def _update_icon(self, state: str, tip: str) -> None:
        if not (self.show_icon and self._icon_added):
            return
        nid = self._nid(NIF_ICON | NIF_TIP, tip, self._icons[state])
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def balloon(self, title: str, text: str) -> None:
        if not (self.show_icon and self._icon_added):
            return
        nid = self._nid(NIF_INFO)
        nid.szInfoTitle, nid.szInfo = title[:63], text[:255]
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    # ---- hotkey ------------------------------------------------------------------------------
    def _register_hotkey(self) -> None:
        try:
            parsed = parse_hotkey(self.app.s.hotkey)
        except ValueError as e:
            log.warning("hotkey ignored: %s", e)
            return
        if parsed is None:
            return
        mods, vk = parsed
        self.hotkey_registered = bool(user32.RegisterHotKey(self.hwnd, self.HOTKEY_ID, mods | MOD_NOREPEAT, vk))
        if not self.hotkey_registered:
            log.warning("could not register hotkey %r (already used by another program?)", self.app.s.hotkey)
            self.balloon("CleanMyMic", t("tray.hotkey_busy", hotkey=self.app.s.hotkey))

    # ---- status ------------------------------------------------------------------------------
    def refresh(self) -> None:
        if self.on_tick:
            self.on_tick(self.app)
        self.app.health_check()
        st = self.app.status()
        state = "idle" if st.idle and not st.error else (
            "error" if (st.error or not st.running) else ("on" if st.enabled else "off"))
        if self.app.enrol_progress is not None:
            tip = "CleanMyMic: " + t("tray.recording_tip", pct=f"{100 * self.app.enrol_progress:.0f}")
        else:
            tip = "CleanMyMic: " + st.summary() + (t("tray.tip_warning") if st.warnings else "")
        if st.warnings and not self._warned:
            self._warned = True
            log.warning(st.warnings[0])
            self.balloon("CleanMyMic", st.warnings[0])
        if self.app.enrol_message != self._shown_enrol_message and self.app.enrol_progress is None:
            self._shown_enrol_message = self.app.enrol_message
            if self._shown_enrol_message and self._shown_enrol_message != self._record_dialog.shown_message:
                self.balloon("CleanMyMic", self._shown_enrol_message)
        if self.app.model_message != self._shown_model_message and self.app.model_progress is None:
            self._shown_model_message = self.app.model_message
            if self._shown_model_message:
                self.balloon("CleanMyMic", self._shown_model_message)
        if (state, tip) != self._last_state:
            self._update_icon(state, tip)
            self._last_state = (state, tip)

    # ---- menu --------------------------------------------------------------------------------
    def _build_menu(self) -> int:
        app, actions = self.app, {}
        counter = [100]

        def add(menu: int, text: str, fn: Callable[[], None] | None, checked: bool = False, enabled: bool = True) -> None:
            counter[0] += 1
            flags = MF_STRING | (MF_CHECKED if checked else 0) | (0 if enabled else MF_GRAYED)
            user32.AppendMenuW(menu, flags, counter[0], text)
            if fn is not None and enabled:
                actions[counter[0]] = fn

        st = app.status()
        menu = user32.CreatePopupMenu()
        add(menu, t("menu.status", summary=st.summary())[:90], None, enabled=False)
        for w in st.warnings:
            add(menu, t("menu.warning", text=w)[:100], None, enabled=False)
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        # Order: what you choose most often first (microphone, noise, voices), then the test item, then the housekeeping
        # items (restart, settings folder, language) and Quit.
        mic_menu = user32.CreatePopupMenu()
        current = st.input.lower()
        choices = app.input_choices()
        for n in choices:
            add(mic_menu, n[:60], lambda n=n: app.set_input(n), checked=bool(current) and current in n.lower())
        if not choices:
            add(mic_menu, t("menu.no_mic"), None, enabled=False)
        user32.AppendMenuW(menu, MF_POPUP, mic_menu, t("menu.microphone"))
        add(menu, t("menu.noise"), app.toggle, checked=app.s.enabled)
        # Speaker gate: needs onnxruntime + the model; the voiceprint is recorded here and can be deleted here.
        if app.model_progress is not None:
            add(menu, t("menu.downloading", pct=f"{100 * app.model_progress:.0f}"), None, enabled=False)
        elif app.model_missing():
            add(menu, t("menu.download_model"), self._download_model)
        elif app.gate_unavailable_reason():
            add(menu, t("menu.gate_na"), None, enabled=False)
        else:
            recording = app.enrol_progress is not None
            add(menu, t("menu.gate"), self._toggle_gate, checked=app.s.gate and app.has_voiceprint(), enabled=not recording)
            add(menu, t("menu.recording", pct=f"{100 * (app.enrol_progress or 0):.0f}") if recording
                else (t("menu.record_again") if app.has_voiceprint() else t("menu.record")),
                self._record_voice)  # while recording this just brings the window forward
            if app.has_voiceprint() and not recording:
                add(menu, t("menu.delete_voiceprint"), app.delete_voiceprint)
        add(menu, t("menu.monitor"), lambda: app.set_monitor(not app.s.monitor), checked=bool(app.s.monitor))
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        if autostart.is_frozen():
            enabled = autostart.is_enabled()
            add(menu, t("menu.autostart"), lambda: autostart.set_enabled(not enabled), checked=enabled)
        add(menu, t("menu.restart"), app.restart)
        add(menu, t("menu.folder"), lambda: __import__("os").startfile(str(app_dir())))
        lang_menu = user32.CreatePopupMenu()
        add(lang_menu, t("menu.language_system"), lambda: app.set_language(""), checked=not app.s.language)
        for code, name in i18n.LANGUAGES.items():
            add(lang_menu, name, lambda code=code: app.set_language(code), checked=app.s.language == code)
        user32.AppendMenuW(menu, MF_POPUP, lang_menu, t("menu.language"))
        add(menu, t("menu.quit"), self.quit)
        self._menu_actions = actions
        self._submenus = (mic_menu, lang_menu)
        return menu

    def _download_model(self) -> None:
        """Ask first (it is a download from the internet), then fetch the model in the background."""
        from .models import HOST, SIZE_MB, model_dir

        def run() -> None:
            text = t("model.confirm", size=SIZE_MB, host=HOST, folder=model_dir())
            if user32.MessageBoxW(None, text, t("model.confirm_title"), 0x4 | 0x20) == 6:  # MB_YESNO | MB_ICONQUESTION, IDYES
                self.app.start_model_download()

        threading.Thread(target=run, name="cmm-model-dialog", daemon=True).start()

    def _record_voice(self) -> None:
        """Open the recording window (what to read, progress in percent, Cancel); closing it cancels the recording."""
        self._record_dialog.show()

    def _toggle_gate(self) -> None:
        if self.app.s.gate and self.app.has_voiceprint():
            self.app.set_gate(False)
        elif not self.app.has_voiceprint():
            self._record_voice()  # nothing to compare with yet
        else:
            self.app.set_gate(True)

    def show_menu(self) -> None:
        menu = self._build_menu()
        pt = wt.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(self.hwnd)  # required so the menu closes when the user clicks elsewhere
        cmd = user32.TrackPopupMenu(menu, TPM_RETURNCMD | TPM_RIGHTBUTTON | TPM_NONOTIFY, pt.x, pt.y, 0, self.hwnd, None)
        user32.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        user32.DestroyMenu(menu)
        for sub in self._submenus:
            user32.DestroyMenu(sub)
        if cmd:
            self.dispatch(cmd)
        self.refresh()

    def dispatch(self, cmd: int) -> None:
        fn = self._menu_actions.get(cmd)
        if fn:
            try:
                fn()
            except Exception:
                log.exception("menu action failed")

    # ---- messages ----------------------------------------------------------------------------
    def _proc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TRAY:
                if lparam == WM_LBUTTONUP:
                    self.app.toggle()
                    self.refresh()
                elif lparam in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    self.show_menu()
                return 0
            if msg == WM_HOTKEY and wparam == self.HOTKEY_ID:
                on = self.app.toggle()
                log.info("hotkey: cancellation %s", "ON" if on else "OFF")
                self.refresh()
                return 0
            if msg == WM_TIMER and wparam == self.TIMER_ID:
                self.refresh()
                return 0
            if msg == WM_QUIT_REQUEST:
                user32.DestroyWindow(hwnd)
                return 0
            if msg == self._taskbar_msg:  # Explorer restarted: the icon is gone
                self._icon_added = False
                self._add_icon()
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
        except Exception:
            log.exception("window procedure error")
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def quit(self) -> None:
        user32.PostMessageW(self.hwnd, WM_QUIT_REQUEST, 0, 0)

    def run(self) -> None:
        """Create the window, icon and hotkey, then pump messages until `quit()`."""
        self._create_window()
        self._icons = {k: make_icon(v) for k, v in COLORS.items()}
        self._add_icon()
        self._register_hotkey()
        user32.SetTimer(self.hwnd, self.TIMER_ID, 1000, None)
        self.refresh()
        msg = wt.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            user32.KillTimer(self.hwnd, self.TIMER_ID)
            if self.hotkey_registered:
                user32.UnregisterHotKey(self.hwnd, self.HOTKEY_ID)
            if self._icon_added:
                nid = self._nid(0)
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
            for h in self._icons.values():
                user32.DestroyIcon(h)
            user32.UnregisterClassW(self.CLASS_NAME, kernel32.GetModuleHandleW(None))
