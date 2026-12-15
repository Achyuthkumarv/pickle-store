"""Keep .env.example in step with the settings: every variable they read must be documented."""

import re
from pathlib import Path

from django.conf import settings

ENV_READ = re.compile(r'env(?:\.[a-z]+)?\("([A-Z_][A-Z0-9_]*)"')
ENV_EXAMPLE_NAME = re.compile(r"^#? ?([A-Z_][A-Z0-9_]*)=", re.MULTILINE)


def test_env_example_documents_every_variable_the_settings_read():
    settings_dir = Path(settings.BASE_DIR) / "config" / "settings"
    read = {name for f in settings_dir.glob("*.py") for name in ENV_READ.findall(f.read_text())}
    documented = set(
        ENV_EXAMPLE_NAME.findall((Path(settings.BASE_DIR) / ".env.example").read_text())
    )

    assert read, "no env() calls found; the pattern is out of date"
    assert read - documented == set()
