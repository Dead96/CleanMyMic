"""The "record my voice" window: progress bar follows the recording, closing it cancels, success closes it by itself."""

from __future__ import annotations

import sys
import time

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Win32 window")


class FakeApp:
    def __init__(self, start_ok=True):
        self.start_ok = start_ok
        self.enrol_progress = None
        self.enrol_message = ""
        self.enrol_ok = False
        self.cancelled = False
        self.starts = 0

    def start_enrolment(self):
        self.starts += 1
        if not self.start_ok:
            self.enrol_message = "Cannot record: the microphone is not running."
            return False
        self.enrol_progress = 0.0
        return True

    def cancel_enrolment(self):
        self.cancelled = True
        self.enrol_progress = None
        self.enrol_message = "Recording cancelled."

    def finish(self, ok):
        self.enrol_progress = None
        self.enrol_ok = ok
        self.enrol_message = "Voice recorded (34 s of speech)." if ok else "Recording failed: x"


def wait_for(cond, seconds=3.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def bar_pos(d):
    from cleanmymic.record_dialog import PBM_GETPOS
    from cleanmymic.tray import user32

    return user32.SendMessageW(d.bar, PBM_GETPOS, 0, 0)


def test_the_window_starts_the_recording_and_the_bar_follows_it():
    from cleanmymic.record_dialog import RecordDialog

    app = FakeApp()
    d = RecordDialog(app)
    d.show()
    try:
        assert d.alive() and app.starts == 1 and not d.finished
        app.enrol_progress = 0.5
        assert wait_for(lambda: bar_pos(d) == 50)
        d.show()  # a second click only brings the window forward: no second recording
        assert app.starts == 1
    finally:
        d.close()
        assert wait_for(lambda: not d.alive())


def test_closing_the_window_cancels_the_recording():
    from cleanmymic.record_dialog import RecordDialog

    app = FakeApp()
    d = RecordDialog(app)
    d.show()
    app.enrol_progress = 0.3
    d.close()  # the X button
    assert wait_for(lambda: not d.alive()) and app.cancelled


def test_a_finished_recording_shows_the_result_and_closes_itself(monkeypatch):
    from cleanmymic.record_dialog import RecordDialog

    monkeypatch.setattr(RecordDialog, "AUTO_CLOSE_S", 0.3)
    app = FakeApp()
    d = RecordDialog(app)
    d.show()
    app.enrol_progress = 0.9
    time.sleep(0.4)
    app.finish(ok=True)
    assert wait_for(lambda: d.finished) and bar_pos(d) == 100 and d.shown_message == app.enrol_message
    assert wait_for(lambda: not d.alive(), 3.0) and not app.cancelled


def test_a_failed_recording_stays_open_until_closed_and_closing_does_not_cancel():
    from cleanmymic.record_dialog import RecordDialog

    app = FakeApp()
    d = RecordDialog(app)
    d.show()
    app.enrol_progress = 0.4
    time.sleep(0.4)
    app.finish(ok=False)
    assert wait_for(lambda: d.finished)
    time.sleep(0.8)
    assert d.alive()  # not auto-closed: the user must see what went wrong
    d.close()
    assert wait_for(lambda: not d.alive()) and not app.cancelled


def test_a_recording_that_cannot_start_says_why():
    from cleanmymic.record_dialog import RecordDialog

    app = FakeApp(start_ok=False)
    d = RecordDialog(app)
    d.show()
    assert wait_for(lambda: d.finished) and d.shown_message == app.enrol_message
    d.close()
    assert wait_for(lambda: not d.alive()) and not app.cancelled
