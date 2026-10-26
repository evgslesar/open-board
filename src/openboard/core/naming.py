from __future__ import annotations

import re
import unicodedata

from sqlalchemy import select
from sqlalchemy.engine import Connection

# Slugs that collide with fixed routes under /boards/ (e.g. GET /boards/new
# renders the "create board" form, so a board with slug "new" would be
# unreachable).
RESERVED_SLUGS = frozenset({"new", "import", "from-template"})

_CYRILLIC_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    "є": "ye", "і": "i", "ї": "yi", "ґ": "g",
}

_MAX_SLUG_LENGTH = 80


def _table(connection: Connection, name: str):
    return connection.engine._openboard_metadata.tables[name]


def slugify(name: str) -> str:
    text = "".join(_CYRILLIC_TRANSLIT.get(ch, ch) for ch in name.lower().strip())
    # Strip accents (é -> e) before dropping the remaining non-ASCII chars.
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9\s_-]", "", text)
    slug = re.sub(r"[\s_]+", "-", slug)
    slug = re.sub(r"-+", "-", slug).strip("-")
    slug = slug[:_MAX_SLUG_LENGTH].rstrip("-")
    return slug or "board"


def unique_slug(connection: Connection, name: str) -> str:
    boards = _table(connection, "sys_boards")
    base = slugify(name)
    slug = base
    n = 1
    while slug in RESERVED_SLUGS or connection.execute(
        select(boards.c.id).where(boards.c.slug == slug).limit(1)
    ).first():
        n += 1
        slug = f"{base}-{n}"
    return slug
