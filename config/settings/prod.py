"""
Production settings. Deployment checklist:
https://docs.djangoproject.com/en/5.2/howto/deployment/checklist/
Run `python manage.py check --deploy --settings=config.settings.prod` before every release.
"""

from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F403
from .base import DATABASES, env

DEBUG = False
SECRET_KEY = env("SECRET_KEY")  # no default: a missing key raises ImproperlyConfigured
if len(SECRET_KEY) < 32:
    raise ImproperlyConfigured(
        "SECRET_KEY must be a random value of at least 32 characters in production. "
        'Generate one with: python -c "import secrets; print(secrets.token_urlsafe(50))"'
    )

# Nginx terminates TLS and forwards X-Forwarded-Proto (Phase 9).
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
# Start at one hour; raise to 31536000 after a week of clean HTTPS.
SECURE_HSTS_SECONDS = env.int("SECURE_HSTS_SECONDS", default=3600)
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=[])

# Persistent connections are per-database options, not top-level settings:
# https://docs.djangoproject.com/en/5.2/ref/settings/#conn-max-age
DATABASES["default"]["CONN_MAX_AGE"] = env.int("CONN_MAX_AGE", default=60)
DATABASES["default"]["CONN_HEALTH_CHECKS"] = True
