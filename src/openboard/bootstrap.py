from __future__ import annotations

from sqlalchemy import Engine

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
    with transaction(engine) as conn:
        ensure_builtin_templates(conn)
    return engine, metadata
