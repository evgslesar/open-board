"""Per-request locale resolution for the web layer.

The locale is selected per request as: cookie ``lang`` → Accept-Language
header → configured default. For authenticated users, the locale stored
on ``sys_users`` is honoured as well (see :func:`select_locale_for_user`).
"""
from __future__ import annotations

from fastapi import Request, Response

from openboard.i18n import gettext_for, normalize_locale

_LANG_COOKIE = "lang"


def select_locale(request: Request) -> str:
    """Pick the locale for a request: cookie > Accept-Language > default."""
    cookie = request.cookies.get(_LANG_COOKIE)
    if cookie:
        return normalize_locale(cookie)
    accept = request.headers.get("accept-language", "")
    return normalize_locale(accept.split(",")[0] if accept else None)


def select_locale_for_user(request: Request, user_locale: str | None) -> str:
    """Like :func:`select_locale`, but a saved user locale wins over the cookie.

    The cookie still wins when explicitly set, so a user can temporarily
    switch language without persisting it.
    """
    if request.cookies.get(_LANG_COOKIE):
        return select_locale(request)
    if user_locale:
        return normalize_locale(user_locale)
    return select_locale(request)


def set_locale_cookie(response: Response, locale: str) -> None:
    response.set_cookie(_LANG_COOKIE, locale, max_age=60 * 60 * 24 * 365, httponly=False)


def translator(locale: str):
    """Return a ``_(text)`` callable for templates and views."""
    return gettext_for(locale)


def get_translator(request: Request, user_locale: str | None = None):
    """Return a ``_`` callable bound to the request's resolved locale.

    Use this in route handlers to translate server-side strings
    (toasts, error messages) before they reach the template.
    """
    if user_locale is not None and not request.cookies.get(_LANG_COOKIE):
        return gettext_for(normalize_locale(user_locale))
    return gettext_for(select_locale(request))
