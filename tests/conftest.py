"""Tests run in English whatever the language of the machine; tests that switch language restore it afterwards."""

import os

import pytest

os.environ["CLEANMYMIC_LANG"] = "en"


@pytest.fixture(autouse=True)
def _english():
    from cleanmymic import i18n

    i18n.set_language("en")
    yield
    i18n.set_language("en")
