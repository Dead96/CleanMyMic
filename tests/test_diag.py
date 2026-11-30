"""Load figures for the diagnostic log line: never raise, return plausible numbers."""

import sys
import time

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Win32 API")


def test_load_meter_reports_system_and_own_cpu():
    from cleanmymic.diag import LoadMeter

    meter = LoadMeter()
    end = time.monotonic() + 0.3
    while time.monotonic() < end:
        pass  # keep one core busy
    system, own = meter.sample()
    assert system is not None and 0 <= system <= 100
    assert own is not None and own > 20, "a busy loop is a good part of one core"


def test_power_state_is_text():
    from cleanmymic.diag import power_state

    assert isinstance(power_state(), str)
