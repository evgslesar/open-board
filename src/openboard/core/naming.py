from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.engine import Connection

from openboard.core.schema import utcnow


def _table(connection: Connection, name: str):
    return connection.engine._openboard_metadata.tables[name]


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9\s-]", "", name.lower().strip())
    slug = re.sub(r"[\s_]+", "-", slug)
    slug = re.sub(r"-+", "-", slug).strip("-")
    return slug or "board"


def unique_slug(connection: Connection, name: str) -> str:
    boards = _table(connection, "sys_boards")
    base = slugify(name)
    slug = base
    n = 1
    while connection.execute(
        select(boards.c.id).where(boards.c.slug == slug).limit(1)
    ).first():
        n += 1
        slug = f"{base}-{n}"
    return slug
