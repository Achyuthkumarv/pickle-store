"""Local development settings. Never used in production."""

from .base import *  # noqa: F403
from .base import STORAGES, env

# DEBUG=0 in .env lets you preview the production error pages locally.
DEBUG = env.bool("DEBUG", default=True)
ALLOWED_HOSTS = ["localhost", "127.0.0.1"]
SECRET_KEY = env("SECRET_KEY", default="dev-only-not-secret")
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
# Serve /static/ straight from the app folders even with DEBUG=0, so the production error
# pages can be previewed with their styles and no collectstatic.
WHITENOISE_USE_FINDERS = True

# The manifest storage needs `collectstatic` output and raises for missing entries whenever
# DEBUG is False, which is how pytest-django runs the tests. Development and tests use the plain
# storage; prod.py keeps the hashed, compressed WhiteNoise storage from base.py.
STORAGES = {
    **STORAGES,
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
