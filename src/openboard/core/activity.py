from __future__ import annotations

import json
from datetime import date
from typing import Any

from sqlalchemy import and_, desc, select
from sqlalchemy.engine import Connection


def _table(connection: Connection, name: str):
    return connection.engine._openboard_metadata.tables[name]


def format_activity_text(entry: dict[str, Any]) -> str:
    operation = entry.get("operation") or ""
    object_type = entry.get("object_type") or ""
    after: dict[str, Any] | None = None
    before: dict[str, Any] | None = None
    if entry.get("after_json"):
        try:
            after = json.loads(entry["after_json"])
        except (json.JSONDecodeError, TypeError):
            after = None
    if entry.get("before_json"):
        try:
            before = json.loads(entry["before_json"])
        except (json.JSONDecodeError, TypeError):
            before = None

    title = (after or before or {}).get("title") or (after or before or {}).get("name") or ""
    if operation == "moved card" and after:
        from_col = after.get("from_column") or "?"
        to_col = after.get("to_column") or "?"
        card_title = after.get("title") or f"card #{entry.get('object_id')}"
        return f'moved "{card_title}" {from_col} → {to_col}'
    if title:
        return f"{operation} {object_type} \"{title}\""
    if object_type:
        return f"{operation} {object_type}"
    return operation


def fetch_activity_entries(
    conn: Connection,
    *,
    board_ids: list[int] | None = None,
    board_id: int | None = None,
    card_id: int | None = None,
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[dict[str, Any]], bool]:
    audit = _table(conn, "sys_audit_log")
    users = _table(conn, "sys_users")
    query = (
        select(
            audit,
            users.c.name.label("actor_name"),
            users.c.avatar_color.label("actor_color"),
        )
        .outerjoin(users, audit.c.user_id == users.c.id)
    )
    if board_id is not None:
        conditions = [audit.c.board_id == board_id]
        if card_id is not None:
            conditions.append(audit.c.object_type == "card")
            conditions.append(audit.c.object_id == card_id)
        query = query.where(and_(*conditions))
    elif board_ids is not None:
        query = query.where(audit.c.board_id.in_(board_ids) if board_ids else audit.c.id == -1)
    else:
        query = query.where(audit.c.id == -1)

    rows = conn.execute(
        query.order_by(desc(audit.c.occurred_at)).offset(offset).limit(limit + 1)
    ).all()
    has_more = len(rows) > limit
    entries: list[dict[str, Any]] = []
    for row in rows[:limit]:
        m = dict(row._mapping)
        entries.append({
            "actor_name": m.get("actor_name") or "System",
            "actor_color": m.get("actor_color") or "#6B7280",
            "operation": m["operation"],
            "object_type": m["object_type"],
            "object_id": m.get("object_id"),
            "occurred_at": m["occurred_at"],
            "after_json": m.get("after_json"),
            "before_json": m.get("before_json"),
            "action_text": format_activity_text(m),
        })
    return entries, has_more


def group_activity_by_day(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: list[dict[str, Any]] = []
    current_day: date | None = None
    for entry in entries:
        day = entry["occurred_at"].date()
        if day != current_day:
            groups.append({"date": day, "entries": []})
            current_day = day
        groups[-1]["entries"].append(entry)
    return groups
