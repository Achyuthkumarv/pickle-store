"""Login rate limits, shared by the shop's login page and the admin's (/manage/login/).

Every login attempt counts once for the visitor (client IP) and once for the account it names, on
the same counters on both pages, and a refused attempt never reaches authenticate(), so the answer
can't tell a right password from a wrong one. The checks run cheapest first:

1. the visitor's counter, before the typed email is even read, so a throttled visitor's input
   costs nothing;
2. the length: no account email is longer than MAX_EMAIL_LENGTH, so a longer one is refused as a
   wrong login without being normalised (NFKC can make text 18 times longer) or looked up;
3. the account's counter. It is keyed on the account's pk whenever the typed email finds one with
   the lookup logging in uses (UserManager.with_email: LOWER() in the database), so every spelling
   that can log in as an account shares its counter, including ones Python lower-cases
   differently ("alİce@..." is "alice@..." to PostgreSQL). An email that finds no account is
   counted under its NFKC case-folded form: there is no account to protect, it only has to be
   stable.

Counters live in the cache (core.utils.over_limit): per process with the default local-memory
cache, shared once a shared cache is configured.
"""

import unicodedata

from django.contrib.auth import get_user_model

from core.utils import over_limit

LOGIN_LIMIT = 10  # attempts per visitor (IP) per window
LOGIN_EMAIL_LIMIT = 5  # attempts per account (or per typed email that finds none) per window
LOGIN_WINDOW = 15 * 60  # seconds
MAX_EMAIL_LENGTH = 254  # User.email's max_length: no account email is longer
TOO_MANY_LOGINS = "Too many login attempts. Please wait a few minutes and try again."

# Why check_login_attempt() refused an attempt.
TOO_MANY = "too_many"
OVERLONG = "overlong"


def account_key(username):
    """The counter a login attempt for `username` (at most MAX_EMAIL_LENGTH characters) goes on."""
    email = unicodedata.normalize("NFKC", username.strip())  # what the login form looks up
    if not email:
        return ""
    users = get_user_model()._default_manager
    pk = users.with_email(email).values_list("pk", flat=True).first()
    if pk is not None:
        return f"user:{pk}"
    return "email:" + unicodedata.normalize("NFKC", email.casefold())


def check_login_attempt(request, username):
    """Count one login attempt. TOO_MANY or OVERLONG when it must be refused, else None."""
    if over_limit("login", request, LOGIN_LIMIT, LOGIN_WINDOW):
        return TOO_MANY
    username = username if isinstance(username, str) else ""
    if len(username) > MAX_EMAIL_LENGTH:
        return OVERLONG
    key = account_key(username)
    if key and over_limit("login-email", request, LOGIN_EMAIL_LIMIT, LOGIN_WINDOW, key=key):
        return TOO_MANY
    return None
