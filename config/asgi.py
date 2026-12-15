"""
ASGI entry point (not used by the current deployment, which runs Gunicorn with WSGI).
Like wsgi.py it defaults to production settings, so a server started from it can never run
with DEBUG=True by accident. manage.py (runserver, tests) defaults to config.settings.dev.
https://docs.djangoproject.com/en/5.2/howto/deployment/asgi/
"""

import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.prod")

application = get_asgi_application()
