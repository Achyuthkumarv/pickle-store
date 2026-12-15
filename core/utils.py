"""Small request helpers shared by the apps."""

import hashlib
import ipaddress

from django.conf import settings
from django.core.cache import cache
from django.utils.http import url_has_allowed_host_and_scheme


def _valid_ip(value):
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return ""


def client_ip(request):
    """The visitor's IP address.

    REMOTE_ADDR by default. Behind N trusted proxies (settings.NUM_PROXIES = N, e.g. 1 for nginx),
    the Nth address from the right of X-Forwarded-For: each proxy appends the address it got the
    request from, so the entries further left were written by the visitor and can't be trusted.
    Anything that isn't an IP address falls back to REMOTE_ADDR.
    https://docs.djangoproject.com/en/5.2/ref/request-response/#django.http.HttpRequest.META
    """
    proxies = settings.NUM_PROXIES
    if proxies > 0:
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
        hops = [hop.strip() for hop in forwarded.split(",") if hop.strip()]
        if len(hops) >= proxies:
            address = _valid_ip(hops[-proxies])
            if address:
                return address
    return _valid_ip(request.META.get("REMOTE_ADDR", "")) or "unknown"


def over_limit(scope, request, limit, window, key=None):
    """Count one attempt by this visitor; True once there have been more than `limit` attempts
    within `window` seconds of their first one.

    Attempts are counted per client_ip(request), or per `key` when one is given (for example an
    email address, so logins to one account are limited from any number of addresses). Keys are
    hashed, so any text is safe in a cache key and none of it is stored as typed.

    A fixed window kept in the default cache (settings.CACHES; per process with the default
    local-memory cache): cache.add() starts it with a timeout, cache.incr() counts without
    changing the timeout. https://docs.djangoproject.com/en/5.2/topics/cache/#basic-usage
    """
    if key is None:
        who = client_ip(request)
    else:
        who = hashlib.sha256(str(key).encode()).hexdigest()[:32]
    cache_key = f"attempts:{scope}:{who}"
    cache.add(cache_key, 0, window)
    try:
        attempts = cache.incr(cache_key)
    except ValueError:  # the window ended between add() and incr()
        cache.set(cache_key, 1, window)
        attempts = 1
    return attempts > limit


def safe_redirect_url(request, url):
    """`url` when it is a page on this site, else "" (never an open redirect).

    The check Django's LoginView uses for its own "next" parameter (url_has_allowed_host_and_scheme,
    the 3.0 name of is_safe_url()), plus two of our own: only paths starting with "/" (no other
    hosts or schemes, even allowed ones) and no control characters (a line break in a Location
    header raises BadHeaderError).
    """
    url = url if isinstance(url, str) else ""
    if not url.startswith("/") or any(ord(char) < 32 or ord(char) == 127 for char in url):
        return ""
    allowed = url_has_allowed_host_and_scheme(
        url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    )
    return url if allowed else ""
