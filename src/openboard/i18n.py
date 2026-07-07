"""Internationalization — gettext catalog loading and compilation.

Mirrors the pattern used by open-tracker: GNU gettext catalogs under
``locales/<locale>/LC_MESSAGES/messages.{po,mo}``, with a per-request
``_(text)`` callable bound to the chosen locale.

English is the source language: msgids in templates/code are English
strings, and ``en`` falls back to :class:`gettext.NullTranslations`
(returns the msgid unchanged). Only ``ru`` ships a translation catalog.
"""
from __future__ import annotations

import gettext
from pathlib import Path

from openboard.config import get_settings

_TRANSLATIONS: dict[str, gettext.NullTranslations] = {}
_DEFAULT_DOMAIN = "messages"


def locales_dir() -> Path:
    """Absolute path to the ``locales`` directory at the project root.

    Resolved relative to this module so it works regardless of the
    process working directory (uvicorn may be launched from elsewhere).
    """
    env_path = get_settings().locales_dir
    if env_path:
        path = Path(env_path)
        return path if path.is_absolute() else (Path.cwd() / path)
    # src/openboard/i18n.py -> project root / locales
    return Path(__file__).resolve().parent.parent.parent / "locales"


def get_translation(locale: str) -> gettext.NullTranslations:
    """Return a GNUTranslations for ``locale``, falling back to NullTranslations."""
    if locale in _TRANSLATIONS:
        return _TRANSLATIONS[locale]

    directory = locales_dir()
    try:
        translation = gettext.translation(
            _DEFAULT_DOMAIN, localedir=str(directory), languages=[locale]
        )
    except (FileNotFoundError, OSError):
        translation = gettext.NullTranslations()
    _TRANSLATIONS[locale] = translation
    return translation


def gettext_for(locale: str):
    """Return a callable ``_(text)`` bound to the given locale."""
    return get_translation(locale).gettext


def supported_locales() -> tuple[str, ...]:
    return get_settings().available_locales


def default_locale() -> str:
    return get_settings().default_locale


def normalize_locale(locale: str | None) -> str:
    """Normalize an Accept-Language / cookie value to a supported locale."""
    settings = get_settings()
    if not locale:
        return settings.default_locale
    short = locale.replace("-", "_").split("_")[0].lower()
    if short in settings.available_locales:
        return short
    return settings.default_locale


def compile_translation_catalogs() -> int:
    """Compile gettext ``.po`` files into ``.mo`` catalogs.

    Returns the number of catalogs compiled. Invalidates the in-memory
    translation cache so freshly compiled catalogs are picked up.
    """
    from babel.messages.mofile import write_mo
    from babel.messages.pofile import read_po

    directory = locales_dir()
    if not directory.exists():
        return 0

    count = 0
    for po_path in directory.glob("*/LC_MESSAGES/messages.po"):
        with open(po_path, "rb") as f:
            catalog = read_po(f)
        mo_path = po_path.with_suffix(".mo")
        with open(mo_path, "wb") as f:
            write_mo(f, catalog)
        count += 1
        _TRANSLATIONS.pop(po_path.parent.parent.name, None)
    return count
