"""request.site_config: the store settings, read at most once per request.

SiteConfig.get() is one query each time it is called; views, context processors and templates
that need the settings during a request share this lazy copy instead (nothing is read until
something uses it). Code without a request (emails, commands) keeps calling SiteConfig.get().
Middleware: https://docs.djangoproject.com/en/5.2/topics/http/middleware/#writing-your-own-middleware
SimpleLazyObject is what django.contrib.auth's AuthenticationMiddleware uses for request.user
(django/utils/functional.py and django/contrib/auth/middleware.py in Django 5.2.17).
"""

from django.utils.functional import SimpleLazyObject

from .models import SiteConfig


class SiteConfigMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.site_config = SimpleLazyObject(SiteConfig.get)
        return self.get_response(request)
