"""Look of the tray menu: it follows the Windows light/dark setting and shows a small icon next to the items.

Everything here is cosmetic and best effort. If the (undocumented) theme call, the icon font or GDI is not available the menu is
simply the plain Windows menu: nothing in this module may raise into the tray.

The icons are glyphs of the system icon font ("Segoe Fluent Icons" on Windows 11, "Segoe MDL2 Assets" on Windows 10), drawn
anti-aliased into a 32-bit bitmap with an alpha channel and tinted for the current theme, so no image files are shipped.
"""

from __future__ import annotations

import ctypes
import logging
import sys
from ctypes import wintypes as wt

import numpy as np

log = logging.getLogger("cleanmymic")

ICON_FONTS = ("Segoe Fluent Icons", "Segoe MDL2 Assets")
GLYPHS = {
    "mic": "", "noise": "", "voices": "", "record": "", "delete": "", "download": "",
    "monitor": "", "autostart": "", "restart": "", "folder": "", "language": "", "quit": "",
    "warning": "",
}
WARNING_COLOR = (232, 160, 0)

# SetPreferredAppMode (uxtheme.dll, ordinal 135): 1 = follow the system theme, 2 = force dark, 3 = force light.
APP_MODE_ALLOW_DARK, APP_MODE_FORCE_DARK, APP_MODE_FORCE_LIGHT = 1, 2, 3
_MIN_THEME_BUILD = 18362  # Windows 10 1903: before it the ordinal means something else

DT_CENTER, DT_VCENTER, DT_SINGLELINE, DT_NOPREFIX = 0x1, 0x4, 0x20, 0x800

if sys.platform == "win32":
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)

    class _BitmapInfoHeader(ctypes.Structure):
        _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                    ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                    ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                    ("biClrImportant", wt.DWORD)]

    def _sig(fn, restype, *argtypes):
        fn.restype, fn.argtypes = restype, list(argtypes)

    _sig(gdi32.CreateCompatibleDC, wt.HDC, wt.HDC)
    _sig(gdi32.DeleteDC, wt.BOOL, wt.HDC)
    _sig(gdi32.SelectObject, wt.HGDIOBJ, wt.HDC, wt.HGDIOBJ)
    _sig(gdi32.DeleteObject, wt.BOOL, wt.HGDIOBJ)
    _sig(gdi32.CreateDIBSection, wt.HBITMAP, wt.HDC, ctypes.c_void_p, wt.UINT, ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD)
    _sig(gdi32.CreateFontW, wt.HFONT, *([ctypes.c_int] * 5 + [wt.DWORD] * 8 + [wt.LPCWSTR]))
    _sig(gdi32.GetTextFaceW, ctypes.c_int, wt.HDC, ctypes.c_int, wt.LPWSTR)
    _sig(gdi32.SetTextColor, wt.COLORREF, wt.HDC, wt.COLORREF)
    _sig(gdi32.SetBkMode, ctypes.c_int, wt.HDC, ctypes.c_int)
    _sig(gdi32.GdiFlush, wt.BOOL)
    _sig(user32.DrawTextW, ctypes.c_int, wt.HDC, wt.LPCWSTR, ctypes.c_int, ctypes.POINTER(wt.RECT), wt.UINT)
    if hasattr(user32, "GetDpiForSystem"):  # Windows 10 1607+
        _sig(user32.GetDpiForSystem, wt.UINT)


def apps_use_light_theme() -> bool:
    """True when Windows is set to the light app theme (also the answer when the setting cannot be read)."""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return bool(winreg.QueryValueEx(key, "AppsUseLightTheme")[0])
    except (OSError, ImportError):
        return True


def enable_menu_theme(mode: int = APP_MODE_ALLOW_DARK) -> bool:
    """Let this process's popup menus follow the system light/dark theme (or force one). Returns whether it was applied."""
    try:
        if sys.getwindowsversion().build < _MIN_THEME_BUILD:
            return False
        ux = ctypes.WinDLL("uxtheme")
        set_mode, flush = ux[135], ux[136]  # SetPreferredAppMode, FlushMenuThemes (exported by ordinal only)
        set_mode.restype, set_mode.argtypes = ctypes.c_int, [ctypes.c_int]
        flush.restype, flush.argtypes = None, []
        set_mode(mode)
        flush()
        return True
    except (OSError, AttributeError):
        log.debug("menu theme not applied", exc_info=True)
        return False


def _create_dib(w: int, h: int) -> tuple[int, ctypes.c_void_p]:
    header = _BitmapInfoHeader(ctypes.sizeof(_BitmapInfoHeader), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)  # top-down, 32 bit
    bits = ctypes.c_void_p()
    hbm = gdi32.CreateDIBSection(None, ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
    return hbm, bits


def bitmap_from_bgra(bgra: np.ndarray) -> int:
    """HBITMAP (32-bit DIB section) from an (h, w, 4) uint8 array of PREMULTIPLIED B, G, R, A. The caller deletes it."""
    h, w, _ = bgra.shape
    hbm, bits = _create_dib(w, h)
    if not hbm:
        return 0
    data = np.ascontiguousarray(bgra, dtype=np.uint8).tobytes()
    ctypes.memmove(bits, data, len(data))
    return hbm


def glyph_coverage(char: str, face: str, px: int) -> np.ndarray | None:
    """Anti-aliased coverage (px x px, 0..255) of one glyph of `face`, or None if the font is not installed."""
    dc = gdi32.CreateCompatibleDC(None)
    if not dc:
        return None
    hbm, bits = _create_dib(px, px)
    if not hbm:
        gdi32.DeleteDC(dc)
        return None
    old_bmp = gdi32.SelectObject(dc, hbm)
    font = gdi32.CreateFontW(-px, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 4, 0, face)  # quality 4 = anti-aliased (not ClearType)
    old_font = gdi32.SelectObject(dc, font)
    coverage = None
    try:
        got = ctypes.create_unicode_buffer(64)
        gdi32.GetTextFaceW(dc, 64, got)
        if got.value.lower() == face.lower():  # the font mapper silently substitutes a missing font
            ctypes.memset(bits, 0, px * px * 4)
            gdi32.SetBkMode(dc, 1)
            gdi32.SetTextColor(dc, 0xFFFFFF)
            rect = wt.RECT(0, 0, px, px)
            user32.DrawTextW(dc, char, 1, ctypes.byref(rect), DT_CENTER | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX)
            gdi32.GdiFlush()
            raw = np.frombuffer(ctypes.string_at(bits, px * px * 4), dtype=np.uint8).reshape(px, px, 4)
            coverage = raw[..., 1].copy()  # white on black: any channel is the coverage
    finally:
        gdi32.SelectObject(dc, old_font)
        gdi32.SelectObject(dc, old_bmp)
        gdi32.DeleteObject(font)
        gdi32.DeleteObject(hbm)
        gdi32.DeleteDC(dc)
    return coverage


def _tinted(coverage: np.ndarray, rgb: tuple[int, int, int]) -> np.ndarray:
    cov = coverage.astype(np.uint16)
    out = np.zeros((*coverage.shape, 4), dtype=np.uint8)
    for channel, value in enumerate((rgb[2], rgb[1], rgb[0])):  # B, G, R, premultiplied
        out[..., channel] = (cov * value // 255).astype(np.uint8)
    out[..., 3] = coverage
    return out


def accent_color() -> tuple[int, int, int]:
    """The Windows accent colour (what Settings > Personalization > Colors shows), or a Windows blue."""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\DWM") as key:
            value = int(winreg.QueryValueEx(key, "AccentColor")[0]) & 0xFFFFFFFF  # 0xAABBGGRR
        return value & 0xFF, (value >> 8) & 0xFF, (value >> 16) & 0xFF
    except (OSError, ImportError, ValueError):
        return 0, 120, 212


def readable_on(rgb: tuple[int, int, int], light_theme: bool) -> tuple[int, int, int]:
    """Nudge a colour (e.g. a dark purple accent) until it stands out from the menu background: lighter on dark, darker on light."""
    r, g, b = rgb
    target = (0, 0, 0) if light_theme else (255, 255, 255)
    for _ in range(5):
        luminance = (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255
        if (light_theme and luminance <= 0.45) or (not light_theme and luminance >= 0.5):
            break
        r, g, b = (round(c + (t - c) * 0.25) for c, t in zip((r, g, b), target, strict=True))
    return r, g, b


def _frame(px: int) -> np.ndarray:
    """Coverage (0..255) of a thin rounded square outline filling a px x px bitmap."""
    yy, xx = np.mgrid[0:px, 0:px].astype(np.float32)
    half, radius, width = (px - 1) / 2, px * 0.2, 1.3
    qx, qy = np.abs(xx - half) - (half - radius), np.abs(yy - half) - (half - radius)
    dist = np.hypot(np.maximum(qx, 0), np.maximum(qy, 0)) + np.minimum(np.maximum(qx, qy), 0) - radius  # < 0 inside
    cov = np.clip(width / 2 + 0.5 - np.abs(dist + width / 2), 0, 1)
    return (cov * 255).astype(np.uint8)


def menu_icon_size() -> int:
    """Edge of a menu icon in pixels: 16 at 100% scaling, more on a scaled display."""
    try:
        return max(16, round(16 * user32.GetDpiForSystem() / 96))
    except (OSError, AttributeError):  # no GetDpiForSystem before Windows 10 1607
        return 16


class IconSet:
    """The bitmaps of one menu. Create it when the menu is built, `close()` it after the menu is destroyed."""

    def __init__(self, light: bool | None = None, px: int | None = None) -> None:
        self.light = apps_use_light_theme() if light is None else light
        self.px = px or menu_icon_size()
        self._bitmaps: list[int] = []
        self._cache: dict[tuple, int] = {}
        self.face = ""
        try:
            for face in ICON_FONTS:
                if glyph_coverage(GLYPHS["mic"], face, self.px) is not None:
                    self.face = face
                    break
        except Exception:
            log.debug("icon font probe failed", exc_info=True)

    @property
    def tint(self) -> tuple[int, int, int]:
        return (32, 32, 32) if self.light else (245, 245, 245)

    def glyph(self, name: str, rgb: tuple[int, int, int] | None = None, checked: bool = False) -> int:
        """HBITMAP of a named glyph tinted for the theme (or `rgb`); 0 when icons are unavailable.

        `checked` is how an item that is switched on shows it: Windows draws no check mark next to an item that has an icon,
        so the icon itself turns into the accent colour and gets a frame (like the checked items of the Explorer menu).
        """
        key = (name, rgb, checked)
        if key not in self._cache:
            handle = 0
            try:
                cov = glyph_coverage(GLYPHS[name], self.face, round(self.px * 0.82)) if self.face and name in GLYPHS else None
                if cov is not None:
                    pad = (self.px - cov.shape[0]) // 2  # centre the (slightly smaller) glyph in the px x px bitmap
                    canvas = np.zeros((self.px, self.px), dtype=np.uint8)
                    canvas[pad:pad + cov.shape[0], pad:pad + cov.shape[1]] = cov
                    if checked:
                        canvas = np.maximum(canvas, _frame(self.px))
                    colour = rgb or (readable_on(accent_color(), self.light) if checked else self.tint)
                    handle = bitmap_from_bgra(_tinted(canvas, colour))
            except Exception:
                log.debug("icon %s failed", name, exc_info=True)
            self._cache[key] = handle
            if handle:
                self._bitmaps.append(handle)
        return self._cache[key]

    def dot(self, rgb: tuple[int, int, int]) -> int:
        """HBITMAP of a filled, anti-aliased status dot."""
        key = ("dot", rgb)
        if key not in self._cache:
            handle = 0
            try:
                n = self.px
                yy, xx = np.mgrid[0:n, 0:n].astype(np.float32)
                dist = np.hypot(xx - (n - 1) / 2, yy - (n - 1) / 2)
                cov = np.clip(n * 0.19 + 0.5 - dist, 0, 1)
                handle = bitmap_from_bgra(_tinted((cov * 255).astype(np.uint8), rgb))
            except Exception:
                log.debug("status dot failed", exc_info=True)
            self._cache[key] = handle
            if handle:
                self._bitmaps.append(handle)
        return self._cache[key]

    def close(self) -> None:
        for handle in self._bitmaps:
            gdi32.DeleteObject(handle)
        self._bitmaps.clear()
        self._cache.clear()
