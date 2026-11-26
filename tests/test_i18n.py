"""Interface languages: complete tables, system default, switching from the app and the tray menu."""

from __future__ import annotations

import re
import sys

import pytest

from cleanmymic import i18n
from cleanmymic.app import FilterApp
from cleanmymic.i18n import LANGUAGES, STRINGS, t
from cleanmymic.settings import Settings
from test_app import FakeCore, make_app


def placeholders(text: str) -> set[str]:
    return set(re.findall(r"\{(\w+)\}", text))


def test_every_string_exists_in_every_language_with_the_same_placeholders():
    assert set(LANGUAGES) == {"en", "it", "de", "fr", "es"}
    for key, row in STRINGS.items():
        assert set(row) == set(LANGUAGES), key
        for lang, text in row.items():
            assert text.strip(), (key, lang)
            assert placeholders(text) == placeholders(row["en"]), (key, lang)


def test_other_languages_are_really_translated():
    same = [k for k, row in STRINGS.items() for lang in ("it", "de", "fr", "es") if row[lang] == row["en"]]
    # names and technical words may legitimately match in some language (e.g. "Microphone", "Status: ...", "Error")
    assert len(same) < 12, same


def test_t_falls_back_to_english_then_to_the_key():
    i18n.set_language("it")
    assert t("menu.quit") == "Esci"
    assert t("menu.status", summary="x") == "Stato: x"
    assert t("no.such.key") == "no.such.key"
    i18n.set_language("xx")  # unknown code: English
    assert i18n.get_language() == "en" and t("menu.quit") == "Quit"


def test_resolve_prefers_the_choice_then_the_override_then_the_system(monkeypatch):
    monkeypatch.delenv("CLEANMYMIC_LANG", raising=False)
    monkeypatch.setattr(i18n, "system_language", lambda: "fr")
    assert i18n.resolve("de") == "de"
    assert i18n.resolve("") == "fr" and i18n.resolve("klingon") == "fr"
    monkeypatch.setenv("CLEANMYMIC_LANG", "es")
    assert i18n.resolve("") == "es" and i18n.resolve("it") == "it"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows display language")
def test_system_language_is_one_of_ours():
    assert i18n.system_language() in LANGUAGES


@pytest.mark.parametrize(("langid", "code"), [(0x0410, "it"), (0x0407, "de"), (0x040C, "fr"), (0x0C0A, "es"), (0x0809, "en"),
                                              (0x0411, None)])
def test_windows_language_ids_map_to_codes(monkeypatch, langid, code):
    import ctypes

    if sys.platform != "win32":
        pytest.skip("Windows only")
    monkeypatch.setattr(ctypes.windll.kernel32, "GetUserDefaultUILanguage", lambda: langid, raising=False)
    monkeypatch.delenv("LC_ALL", raising=False)
    monkeypatch.delenv("LANG", raising=False)
    assert i18n.system_language() == (code or "en")


def test_the_app_starts_in_the_chosen_language_and_switches_live():
    app = FilterApp(Settings(language="de"), core=FakeCore(), save=False)
    assert i18n.get_language() == "de"
    app.start()
    assert app.status().summary().startswith("AN (")
    assert app.set_language("it") == "it" and app.s.language == "it"
    assert app.status().summary().startswith("ATTIVO (")
    app.set_enabled(False)
    assert app.status().summary().startswith("SPENTO")
    assert app.set_language("") == "en"  # back to "system default" (forced to English in tests)
    assert app.s.language == ""
    assert app.set_language("nonsense") == "en" and app.s.language == ""


def test_the_language_choice_is_saved(tmp_path):
    s = Settings(language="fr")
    s.save(tmp_path / "s.json")
    assert Settings.load(tmp_path / "s.json").language == "fr"


def test_warnings_follow_the_language():
    core = FakeCore()
    core.defaults = {"playback_default": "CABLE Input (VB-Audio Virtual Cable)", "playback_communications": "Speakers"}
    app = FilterApp(Settings(language="es"), core=core, save=False)
    app.start()
    assert any("eco" in w for w in app.status().warnings)
    app.set_language("de")
    assert any("Echo" in w for w in app.status().warnings)  # the cached warning list is refreshed on a language change


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 tray")
def test_tray_menu_lists_the_languages_and_switching_works():
    from cleanmymic.tray import TrayUI, user32

    app = make_app()
    app.gate_unavailable_reason = lambda: "x"
    app.start()
    ui = TrayUI(app, show_icon=False)
    ui._create_window()
    try:
        menu = ui._build_menu()
        ids = sorted(ui._menu_actions)
        # actions: mic1, mic2, noise, monitor, restart, folder, then the six language items ("System default" first), quit
        named = ids[7:12]  # ids[6] is "System default"
        assert len(named) == 5
        ui._menu_actions[named[1]]()  # the second named language is Italian (en, it, de, fr, es)
        assert app.s.language == "it" and i18n.get_language() == "it"
        user32.DestroyMenu(menu)
        for sub in ui._submenus:
            user32.DestroyMenu(sub)
        menu = ui._build_menu()  # rebuilt on the next right click: now in Italian
        assert t("menu.quit") == "Esci"
        ui._menu_actions[sorted(ui._menu_actions)[6]]()  # "System default"
        assert app.s.language == ""
    finally:
        user32.DestroyMenu(menu)
        for sub in ui._submenus:
            user32.DestroyMenu(sub)
        user32.DestroyWindow(ui.hwnd)
