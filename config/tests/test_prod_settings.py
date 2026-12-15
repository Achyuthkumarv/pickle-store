"""Production settings must refuse a missing or weak SECRET_KEY when they load.

Each case imports config.settings.prod in a fresh interpreter, because settings modules
run their checks at import time.
"""

import os
import subprocess
import sys

import pytest
from django.conf import settings


def _import_prod_settings(secret_key):
    env = {**os.environ, "SECRET_KEY": secret_key, "ALLOWED_HOSTS": "example.com"}
    return subprocess.run(
        [sys.executable, "-c", "import config.settings.prod"],
        cwd=settings.BASE_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.mark.parametrize("secret_key", ["", "x", "a" * 31])
def test_prod_settings_reject_empty_or_short_secret_key(secret_key):
    result = _import_prod_settings(secret_key)

    assert result.returncode != 0
    assert "ImproperlyConfigured" in result.stderr
    assert "at least 32 characters" in result.stderr


def test_prod_settings_accept_a_long_secret_key():
    result = _import_prod_settings("k" * 50)

    assert result.returncode == 0, result.stderr
