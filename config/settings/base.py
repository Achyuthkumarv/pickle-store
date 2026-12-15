"""
Settings shared by every environment. dev.py and prod.py import this module and override it.

Values come from environment variables, with a local `.env` file as a fallback
(django-environ: https://django-environ.readthedocs.io/en/latest/quickstart.html).
Real environment variables always win over the file.
Django settings reference: https://docs.djangoproject.com/en/5.2/ref/settings/
"""

from pathlib import Path
from urllib.parse import urlsplit

import environ
from django.contrib.messages import constants as message_constants

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env()
environ.Env.read_env(BASE_DIR / ".env")

# Required in production: prod.py reads it again without a default. dev.py supplies a fallback.
SECRET_KEY = env("SECRET_KEY", default="")
DEBUG = False
ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=[])

INSTALLED_APPS = [
    "config.apps.StoreAdminConfig",  # django.contrib.admin with our StoreAdminSite
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "whitenoise.runserver_nostatic",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    # Sitemaps build absolute URLs from the current Site; its domain follows SITE_DOMAIN
    # (core.apps syncs it after every migrate). Before "core", whose admin unregisters Site.
    "django.contrib.sites",
    "django.contrib.sitemaps",
    "core",
    "accounts",
    "catalog",
    "cart",
    "orders",
    "payments",
    "notifications",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "core.middleware.SiteConfigMiddleware",  # request.site_config, loaded once per request
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "core.context_processors.site_config",
                "core.context_processors.seo",
                "core.context_processors.razorpay",
                "cart.context_processors.cart_summary",
                "catalog.context_processors.nav_categories",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": env.db("DATABASE_URL", default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}"),
}

# Custom user with email login. Must be set before the first migration.
AUTH_USER_MODEL = "accounts.User"
LOGIN_URL = "/account/login/"
LOGIN_REDIRECT_URL = "/account/"
LOGOUT_REDIRECT_URL = "/"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-in"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = True
USE_TZ = True

# Static and media files: https://docs.djangoproject.com/en/5.2/ref/settings/#storages
# and https://whitenoise.readthedocs.io/en/stable/django.html
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Email: https://docs.djangoproject.com/en/5.2/topics/email/
EMAIL_BACKEND = env("EMAIL_BACKEND", default="django.core.mail.backends.smtp.EmailBackend")
EMAIL_HOST = env("EMAIL_HOST", default="localhost")
EMAIL_PORT = env.int("EMAIL_PORT", default=25)
EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", default="")
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=False)
EMAIL_USE_SSL = env.bool("EMAIL_USE_SSL", default=False)
# Django's default is no timeout; a stalled SMTP server would then hang the request.
EMAIL_TIMEOUT = env.int("EMAIL_TIMEOUT", default=10)
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="no-reply@localhost")
SERVER_EMAIL = DEFAULT_FROM_EMAIL

# The public address of the site, for absolute links in emails (orders/emails.py). No trailing
# slash needed. Production sets the https:// domain.
SITE_URL = env("SITE_URL", default="http://localhost:8000")
# The same address without the scheme, for the sites framework (sitemap.xml). Defaults to
# SITE_URL's host, so normally only SITE_URL needs setting.
# https://docs.djangoproject.com/en/5.2/ref/contrib/sites/
SITE_DOMAIN = env("SITE_DOMAIN", default=urlsplit(SITE_URL).netloc)
SITE_ID = 1

# Razorpay (Phase 5, payments app): https://razorpay.com/docs/api/authentication/
# Test keys start rzp_test_, live keys rzp_live_. The key secret and the webhook secret stay on
# the server: only the key id reaches a page (core.context_processors.razorpay and the pay page).
# The webhook secret is the one typed when registering /payments/razorpay/webhook/ in the
# Razorpay dashboard. With any of them empty the pay page says online payment is unavailable and
# every webhook is refused.
RAZORPAY_KEY_ID = env("RAZORPAY_KEY_ID", default="")
RAZORPAY_KEY_SECRET = env("RAZORPAY_KEY_SECRET", default="")
RAZORPAY_WEBHOOK_SECRET = env("RAZORPAY_WEBHOOK_SECRET", default="")

# WhatsApp order updates (notifications app), through Meta's WhatsApp Cloud API:
# https://developers.facebook.com/documentation/business-messaging/whatsapp/get-started
# ACCESS_TOKEN: a permanent System User token with the whatsapp_business_messaging permission.
# PHONE_NUMBER_ID: the sending number's id (WhatsApp Manager / App Dashboard > WhatsApp > API
# Setup), not the phone number itself. APP_SECRET signs the webhook (X-Hub-Signature-256) and
# VERIFY_TOKEN is any text you choose and type again when subscribing the webhook. Nothing is
# sent until the token and the number id are set AND "Send order updates on WhatsApp" is ticked
# in Site configuration. docs/WHATSAPP_SETUP.md walks through the whole setup.
WHATSAPP_ACCESS_TOKEN = env("WHATSAPP_ACCESS_TOKEN", default="")
WHATSAPP_PHONE_NUMBER_ID = env("WHATSAPP_PHONE_NUMBER_ID", default="")
WHATSAPP_APP_SECRET = env("WHATSAPP_APP_SECRET", default="")
WHATSAPP_VERIFY_TOKEN = env("WHATSAPP_VERIFY_TOKEN", default="")
WHATSAPP_API_VERSION = env("WHATSAPP_API_VERSION", default="v25.0")
# The language the message templates were created in (WhatsApp Manager), e.g. en or en_US.
WHATSAPP_TEMPLATE_LANGUAGE = env("WHATSAPP_TEMPLATE_LANGUAGE", default="en")

# Trusted proxies in front of Django (1 behind nginx in production, Phase 9). core.utils.client_ip()
# then reads the visitor's address from X-Forwarded-For; 0 uses REMOTE_ADDR.
NUM_PROXIES = env.int("NUM_PROXIES", default=0)

# The CSS styles messages by these tag names.
MESSAGE_TAGS = {message_constants.ERROR: "error"}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "simple": {"format": "{asctime} {levelname} {name}: {message}", "style": "{"},
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "simple", "level": "INFO"},
    },
    "root": {"handlers": ["console"], "level": "INFO"},
    "loggers": {
        "django": {"handlers": ["console"], "level": "INFO", "propagate": False},
        "django.request": {"handlers": ["console"], "level": "ERROR", "propagate": False},
    },
}
