import sys
import threading
import time
from typing import ClassVar

import pytest

from cleanmymic.app import FilterApp
from cleanmymic.settings import Settings


class FakeEngine:
    instances: ClassVar[list["FakeEngine"]] = []

    def __init__(self, **kw):
        self.kw = kw
        self.modes = [kw.get("mode")]
        self.started = self.stopped = False
        self.packets = 0
        self.silent = 0
        self.frozen = False
        self.silent_mode = False  # packets arrive but all are flagged silent
        self.gate_tap_on = False
        self.gate_gains: list[float] = []
        self.gate_audio_s = 0.0  # seconds of fake speech handed out per read_gate_audio() call
        FakeEngine.instances.append(self)

    def gate_tap(self, on):
        self.gate_tap_on = on

    def tap_start(self, dir, max_seconds):
        import pathlib

        self.tap_args = (dir, max_seconds)
        self.tap_running = True
        d = pathlib.Path(dir)
        d.mkdir(parents=True, exist_ok=True)
        raw, out = d / "tap_1_raw.wav", d / "tap_1_out.wav"
        raw.write_bytes(b"RIFF")
        out.write_bytes(b"RIFF")
        return str(raw), str(out)

    def tap_stop(self):
        self.tap_running = False

    def read_gate_audio(self):
        import numpy as np

        n = int(self.gate_audio_s * 16000)
        return (0.1 * np.sign(np.random.default_rng(0).standard_normal(n))).astype(np.float32) if n else []

    def set_gate_gain(self, g):
        self.gate_gains.append(g)

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def set_mode(self, m):
        self.modes.append(m)

    def set_atten(self, db):
        self.atten = db

    def stats(self):
        if not self.frozen:
            self.packets += 100
            if self.silent_mode:
                self.silent += 100
        return {"capture_packets": self.packets, "capture_silent_packets": self.silent, "capture_endpoint": self.kw["input"], "capture_rate": 16000,
                "internal_latency_ms": 32.7, "underruns": 0, "render_starved": 0, "starve_skipped_ms": 0.0}


class FakeCore:
    def __init__(self, devices=None, fail_start=False):
        FakeEngine.instances = []
        self.devices = devices or [
            {"name": "Headset (Zone Vibe 100)", "error": ""},
            {"name": "Microphone Array (Intel)", "error": ""},
            {"name": "CABLE Output (VB-Audio Virtual Cable)", "error": ""},
            {"name": "Krisp Microphone (Krisp Audio)", "error": ""},
        ]
        self.fail_start = fail_start
        self.defaults = {"playback_default": "Headphones (Zone Vibe 100)", "playback_communications": "Headphones (Zone Vibe 100)"}

    def list_devices(self, capture):
        return self.devices

    def default_devices(self):
        return self.defaults

    def PyEngine(self, **kw):
        if self.fail_start:
            raise RuntimeError("no active capture endpoint matches")
        return FakeEngine(**kw)


def make_app(**kw):
    return FilterApp(Settings(), core=FakeCore(**kw), save=False)


def test_settings_roundtrip_and_robustness(tmp_path):
    p = tmp_path / "settings.json"
    s = Settings(input="Zone Vibe", mode="rnnoise", enabled=False, hotkey="ctrl+shift+f9")
    s.save(p)
    s2 = Settings.load(p)
    assert (s2.input, s2.mode, s2.enabled, s2.hotkey) == ("Zone Vibe", "rnnoise", False, "ctrl+shift+f9")
    p.write_text('{"mode": "nonsense", "unknown": 1}', encoding="utf-8")
    s3 = Settings.load(p)
    assert s3.mode == "dfn3"  # invalid value is normalised, unknown keys ignored
    p.write_text("not json", encoding="utf-8")
    assert Settings.load(p) == Settings()


def test_input_choices_skip_virtual_devices_and_auto_prefers_the_headset():
    app = make_app()
    assert app.input_choices() == ["Headset (Zone Vibe 100)", "Microphone Array (Intel)"]
    assert app.start()
    assert FakeEngine.instances[-1].kw["input"] == "Headset (Zone Vibe 100)"
    assert FakeEngine.instances[-1].kw["mode"] == "dfn3"
    assert FakeEngine.instances[-1].started


def test_toggle_and_mode_change_drive_the_engine_without_restarting():
    app = make_app()
    app.start()
    eng = FakeEngine.instances[-1]
    assert app.toggle() is False
    assert eng.modes[-1] == "bypass"
    assert app.toggle() is True
    assert eng.modes[-1] == "dfn3"
    app.set_mode("rnnoise")
    assert eng.modes[-1] == "rnnoise"
    assert len(FakeEngine.instances) == 1
    with pytest.raises(ValueError):
        app.set_mode("off")


def test_choosing_another_microphone_restarts_the_engine():
    app = make_app()
    app.start()
    first = FakeEngine.instances[-1]
    assert app.set_input("Microphone Array (Intel)")
    assert first.stopped
    assert FakeEngine.instances[-1].kw["input"] == "Microphone Array (Intel)"
    assert app.status().input == "Microphone Array (Intel)"


def test_start_failure_is_reported_and_retried_by_health_check():
    core = FakeCore(fail_start=True)
    app = FilterApp(Settings(), core=core, save=False)
    assert app.start() is False
    st = app.status()
    assert not st.running and "no active capture" in st.error
    core.fail_start = False  # the headset comes back
    app.health_check(now=100.0)
    assert app.status().running and not app.status().error


def test_health_check_restarts_a_stalled_capture():
    app = make_app()
    app.start()
    first = FakeEngine.instances[-1]
    app.health_check(now=1.0)  # baseline
    first.frozen = True
    for t in (2.0, 3.0, 4.0, 5.0):
        app.health_check(now=t)
    assert first.stopped, "stalled engine must be stopped"
    app.health_check(now=6.0)
    assert len(FakeEngine.instances) == 2 and FakeEngine.instances[-1].started


def test_health_check_reopens_a_microphone_that_only_delivers_silence():
    app = make_app()
    app.start()
    first = FakeEngine.instances[-1]
    app.health_check(now=1.0)  # baseline
    first.silent_mode = True
    for t in range(2, 9):  # 7 silent checks: not yet
        app.health_check(now=float(t))
    assert len(FakeEngine.instances) == 1 and not first.stopped
    app.health_check(now=9.0)  # the 8th
    assert first.stopped and len(FakeEngine.instances) == 2, "silent input must trigger a reopen"
    assert any("only silence" in w for w in app.status().warnings)
    # still silent after the reopen: the backoff keeps it from restarting every few seconds
    FakeEngine.instances[-1].silent_mode = True
    for t in range(11, 30):
        app.health_check(now=float(t))
    assert len(FakeEngine.instances) == 2
    app.health_check(now=41.0)
    assert len(FakeEngine.instances) == 3
    # real audio again: warning disappears
    FakeEngine.instances[-1].silent_mode = False
    for t in (42.0, 43.0):
        app.health_check(now=t)
    assert not any("only silence" in w for w in app.status().warnings)


def test_monitor_setting_is_passed_to_the_engine_and_can_be_toggled():
    s = Settings()
    s.monitor = "default"
    app = FilterApp(s, core=FakeCore(), save=False)
    app.start()
    assert FakeEngine.instances[-1].kw["monitor"] == "Headphones (Zone Vibe 100)"
    app.set_monitor(False)
    assert app.s.monitor == "" and "monitor" not in FakeEngine.instances[-1].kw
    app.set_monitor("Speakers (Realtek")
    assert FakeEngine.instances[-1].kw["monitor"] == "Speakers (Realtek"
    assert len(FakeEngine.instances) == 3  # every change restarts the engine


def test_output_stream_uses_the_deeper_device_queue():
    app = make_app()
    app.start()
    kw = FakeEngine.instances[-1].kw
    assert (kw["period_frames"], kw["queue_periods"]) == (384, 2)


def test_attenuation_limit_has_a_default_and_is_clamped():
    app = make_app()
    app.start()
    assert FakeEngine.instances[-1].kw["atten_db"] == 60.0
    app.s.atten_db = 30.0
    app.start()
    assert FakeEngine.instances[-1].kw["atten_db"] == 30.0
    app.s.atten_db = 500.0
    app.start()
    assert FakeEngine.instances[-1].kw["atten_db"] == 100.0


def test_monitor_error_is_shown_as_a_warning():
    app = make_app()
    app.start()
    eng = FakeEngine.instances[-1]
    original = eng.stats
    eng.stats = lambda: {**original(), "monitor_endpoint": "", "monitor_error": "no active render endpoint matches 'x'"}
    assert any("Self-monitor off" in w for w in app.status().warnings)


def test_normal_audio_never_triggers_the_silence_restart():
    app = make_app()
    app.start()
    for t in range(1, 60):
        app.health_check(now=float(t))
    assert len(FakeEngine.instances) == 1 and not app.silent_input


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 tray")
def test_parse_hotkey():
    from cleanmymic.tray import MOD_ALT, MOD_CONTROL, MOD_SHIFT, parse_hotkey

    assert parse_hotkey("ctrl+alt+m") == (MOD_CONTROL | MOD_ALT, ord("M"))
    assert parse_hotkey("Ctrl+Shift+F9") == (MOD_CONTROL | MOD_SHIFT, 0x6F + 9)
    assert parse_hotkey("") is None
    for bad in ("m", "ctrl+", "ctrl+alt+enter"):
        with pytest.raises(ValueError):
            parse_hotkey(bad)


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 tray")
def test_hotkey_and_tray_click_messages_toggle_the_app():
    """Drives the real hidden window by posting the same messages Windows would send (no keystrokes, no tray icon)."""
    from cleanmymic.tray import WM_HOTKEY, WM_LBUTTONUP, WM_TRAY, TrayUI, user32

    app = make_app()
    app.start()
    ui = TrayUI(app, show_icon=False)
    t = threading.Thread(target=ui.run, daemon=True)
    t.start()
    for _ in range(100):
        if ui.hwnd:
            break
        time.sleep(0.02)
    assert ui.hwnd, "window was not created"
    eng = FakeEngine.instances[-1]
    user32.PostMessageW(ui.hwnd, WM_HOTKEY, ui.HOTKEY_ID, 0)
    time.sleep(0.3)
    assert app.s.enabled is False and eng.modes[-1] == "bypass"
    user32.PostMessageW(ui.hwnd, WM_TRAY, 1, WM_LBUTTONUP)
    time.sleep(0.3)
    assert app.s.enabled is True and eng.modes[-1] == "dfn3"
    ui.quit()
    t.join(timeout=3)
    assert not t.is_alive()


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 tray")
def test_menu_is_built_from_the_app_state_and_its_actions_work():
    from cleanmymic.tray import TrayUI, user32

    app = make_app()
    app.gate_unavailable_reason = lambda: "test: no onnxruntime"  # the voice filter items depend on the machine
    app.start()
    ui = TrayUI(app, show_icon=False)
    ui._create_window()
    try:
        menu = ui._build_menu()
        actions = dict(ui._menu_actions)
        # microphone x2 (virtual devices hidden), noise, monitor, test recording, restart, folder, language x6 (system + 5), quit
        assert len(actions) == 2 + 1 + 6 + 1 + 4
        ids = sorted(actions)
        actions[ids[2]]()  # "Noise cancellation"
        assert app.s.enabled is False
        actions[ids[1]]()  # second microphone = the laptop array
        assert FakeEngine.instances[-1].kw["input"] == "Microphone Array (Intel)"
        ui.close_menu(menu)
    finally:
        user32.DestroyWindow(ui.hwnd)


@pytest.mark.skipif(sys.platform != "win32", reason="registry")
def test_autostart_registry_round_trip():
    from cleanmymic import autostart

    name = "CleanMyMicTestEntry"
    try:
        assert autostart.is_enabled(name) is False
        assert autostart.set_enabled(True, name, command=r'"C:\Program Files\CleanMyMic\CleanMyMic.exe"')
        assert autostart.is_enabled(name) is True
        assert autostart.set_enabled(False, name)
        assert autostart.is_enabled(name) is False
        assert autostart.set_enabled(False, name)  # removing a missing value is fine
        assert autostart.set_enabled(True, name, command="") is False  # nothing to run: refuse
    finally:
        autostart.set_enabled(False, name)


@pytest.mark.skipif(sys.platform != "win32", reason="registry")
def test_autostart_creates_a_missing_run_key(monkeypatch):
    """A fresh Windows profile may have no Run key yet: enabling must create it, disabling must not fail."""
    import winreg

    from cleanmymic import autostart

    parent = r"Software\CleanMyMicTest"
    monkeypatch.setattr(autostart, "RUN_KEY", parent + r"\Run")
    try:
        assert autostart.set_enabled(False, "X")  # key missing: already disabled
        assert autostart.set_enabled(True, "X", command=r"C:\x.exe")
        assert autostart.is_enabled("X") is True
        assert autostart.set_enabled(False, "X")
        assert autostart.is_enabled("X") is False
    finally:
        for sub in (parent + r"\Run", parent):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, sub)
            except OSError:
                pass


def test_launcher_options_and_cable_detection():
    from cleanmymic import launcher

    o = launcher.parse_args(["--no-tray", "--duration", "3", "--mode", "rnnoise", "--off", "--no-save", "--no-dialogs"])
    assert (o.tray, o.duration, o.mode, o.off, o.no_save, o.dialogs) == (False, 3.0, "rnnoise", True, True, False)
    assert launcher.parse_args([]).tray is True and launcher.parse_args([]).dialogs is True

    class Core:
        def __init__(self, names):
            self.names = names

        def list_devices(self, capture):
            return [{"name": n} for n in self.names]

    assert launcher.cable_present(Core(["Speakers (Realtek)", "CABLE Input (VB-Audio Virtual Cable)"])) is True
    assert launcher.cable_present(Core(["Speakers (Realtek)"])) is False

    class Broken:
        def list_devices(self, capture):
            raise RuntimeError("boom")

    assert launcher.cable_present(Broken()) is True  # never nag when the check itself fails


def test_warns_when_cable_input_is_a_default_playback_device():
    core = FakeCore()
    app = FilterApp(Settings(), core=core, save=False)
    assert app.device_warnings(now=0.0) == []
    core.defaults = {"playback_default": "Headphones (Zone Vibe 100)",
                     "playback_communications": "CABLE Input (VB-Audio Virtual Cable)"}
    assert app.device_warnings(now=1.0) == []  # cached for 15 s
    warnings = app.device_warnings(now=100.0)
    assert len(warnings) == 1 and "communications playback device is CABLE Input" in warnings[0]
    app.start()
    assert app.status().warnings == warnings  # shown in the tray status


class ConstEmbedder:
    def embed(self, wave):
        import numpy as np

        return np.array([1.0, 0.0], dtype=np.float32)


@pytest.fixture
def gate_app(tmp_path, monkeypatch):
    from cleanmymic.gate import VoicePrint

    monkeypatch.setattr(VoicePrint, "path", staticmethod(lambda: tmp_path / "voiceprint.npz"))
    app = make_app()
    app.gate_unavailable_reason = lambda: ""
    app._get_embedder = lambda: ConstEmbedder()
    return app


def test_gate_without_a_voiceprint_warns_and_does_not_run(gate_app):
    gate_app.start()
    assert gate_app.set_gate(True) is False
    assert gate_app.gate is None and not FakeEngine.instances[-1].gate_tap_on
    st = gate_app.status()
    assert st.gate == "unavailable" and any("Voice filter off" in w and "voiceprint" in w for w in st.warnings)


def test_gate_runs_with_a_voiceprint_and_fails_open_on_stop(gate_app):
    import numpy as np

    from cleanmymic.gate import VoicePrint

    VoicePrint(embedding=np.array([1.0, 0.0], dtype=np.float32), close_thr=0.3, open_thr=0.4).save()
    gate_app.start()
    assert gate_app.set_gate(True) is True
    eng = FakeEngine.instances[-1]
    assert eng.gate_tap_on and gate_app.status().gate == "open"
    gate_app.stop()
    assert not eng.gate_tap_on and eng.gate_gains[-1] == 1.0 and gate_app.gate is None


def test_gate_off_by_default_never_touches_the_engine(gate_app):
    gate_app.start()
    eng = FakeEngine.instances[-1]
    assert not gate_app.s.gate and not eng.gate_tap_on and eng.gate_gains == []


def test_enrolment_records_stores_a_voiceprint_and_turns_the_gate_on(gate_app):
    gate_app.start()
    eng = FakeEngine.instances[-1]
    eng.gate_audio_s = 10.0  # each read returns 10 s of speech: 3 reads reach the 30 s target
    assert gate_app.start_enrolment() is True
    for _ in range(400):  # up to 20 s: it normally takes well under a second, but a loaded machine can be much slower
        if gate_app.enrol_progress is None:
            break
        time.sleep(0.05)
    assert gate_app.enrol_progress is None and "Voice recorded" in gate_app.enrol_message
    assert gate_app.has_voiceprint() and gate_app.s.gate
    # The worker clears enrol_progress first (start_gate refuses to start while a recording is in progress) and only then starts
    # the gate again, so "recording finished" and "gate running" are two moments: wait for the second one too.
    for _ in range(400):
        if gate_app.gate is not None:
            break
        time.sleep(0.05)
    assert gate_app.gate is not None  # the gate started again once the recording was done
    gate_app.stop()


def test_enrolment_that_cannot_start_says_why(gate_app):
    assert gate_app.start_enrolment() is False and "microphone is not running" in gate_app.enrol_message
    gate_app.gate_unavailable_reason = lambda: "needs onnxruntime"
    assert gate_app.start_enrolment() is False and "onnxruntime" in gate_app.enrol_message


def test_deleting_the_voiceprint(gate_app):
    import numpy as np

    from cleanmymic.gate import VoicePrint

    VoicePrint(embedding=np.zeros(2, dtype=np.float32), close_thr=0.3, open_thr=0.4).save()
    assert gate_app.has_voiceprint()
    assert gate_app.delete_voiceprint() and not gate_app.has_voiceprint()


class CableCore(FakeCore):
    """A core that can say how many apps use CABLE Output."""

    def __init__(self, consumers=0, **kw):
        super().__init__(**kw)
        self.consumers = consumers
        self.asked = []

    def capture_active_sessions(self, name):
        self.asked.append(name)
        if isinstance(self.consumers, Exception):
            raise self.consumers
        return self.consumers


def idle_app(consumers=0, **settings):
    core = CableCore(consumers)
    return FilterApp(Settings(**settings), core=core, save=False), core


def test_microphone_stays_free_while_no_app_uses_the_cable():
    app, core = idle_app(0)
    assert app.start() is True  # not an error: it is waiting
    assert app.engine is None and app.idle and FakeEngine.instances == []
    assert core.asked[-1] == "CABLE Output"
    st = app.status()
    assert st.idle and not st.error and st.summary().startswith("IDLE")
    app.health_check(now=100.0)
    assert app.engine is None  # still nobody


def test_microphone_opens_when_an_app_starts_using_the_cable_and_is_released_after_a_grace_period():
    app, core = idle_app(0)
    app.start()
    core.consumers = 1  # Meet opens CABLE Output
    app.health_check(now=10.0)
    assert app.engine is not None and not app.idle and len(FakeEngine.instances) == 1
    core.consumers = 0  # the call ends
    app.health_check(now=20.0)  # grace period starts
    app.health_check(now=25.0)
    assert app.engine is not None  # a restart of the call app's stream must not drop the microphone
    app.health_check(now=31.0)
    assert app.engine is None and app.idle and FakeEngine.instances[0].stopped
    core.consumers = 2
    app.health_check(now=40.0)
    assert app.engine is not None


def test_a_brief_gap_in_cable_use_does_not_release_the_microphone():
    app, core = idle_app(1)
    app.start()
    core.consumers = 0
    app.health_check(now=50.0)
    core.consumers = 1  # back before the grace period ends
    app.health_check(now=55.0)
    core.consumers = 0
    app.health_check(now=58.0)
    app.health_check(now=65.0)  # only 7 s since the last restart of the count
    assert app.engine is not None


def test_testing_features_keep_the_microphone_open():
    app, _core = idle_app(0, monitor="default")
    app.start()
    assert app.engine is not None and not app.idle  # "hear myself" needs the microphone even without a call app
    app.s.monitor = ""
    app.health_check(now=1.0)
    app.health_check(now=20.0)
    assert app.engine is None and app.idle


def test_the_setting_and_unknown_state_keep_the_old_always_on_behaviour():
    app, _core = idle_app(0, release_mic_when_idle=False)
    app.start()
    assert app.engine is not None
    app2, _core2 = idle_app(RuntimeError("endpoint not found"))
    app2.start()
    assert app2.engine is not None  # cannot tell: do not leave the user without a microphone
    app2.health_check(now=100.0)
    app2.health_check(now=200.0)
    assert app2.engine is not None


def test_recording_the_voiceprint_opens_the_microphone_even_when_idle(tmp_path, monkeypatch):
    from cleanmymic.gate import VoicePrint

    monkeypatch.setattr(VoicePrint, "path", staticmethod(lambda: tmp_path / "voiceprint.npz"))
    app, _core = idle_app(0)
    app.gate_unavailable_reason = lambda: ""
    app._get_embedder = lambda: ConstEmbedder()
    app.start()
    assert app.engine is None
    assert app.start_enrolment() is True and app.engine is not None
    FakeEngine.instances[-1].gate_audio_s = 12.0
    for _ in range(100):
        if app.enrol_progress is None:
            break
        time.sleep(0.05)
    assert app.has_voiceprint()
    app.stop()


def test_cable_capture_name_follows_the_output_setting():
    app, _ = idle_app(0)
    assert app.cable_capture_name() == "CABLE Output"
    app.s.output = "CABLE-A Input (VB-Audio Cable A)"
    assert app.cable_capture_name() == "CABLE-A Output (VB-Audio Cable A)"
    app.s.output = "Speakers"
    assert app.cable_capture_name() == "CABLE Output"


# ---- test recording ------------------------------------------------------------------------------


def rec_app(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    app = make_app()
    assert app.start()
    return app


def read_events(app):
    import csv

    with open(app.rec_files[2], encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def test_test_recording_writes_the_events_file_and_finishes_the_tap(tmp_path, monkeypatch):
    app = rec_app(tmp_path, monkeypatch)
    eng = FakeEngine.instances[-1]
    assert not app.recording and app.stop_test_recording() is None
    assert app.start_test_recording(max_seconds=60)
    assert app.recording and eng.tap_running
    assert eng.tap_args == (str(tmp_path / "CleanMyMic" / "recordings"), 60.0)
    assert not app.start_test_recording()  # already recording
    app.set_enabled(False)
    files = app.stop_test_recording()
    assert files == app.rec_files and not app.recording and not eng.tap_running
    rows = read_events(app)
    assert [r["kind"] for r in rows] == ["start", "cancellation"]
    assert "cancellation ON" in rows[0]["note"] and rows[1]["note"] == "OFF"
    assert str(tmp_path / "CleanMyMic" / "recordings") in app.rec_message


def test_test_recording_logs_the_gate_decisions(tmp_path, monkeypatch):
    from types import SimpleNamespace

    app = rec_app(tmp_path, monkeypatch)
    app.gate = SimpleNamespace(on_hop=None, p=SimpleNamespace(close_thr=0.22, open_thr=0.29))
    assert app.start_test_recording()
    assert app.gate.on_hop is not None  # an already running gate is hooked up
    app.gate.on_hop(0.31, -30.2, -31.0, False, 1.0)
    app.gate.on_hop(None, None, None, True, 0.056)
    app.stop_test_recording()
    assert app.gate.on_hop is None
    rows = read_events(app)
    assert [r["kind"] for r in rows] == ["start", "gate_on", "hop", "hop"]
    assert rows[2]["score"] == "0.310" and rows[2]["closed"] == "0" and rows[2]["gain"] == "1.000"
    assert rows[3]["score"] == "" and rows[3]["closed"] == "1" and rows[3]["gain"] == "0.056"
    assert "close 0.22 open 0.29" in rows[1]["note"]


def test_test_recording_stops_at_the_deadline_and_when_the_engine_restarts(tmp_path, monkeypatch):
    app = rec_app(tmp_path, monkeypatch)
    assert app.start_test_recording(max_seconds=30)
    app.health_check(now=time.monotonic() + 5)
    assert app.recording  # not yet
    app.health_check(now=time.monotonic() + 60)
    assert not app.recording
    assert app.start_test_recording()
    first = FakeEngine.instances[-1]
    app.restart()  # a restart must finish the files before the engine goes away
    assert not app.recording and not first.tap_running


def test_test_recording_needs_a_microphone_and_reports_failures(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    app = make_app(fail_start=True)
    assert not app.start()
    assert not app.start_test_recording() and not app.recording and app.rec_message
    app = rec_app(tmp_path, monkeypatch)

    def broken(*_):
        raise RuntimeError("disk full")

    FakeEngine.instances[-1].tap_start = broken
    assert not app.start_test_recording() and not app.recording and "disk full" in app.rec_message


def test_test_recording_keeps_the_microphone_when_no_call_app_uses_it(tmp_path, monkeypatch):
    app = rec_app(tmp_path, monkeypatch)
    app.s.release_mic_when_idle = True
    app.cable_consumers = lambda: 0  # nobody uses CABLE Output
    assert not app._wants_engine()
    assert app.start_test_recording()
    assert app._wants_engine()
    app.stop_test_recording()
    assert not app._wants_engine()


def test_delete_recordings_only_touches_its_own_files_and_not_while_recording(tmp_path, monkeypatch):
    app = rec_app(tmp_path, monkeypatch)
    d = app.recordings_dir()
    d.mkdir(parents=True, exist_ok=True)
    for name in ("tap_5_raw.wav", "tap_5_out.wav", "tap_5_events.csv", "notes.txt", "tap_other.bin"):
        (d / name).write_bytes(b"x")
    assert len(app.list_recordings()) == 3
    assert app.start_test_recording()
    assert app.delete_recordings() == 0  # never while recording
    app.stop_test_recording()
    assert app.delete_recordings() >= 3  # the three old files (+ the fake tap's own)
    assert sorted(p.name for p in d.iterdir()) == ["notes.txt", "tap_other.bin"]
