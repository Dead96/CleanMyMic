"""The look of the tray: icon rendering, menu theme and menu icons (cosmetic, but must never break the tray)."""

import sys

import numpy as np
import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Win32 tray")


def test_tray_icon_is_smooth_round_and_marks_differ():
    from cleanmymic.tray import ICON_STATES, render_icon

    imgs = {state: render_icon(rgb, mark) for state, (rgb, mark) in ICON_STATES.items()}
    for state, img in imgs.items():
        assert img.shape == (32, 32, 4) and img.dtype == np.uint8
        assert img[0, 0, 3] == 0 and img[31, 31, 3] == 0, f"{state}: corners are transparent"
        assert img[16, 16, 3] == 255, f"{state}: the middle is opaque"
        alpha = img[..., 3]
        assert ((alpha > 0) & (alpha < 255)).sum() > 40, f"{state}: the edge is anti-aliased, not jagged"
    # a pixel inside the disc, away from the glyph, has exactly the state colour (BGR order, straight alpha)
    for state, (rgb, _) in ICON_STATES.items():
        assert tuple(imgs[state][6, 6, :3]) == (rgb[2], rgb[1], rgb[0])
    # the marks are really different pictures: microphone, crossed-out microphone, exclamation mark
    plain, slash, alert = (render_icon(ICON_STATES[s][0], ICON_STATES[s][1]) for s in ("on", "off", "error"))
    assert not np.array_equal(plain[..., :3] > 200, slash[..., :3] > 200)
    assert not np.array_equal(plain[..., :3] > 200, alert[..., :3] > 200)


def test_make_icon_returns_a_handle():
    from cleanmymic.tray import ICON_STATES, make_icon, user32

    for rgb, mark in ICON_STATES.values():
        handle = make_icon(rgb, mark)
        assert handle
        user32.DestroyIcon(handle)


def test_hotkey_label():
    from cleanmymic.tray import hotkey_label

    assert hotkey_label("ctrl+alt+m") == "Ctrl+Alt+M"
    assert hotkey_label("Ctrl+Shift+F9") == "Ctrl+Shift+F9"
    assert hotkey_label("") == ""


def test_readable_on_lifts_a_dark_accent_on_dark_and_darkens_a_pale_one_on_light():
    from cleanmymic.menu_style import readable_on

    def lum(c):
        return (0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]) / 255

    purple = (80, 20, 100)
    assert lum(readable_on(purple, light_theme=False)) > lum(purple) and lum(readable_on(purple, light_theme=False)) >= 0.35
    pale = (255, 230, 120)
    assert lum(readable_on(pale, light_theme=True)) < lum(pale)
    assert readable_on((0, 120, 212), light_theme=True) == (0, 120, 212)  # already readable: unchanged
    assert readable_on((200, 220, 255), light_theme=False) == (200, 220, 255)


def test_menu_theme_call_never_raises():
    from cleanmymic import menu_style

    assert isinstance(menu_style.enable_menu_theme(), bool)
    assert isinstance(menu_style.apps_use_light_theme(), bool)
    r, g, b = menu_style.accent_color()
    assert all(0 <= c <= 255 for c in (r, g, b))


def test_frame_is_a_thin_outline():
    from cleanmymic.menu_style import _frame

    f = _frame(16)
    assert f.shape == (16, 16)
    assert f[8, 8] == 0 and f[1:-1, 1:-1][4:-4, 4:-4].max() == 0, "the inside is empty"
    assert f[8, 0] > 100 and f[0, 8] > 100, "the border is drawn on the edge"


def test_icon_set_draws_bitmaps_or_degrades_to_none(monkeypatch):
    from cleanmymic import menu_style

    icons = menu_style.IconSet(light=False, px=16)
    try:
        dot = icons.dot((46, 160, 67))
        assert dot and icons.dot((46, 160, 67)) == dot, "bitmaps are cached"
        if icons.face:  # the Segoe icon font exists on Windows 10/11 but not necessarily on a CI runner
            plain, checked = icons.glyph("mic"), icons.glyph("mic", checked=True)
            assert plain and checked and plain != checked
            assert icons.glyph("no-such-icon") == 0
    finally:
        icons.close()
    # no icon font at all: every glyph is simply 0 and nothing raises (the menu is then the plain Windows menu)
    monkeypatch.setattr(menu_style, "ICON_FONTS", ("No Such Font Anywhere",))
    bare = menu_style.IconSet(light=True, px=16)
    try:
        assert bare.face == "" and bare.glyph("mic") == 0 and bare.glyph("noise", checked=True) == 0
    finally:
        bare.close()


def test_menu_has_icons_a_bold_status_line_and_the_hotkey():
    from cleanmymic.tray import TrayUI, user32
    from test_app import make_app

    app = make_app()
    app.gate_unavailable_reason = lambda: "test: no onnxruntime"
    app.start()
    ui = TrayUI(app, show_icon=False)
    ui._create_window()
    try:
        menu = ui._build_menu()
        assert ui._menu_icons is not None
        assert user32.GetMenuItemCount(menu) >= 8
        assert ui._state_of(app.status()) in ("on", "idle", "off", "error")
        ui.close_menu(menu)
        assert ui._menu_icons is None, "the bitmaps are released with the menu"
    finally:
        user32.DestroyWindow(ui.hwnd)
