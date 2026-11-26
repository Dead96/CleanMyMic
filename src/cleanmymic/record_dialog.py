"""The "record my voice" window: what to read, a progress bar in percent, and a Cancel button. Closing it cancels the recording.

Plain ctypes, like the tray. The window has its own thread and message loop, so the tray (which runs on the main thread) is never
blocked, and it starts the recording itself when it opens. The bar follows `FilterApp.enrol_progress` (only speech counts); when the
recording is over it shows the result and turns the button into "Close" (a successful recording closes the window by itself).
"""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time
from ctypes import wintypes as wt

from .i18n import t

if sys.platform != "win32":  # pragma: no cover
    raise ImportError("the record dialog is Windows-only")

from .tray import LRESULT, WNDCLASSW, WNDPROC, gdi32, kernel32, user32

log = logging.getLogger("cleanmymic")
comctl32 = ctypes.WinDLL("comctl32", use_last_error=True)

WM_CLOSE, WM_COMMAND, WM_TIMER, WM_DESTROY, WM_SETFONT = 0x0010, 0x0111, 0x0113, 0x0002, 0x0030
WS_CHILD, WS_VISIBLE, WS_TABSTOP, WS_CAPTION, WS_SYSMENU = 0x40000000, 0x10000000, 0x00010000, 0x00C00000, 0x00080000
BS_DEFPUSHBUTTON, SS_CENTER, PBS_SMOOTH = 0x1, 0x1, 0x1
PBM_SETRANGE32, PBM_SETPOS, PBM_GETPOS = 0x0406, 0x0402, 0x0408
SW_SHOW, SW_RESTORE = 5, 9
COLOR_BTNFACE = 15
DEFAULT_GUI_FONT = 17
ICC_PROGRESS_CLASS = 0x20
IDC_ARROW = 32512


class INITCOMMONCONTROLSEX(ctypes.Structure):
    _fields_ = [("dwSize", wt.DWORD), ("dwICC", wt.DWORD)]


def _sig(fn, restype, *argtypes):
    fn.restype, fn.argtypes = restype, list(argtypes)


_sig(user32.SendMessageW, LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_sig(user32.SetWindowTextW, wt.BOOL, wt.HWND, wt.LPCWSTR)
_sig(user32.ShowWindow, wt.BOOL, wt.HWND, ctypes.c_int)
_sig(user32.UpdateWindow, wt.BOOL, wt.HWND)
_sig(user32.GetSystemMetrics, ctypes.c_int, ctypes.c_int)
_sig(user32.AdjustWindowRect, wt.BOOL, ctypes.POINTER(wt.RECT), wt.DWORD, wt.BOOL)
_sig(user32.LoadCursorW, wt.HANDLE, wt.HINSTANCE, ctypes.c_size_t)
_sig(user32.IsWindow, wt.BOOL, wt.HWND)
_sig(comctl32.InitCommonControlsEx, wt.BOOL, ctypes.POINTER(INITCOMMONCONTROLSEX))
_sig(gdi32.GetStockObject, wt.HANDLE, ctypes.c_int)
_sig(gdi32.CreateFontW, wt.HANDLE, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.DWORD, wt.DWORD,
     wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.LPCWSTR)
_sig(gdi32.DeleteObject, wt.BOOL, wt.HANDLE)


class RecordDialog:
    CLASS = "CleanMyMicRecordDialog"
    ID_CANCEL, ID_BAR, ID_LABEL = 2, 102, 103
    TIMER_ID = 7
    CLIENT_W, CLIENT_H = 540, 340  # in 96-dpi pixels; scaled to the screen's DPI when the window is created
    AUTO_CLOSE_S = 2.5

    def __init__(self, app) -> None:
        self.app = app
        self.hwnd = None
        self.bar = self.label = self.button = None
        self.finished = False
        self.shown_message = ""  # the last result message this window displayed (the tray need not repeat it in a balloon)
        self._wndproc = WNDPROC(self._proc)  # keep a reference: ctypes callbacks are garbage collected otherwise
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._finished_at = 0.0
        self._scale = 1.0
        self._font = None

    # ---- public ------------------------------------------------------------------------------------
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and bool(self.hwnd) and bool(user32.IsWindow(self.hwnd))

    def show(self) -> None:
        """Open the window and start recording (or just bring the window forward if it is already open)."""
        if self.alive():
            self.raise_to_front()
            return
        self._ready.clear()
        self.finished = False
        self._thread = threading.Thread(target=self._run, name="cmm-record-dialog", daemon=True)
        self._thread.start()
        self._ready.wait(3.0)

    def raise_to_front(self) -> None:
        if self.hwnd:
            user32.ShowWindow(self.hwnd, SW_RESTORE)
            user32.SetForegroundWindow(self.hwnd)

    def close(self) -> None:
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)

    # ---- window --------------------------------------------------------------------------------------
    def _px(self, v: int) -> int:
        return round(v * self._scale)

    def _child(self, cls: str, text: str, style: int, x: int, y: int, w: int, h: int, ident: int = 0):
        h_ctl = user32.CreateWindowExW(0, cls, text, WS_CHILD | WS_VISIBLE | style, self._px(x), self._px(y), self._px(w),
                                       self._px(h), self.hwnd, ident, self._hinst, None)
        user32.SendMessageW(h_ctl, WM_SETFONT, self._font or gdi32.GetStockObject(DEFAULT_GUI_FONT) or 0, 1)
        return h_ctl

    def _prepare_dpi_and_font(self) -> None:
        """The window gets its own DPI awareness (the rest of the process stays as it is) so text is sharp on scaled screens."""
        try:
            user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))  # per-monitor v2
            self._scale = max(1.0, user32.GetDpiForSystem() / 96)
        except (AttributeError, OSError):
            self._scale = 1.0
        self._font = gdi32.CreateFontW(-self._px(15), 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, "Segoe UI")

    def _run(self) -> None:
        try:
            self._hinst = kernel32.GetModuleHandleW(None)
            self._prepare_dpi_and_font()
            comctl32.InitCommonControlsEx(ctypes.byref(INITCOMMONCONTROLSEX(ctypes.sizeof(INITCOMMONCONTROLSEX), ICC_PROGRESS_CLASS)))
            wc = WNDCLASSW()
            wc.lpfnWndProc, wc.hInstance, wc.lpszClassName = self._wndproc, self._hinst, self.CLASS
            wc.hCursor = user32.LoadCursorW(None, IDC_ARROW)
            wc.hbrBackground = COLOR_BTNFACE + 1
            user32.RegisterClassW(ctypes.byref(wc))
            style = WS_CAPTION | WS_SYSMENU
            rect = wt.RECT(0, 0, self._px(self.CLIENT_W), self._px(self.CLIENT_H))
            user32.AdjustWindowRect(ctypes.byref(rect), style, False)
            w, h = rect.right - rect.left, rect.bottom - rect.top
            x = (user32.GetSystemMetrics(0) - w) // 2
            y = (user32.GetSystemMetrics(1) - h) // 3
            self.hwnd = user32.CreateWindowExW(0, self.CLASS, t("enrol.dialog_title"), style, x, y, w, h, None, None, self._hinst, None)
            if not self.hwnd:
                raise OSError(ctypes.get_last_error(), "CreateWindowExW failed")
            m, cw = 16, self.CLIENT_W
            self._child("STATIC", t("enrol.text"), 0, m, 14, cw - 2 * m, 200)
            self.bar = self._child("msctls_progress32", "", PBS_SMOOTH, m, 224, cw - 2 * m, 24, self.ID_BAR)
            user32.SendMessageW(self.bar, PBM_SETRANGE32, 0, 100)
            self.label = self._child("STATIC", "", SS_CENTER, m, 256, cw - 2 * m, 38, self.ID_LABEL)
            self.button = self._child("BUTTON", t("dlg.cancel"), WS_TABSTOP | BS_DEFPUSHBUTTON, (cw - 110) // 2, 300, 110, 28,
                                      self.ID_CANCEL)
            started = self.app.start_enrolment()
            if not started and self.app.enrol_progress is None:  # could not start: say why instead of a bar that never moves
                self._finish()
            else:
                self._tick()
            user32.SetTimer(self.hwnd, self.TIMER_ID, 200, None)
            user32.ShowWindow(self.hwnd, SW_SHOW)
            user32.UpdateWindow(self.hwnd)
            user32.SetForegroundWindow(self.hwnd)
        except Exception:
            log.exception("record dialog could not be created")
            self._ready.set()
            return
        self._ready.set()
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        self.hwnd = None
        # The class holds this instance's window procedure: drop it, so the next dialog registers its own.
        user32.UnregisterClassW(self.CLASS, self._hinst)
        if self._font:
            gdi32.DeleteObject(self._font)
            self._font = None

    # ---- behaviour -----------------------------------------------------------------------------------
    def _set_text(self, ctl, text: str) -> None:
        user32.SetWindowTextW(ctl, text)

    def _finish(self) -> None:
        self.finished = True
        self._finished_at = time.monotonic()
        ok = bool(getattr(self.app, "enrol_ok", False))
        if ok:
            user32.SendMessageW(self.bar, PBM_SETPOS, 100, 0)
        msg = self.app.enrol_message
        self.shown_message = msg
        self._set_text(self.label, msg)
        self._set_text(self.button, t("dlg.close"))

    def _tick(self) -> None:
        p = self.app.enrol_progress
        if p is not None:
            pct = int(100 * p)
            user32.SendMessageW(self.bar, PBM_SETPOS, pct, 0)
            self._set_text(self.label, t("enrol.progress", pct=pct))
        elif not self.finished:
            self._finish()
        elif getattr(self.app, "enrol_ok", False) and time.monotonic() - self._finished_at > self.AUTO_CLOSE_S:
            user32.DestroyWindow(self.hwnd)

    def _cancel_or_close(self) -> None:
        if not self.finished and self.app.enrol_progress is not None:
            self.app.cancel_enrolment()
        user32.DestroyWindow(self.hwnd)

    def _proc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TIMER and wparam == self.TIMER_ID:
                self._tick()
                return 0
            if msg == WM_COMMAND and (wparam & 0xFFFF) == self.ID_CANCEL:
                self._cancel_or_close()
                return 0
            if msg == WM_CLOSE:
                self._cancel_or_close()
                return 0
            if msg == WM_DESTROY:
                user32.KillTimer(hwnd, self.TIMER_ID)
                user32.PostQuitMessage(0)
                return 0
        except Exception:
            log.exception("record dialog error")
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)
