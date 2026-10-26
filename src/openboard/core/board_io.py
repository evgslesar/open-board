from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime
from typing import Any

from sqlalchemy import and_, select
from sqlalchemy.engine import Connection

from openboard.core.naming import unique_slug
from openboard.core.schema import utcnow

EXPORT_VERSION = 1


def _table(connection: Connection, name: str):
    return connection.engine._openboard_metadata.tables[name]


def _serialize_value(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value


def export_board_json(conn: Connection, board_id: int) -> dict:
    """Export a board and its structure as a portable JSON document."""
    boards = _table(conn, "sys_boards")
    columns = _table(conn, "columns")
    labels = _table(conn, "labels")
    cards = _table(conn, "cards")
    card_labels = _table(conn, "card_labels")
    checklists = _table(conn, "checklists")
    checklist_items = _table(conn, "checklist_items")
    comments = _table(conn, "comments")
    attachments = _table(conn, "attachments")
    users = _table(conn, "sys_users")

    board_row = conn.execute(select(boards).where(boards.c.id == board_id).limit(1)).first()
    if board_row is None:
        raise ValueError("Board not found")

    board = dict(board_row._mapping)
    col_rows = conn.execute(
        select(columns)
        .where(and_(columns.c.board_id == board_id, columns.c.archived == False))  # noqa: E712
        .order_by(columns.c.position)
    ).all()
    label_rows = conn.execute(
        select(labels).where(labels.c.board_id == board_id).order_by(labels.c.position)
    ).all()
    card_rows = conn.execute(
        select(cards)
        .where(and_(cards.c.board_id == board_id, cards.c.archived == False))  # noqa: E712
        .order_by(cards.c.position)
    ).all()

    col_index = {c._mapping["id"]: idx for idx, c in enumerate(col_rows)}
    label_by_id = {row._mapping["id"]: row._mapping["name"] for row in label_rows}

    card_ids = [c._mapping["id"] for c in card_rows]
    labels_by_card: dict[int, list[str]] = {}
    if card_ids:
        for cl in conn.execute(
            select(card_labels).where(card_labels.c.card_id.in_(card_ids))
        ).all():
            name = label_by_id.get(cl._mapping["label_id"])
            if name:
                labels_by_card.setdefault(cl._mapping["card_id"], []).append(name)

    assignee_emails: dict[int, str] = {}
    assignee_ids = {c._mapping["assigned_to"] for c in card_rows if c._mapping["assigned_to"]}
    if assignee_ids:
        for u in conn.execute(
            select(users.c.id, users.c.email).where(users.c.id.in_(assignee_ids))
        ).all():
            assignee_emails[u._mapping["id"]] = u._mapping["email"]

    checklists_by_card: dict[int, list[dict]] = {}
    if card_ids:
        cl_rows = conn.execute(
            select(checklists).where(checklists.c.card_id.in_(card_ids)).order_by(checklists.c.position)
        ).all()
        cl_ids = [r._mapping["id"] for r in cl_rows]
        items_by_cl: dict[int, list[dict]] = {}
        if cl_ids:
            for item in conn.execute(
                select(checklist_items)
                .where(checklist_items.c.checklist_id.in_(cl_ids))
                .order_by(checklist_items.c.position)
            ).all():
                items_by_cl.setdefault(item._mapping["checklist_id"], []).append({
                    "text": item._mapping["text"],
                    "checked": item._mapping["checked"],
                    "position": item._mapping["position"],
                })
        for cl in cl_rows:
            m = cl._mapping
            checklists_by_card.setdefault(m["card_id"], []).append({
                "title": m["title"],
                "position": m["position"],
                "items": items_by_cl.get(m["id"], []),
            })

    comments_by_card: dict[int, list[dict]] = {}
    if card_ids:
        for cm in conn.execute(
            select(comments, users.c.email.label("author_email"))
            .outerjoin(users, comments.c.user_id == users.c.id)
            .where(comments.c.card_id.in_(card_ids))
            .order_by(comments.c.created_at)
        ).all():
            m = cm._mapping
            comments_by_card.setdefault(m["card_id"], []).append({
                "body": m["body"],
                "author_email": m.get("author_email"),
                "created_at": _serialize_value(m["created_at"]),
            })

    attachments_by_card: dict[int, list[dict]] = {}
    if card_ids:
        for att in conn.execute(
            select(attachments).where(attachments.c.card_id.in_(card_ids)).order_by(attachments.c.created_at)
        ).all():
            m = att._mapping
            attachments_by_card.setdefault(m["card_id"], []).append({
                "filename": m["filename"],
                "mime_type": m["mime_type"],
                "size_bytes": m["file_size"],
                "is_image": m["is_image"],
            })

    exported_cards = []
    for card in card_rows:
        m = dict(card._mapping)
        cid = m["id"]
        exported_cards.append({
            "column_index": col_index.get(m["column_id"], 0),
            "title": m["title"],
            "description": m["description"],
            "position": m["position"],
            "priority": m["priority"],
            "due_date": _serialize_value(m["due_date"]),
            "assignee_email": assignee_emails.get(m["assigned_to"]),
            "completed": m["completed"],
            "labels": labels_by_card.get(cid, []),
            "checklists": checklists_by_card.get(cid, []),
            "comments": comments_by_card.get(cid, []),
            "attachments": attachments_by_card.get(cid, []),
        })

    return {
        "version": EXPORT_VERSION,
        "exported_at": utcnow().isoformat(),
        "board": {
            "name": board["name"],
            "description": board["description"],
            "background_color": board["background_color"],
            "voting_enabled": bool(board.get("voting_enabled")),
            "card_aging_enabled": bool(board.get("card_aging_enabled")),
        },
        "columns": [
            {
                "name": c._mapping["name"],
                "position": c._mapping["position"],
                "color": c._mapping["color"],
                "wip_limit": c._mapping["wip_limit"],
            }
            for c in col_rows
        ],
        "labels": [
            {
                "name": row._mapping["name"],
                "color": row._mapping["color"],
                "position": row._mapping["position"],
            }
            for row in label_rows
        ],
        "cards": exported_cards,
    }


def export_board_csv(conn: Connection, board_id: int) -> str:
    """Export board cards as CSV (main fields only)."""
    data = export_board_json(conn, board_id)
    columns = data["columns"]
    col_names = [c["name"] for c in columns]

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "title", "column", "priority", "due_date", "assignee_email",
        "completed", "labels", "description",
    ])
    for card in data["cards"]:
        col_name = col_names[card["column_index"]] if card["column_index"] < len(col_names) else ""
        writer.writerow([
            _csv_safe(card["title"]),
            _csv_safe(col_name),
            card["priority"],
            card.get("due_date") or "",
            _csv_safe(card.get("assignee_email") or ""),
            "yes" if card.get("completed") else "no",
            _csv_safe("; ".join(card.get("labels") or [])),
            _csv_safe(card.get("description") or ""),
        ])
    return buf.getvalue()


_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe(value: str) -> str:
    """Neutralize spreadsheet formulas (CSV injection) in user-provided text."""
    if value and value.startswith(_CSV_FORMULA_PREFIXES):
        return "'" + value
    return value


_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _list_of_dicts(value: Any, what: str) -> list[dict]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
        raise ValueError(f"Invalid import file: '{what}' must be a list of objects")
    return value


def _text(value: Any, max_len: int, *, required: str | None = None) -> str | None:
    if value is None or value == "":
        if required:
            raise ValueError(f"Invalid import file: {required} is required")
        return None
    if not isinstance(value, str):
        raise ValueError("Invalid import file: text field has a wrong type")
    value = value.strip()
    if not value and required:
        raise ValueError(f"Invalid import file: {required} is required")
    return value[:max_len] or None


def _int(value: Any, default: int, *, lo: int | None = None, hi: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    if lo is not None and value < lo:
        return default
    if hi is not None and value > hi:
        return default
    return value


def _color(value: Any, default: str | None) -> str | None:
    return value if isinstance(value, str) and _HEX_COLOR_RE.match(value) else default


def import_board_json(
    conn: Connection,
    user_id: int,
    data: dict,
    *,
    name: str | None = None,
) -> tuple[int, str]:
    """Create a board from exported JSON. Returns (board_id, slug).

    Raises ``ValueError`` with a user-facing message for malformed input.
    """
    if not isinstance(data, dict):
        raise ValueError("Invalid import file")
    if data.get("version", 1) != EXPORT_VERSION:
        raise ValueError("Unsupported export version")

    board_info = data.get("board") or {}
    if not isinstance(board_info, dict):
        raise ValueError("Invalid import file")
    raw_name = name or board_info.get("name") or "Imported Board"
    board_name = _text(raw_name, 255, required="Board name")
    cols_in = _list_of_dicts(data.get("columns"), "columns")
    labels_in = _list_of_dicts(data.get("labels"), "labels")
    cards_in = _list_of_dicts(data.get("cards"), "cards")

    slug = unique_slug(conn, board_name)
    boards = _table(conn, "sys_boards")
    members = _table(conn, "sys_board_members")
    columns = _table(conn, "columns")
    labels = _table(conn, "labels")
    cards = _table(conn, "cards")
    card_labels = _table(conn, "card_labels")
    checklists = _table(conn, "checklists")
    checklist_items = _table(conn, "checklist_items")
    comments = _table(conn, "comments")
    users = _table(conn, "sys_users")

    result = conn.execute(boards.insert().values(
        name=board_name,
        slug=slug,
        description=_text(board_info.get("description"), 10_000),
        position=0,
        background_color=_color(board_info.get("background_color"), None),
        voting_enabled=bool(board_info.get("voting_enabled")),
        card_aging_enabled=bool(board_info.get("card_aging_enabled")),
        created_by=user_id,
    ))
    board_id = result.inserted_primary_key[0]
    conn.execute(members.insert().values(board_id=board_id, user_id=user_id, role="owner"))

    col_ids: list[int] = []
    for col in cols_in:
        r = conn.execute(columns.insert().values(
            board_id=board_id,
            name=_text(col.get("name"), 255, required="Column name"),
            position=_int(col.get("position"), len(col_ids)),
            color=_color(col.get("color"), "#6B7280"),
            wip_limit=_int(col.get("wip_limit"), None, lo=1) if col.get("wip_limit") else None,
        ))
        col_ids.append(r.inserted_primary_key[0])

    label_ids_by_name: dict[str, int] = {}
    for label in labels_in:
        label_name = _text(label.get("name"), 100, required="Label name")
        r = conn.execute(labels.insert().values(
            board_id=board_id,
            name=label_name,
            color=_color(label.get("color"), "#3B82F6"),
            position=_int(label.get("position"), len(label_ids_by_name)),
        ))
        label_ids_by_name[label_name] = r.inserted_primary_key[0]

    # The importing user is the only member of the new board, so only cards
    # assigned to them keep their assignee; assigning other users would give
    # them cards on a board they cannot see.
    importer_row = conn.execute(
        select(users.c.email).where(users.c.id == user_id).limit(1)
    ).first()
    importer_email = importer_row._mapping["email"] if importer_row else None

    for card in cards_in:
        col_idx = _int(card.get("column_index"), 0, lo=0)
        column_id = (
            col_ids[col_idx] if col_idx < len(col_ids) else (col_ids[0] if col_ids else None)
        )
        if column_id is None:
            continue

        due_raw = card.get("due_date")
        try:
            due_date = date.fromisoformat(due_raw) if due_raw else None
        except (TypeError, ValueError):
            due_date = None

        r = conn.execute(cards.insert().values(
            board_id=board_id,
            column_id=column_id,
            title=_text(card.get("title"), 500, required="Card title"),
            description=_text(card.get("description"), 100_000),
            position=_int(card.get("position"), 0),
            priority=_int(card.get("priority"), 0, lo=0, hi=4),
            due_date=due_date,
            assigned_to=(
                user_id
                if importer_email and card.get("assignee_email") == importer_email
                else None
            ),
            completed=bool(card.get("completed")),
            created_by=user_id,
        ))
        card_id = r.inserted_primary_key[0]

        card_label_names = card.get("labels") or []
        if isinstance(card_label_names, list):
            seen: set[int] = set()
            for label_name in card_label_names:
                lid = label_ids_by_name.get(label_name) if isinstance(label_name, str) else None
                if lid and lid not in seen:
                    seen.add(lid)
                    conn.execute(card_labels.insert().values(card_id=card_id, label_id=lid))

        for cl in _list_of_dicts(card.get("checklists"), "checklists"):
            cl_r = conn.execute(checklists.insert().values(
                card_id=card_id,
                title=_text(cl.get("title"), 255) or "Checklist",
                position=_int(cl.get("position"), 0),
            ))
            cl_id = cl_r.inserted_primary_key[0]
            for item in _list_of_dicts(cl.get("items"), "checklist items"):
                item_text = _text(item.get("text"), 500)
                if not item_text:
                    continue
                conn.execute(checklist_items.insert().values(
                    checklist_id=cl_id,
                    text=item_text,
                    checked=bool(item.get("checked")),
                    position=_int(item.get("position"), 0),
                ))

        for cm in _list_of_dicts(card.get("comments"), "comments"):
            body = _text(cm.get("body"), 100_000)
            if not body:
                continue
            # Comments are attributed to the importing user (an import file
            # must not be able to post as someone else); the original author
            # is kept as a note.
            author_email = cm.get("author_email")
            if isinstance(author_email, str) and author_email and author_email != importer_email:
                body = f"[{author_email[:255]}] {body}"
            conn.execute(comments.insert().values(
                card_id=card_id,
                user_id=user_id,
                body=body,
            ))

    return board_id, slug
