from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    database_url: str
    app_name: str = "Open Board"
    data_dir: Path = Path("data")
    backup_dir: Path = Path("backups")
    upload_dir: Path = Path("uploads")
    max_upload_size: int = 10 * 1024 * 1024  # 10 MB
    secret_key: str = ""
    default_locale: str = "en"
    available_locales: tuple[str, ...] = ("en", "ru")
    locales_dir: str = ""


def get_settings() -> Settings:
    database_url = os.getenv("OPENBOARD_DATABASE_URL", "sqlite:///data/open_board.db")
    secret_key = os.getenv("OPENBOARD_SECRET_KEY") or _read_or_create_secret_key()
    upload_dir = Path(os.getenv("OPENBOARD_UPLOAD_DIR", "uploads"))
    default_locale = os.getenv("OPENBOARD_DEFAULT_LOCALE", "en")
    locales_dir = os.getenv("OPENBOARD_LOCALES_DIR", "")
    return Settings(
        database_url=database_url,
        secret_key=secret_key,
        upload_dir=upload_dir,
        default_locale=default_locale,
        locales_dir=locales_dir,
    )


def _read_or_create_secret_key() -> str:
    path = Path("data") / ".secret_key"
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_urlsafe(48)
    path.write_text(key, encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return key
