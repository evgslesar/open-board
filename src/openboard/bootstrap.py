from __future__ import annotations

from sqlalchemy import Engine, inspect, text

from openboard.config import get_settings
from openboard.core.board_templates import ensure_builtin_templates
from openboard.core.schema import create_all
from openboard.db import create_db_engine, transaction


def init_engine() -> tuple[Engine, object]:
    """Initialize the database engine and create tables.

    Returns (engine, metadata).
    """
    settings = get_settings()
    engine = create_db_engine(settings.database_url)
    metadata = create_all(engine)
    _ensure_locale_column(engine)
    with transaction(engine) as conn:
        ensure_builtin_templates(conn)
    return engine, metadata


def _ensure_locale_column(engine: Engine) -> None:
    """Add the ``locale`` column to ``sys_users`` for pre-existing databases.

    ``create_all`` only creates missing tables, so a column added to the
    schema definition must be back-filled with an explicit ALTER TABLE for
    databases created before the column existed. Idempotent across runs and
    works for both SQLite and PostgreSQL.
    """
    inspector = inspect(engine)
    if "sys_users" not in inspector.get_table_names():
        return
    columns = {col["name"] for col in inspector.get_columns("sys_users")}
    if "locale" in columns:
        return
    with engine.begin() as conn:
        conn.execute(
            text("ALTER TABLE sys_users ADD COLUMN locale VARCHAR(8) NOT NULL DEFAULT 'en'")
        )
