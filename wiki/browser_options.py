"""Small signed, browser-local preferences. Keep existing cookie names and salts."""

from django.conf import settings
from django.core import signing

AGE = 365 * 86400


def read(request, name, default):
    try:
        value = signing.loads(request.COOKIES[name], salt=name, max_age=AGE)
    except (KeyError, signing.BadSignature):
        return default
    return value if type(value) is type(default) else default


def write(response, name, value, *, compress=False):
    if value is None:
        response.delete_cookie(name, samesite="Lax")
        return
    response.set_cookie(
        name,
        signing.dumps(value, salt=name, compress=compress),
        max_age=AGE,
        secure=settings.SESSION_COOKIE_SECURE,
        httponly=True,
        samesite="Lax",
    )
