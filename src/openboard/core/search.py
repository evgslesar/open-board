from __future__ import annotations

from sqlalchemy import and_, or_, select


def _tables(conn):
    meta = conn.engine._openboard_metadata
    return {
        "boards": meta.tables["sys_boards"],
        "members": meta.tables["sys_board_members"],
        "cards": meta.tables["cards"],
        "comments": meta.tables["comments"],
        "checklists": meta.tables["checklists"],
        "checklist_items": meta.tables["checklist_items"],
    }


def _user_board_ids(conn, user_id: int) -> list[int]:
    members = _tables(conn)["members"]
    return [
        r._mapping["board_id"]
        for r in conn.execute(select(members.c.board_id).where(members.c.user_id == user_id)).all()
    ]


def _like_pattern(query: str) -> str:
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def global_search(conn, user_id: int, query: str, limit: int | None = None) -> dict:
    """Search boards, cards, comments, and checklist items the user can access."""
    q = query.strip()
    if not q:
        return {"query": q, "groups": [], "total": 0}

    board_ids = _user_board_ids(conn, user_id)
    if not board_ids:
        return {"query": q, "groups": [], "total": 0}

    t = _tables(conn)
    pattern = _like_pattern(q)

    def like(col):
        return col.ilike(pattern, escape="\\")

    board_rows = {
        r._mapping["id"]: dict(r._mapping)
        for r in conn.execute(
            select(t["boards"]).where(
                and_(t["boards"].c.id.in_(board_ids), t["boards"].c.archived.is_(False), like(t["boards"].c.name))
            )
        ).all()
    }

    card_rows = conn.execute(
        select(t["cards"], t["boards"].c.name.label("board_name"), t["boards"].c.slug.label("board_slug"))
        .select_from(t["cards"].join(t["boards"], t["cards"].c.board_id == t["boards"].c.id))
        .where(
            and_(
                t["cards"].c.board_id.in_(board_ids),
                t["cards"].c.archived.is_(False),
                t["boards"].c.archived.is_(False),
                or_(like(t["cards"].c.title), like(t["cards"].c.description)),
            )
        )
        .order_by(t["cards"].c.updated_at.desc())
    ).all()

    comment_rows = conn.execute(
        select(
            t["comments"].c.id.label("comment_id"),
            t["comments"].c.body,
            t["comments"].c.created_at,
            t["cards"].c.title.label("card_title"),
            t["cards"].c.id.label("card_id"),
            t["boards"].c.name.label("board_name"),
            t["boards"].c.slug.label("board_slug"),
            t["boards"].c.id.label("board_id"),
        )
        .select_from(
            t["comments"]
            .join(t["cards"], t["comments"].c.card_id == t["cards"].c.id)
            .join(t["boards"], t["cards"].c.board_id == t["boards"].c.id)
        )
        .where(
            and_(
                t["cards"].c.board_id.in_(board_ids),
                t["cards"].c.archived.is_(False),
                t["boards"].c.archived.is_(False),
                like(t["comments"].c.body),
            )
        )
        .order_by(t["comments"].c.created_at.desc())
    ).all()

    checklist_rows = conn.execute(
        select(
            t["checklist_items"].c.id,
            t["checklist_items"].c.text,
            t["cards"].c.id.label("card_id"),
            t["cards"].c.title.label("card_title"),
            t["boards"].c.name.label("board_name"),
            t["boards"].c.slug.label("board_slug"),
            t["boards"].c.id.label("board_id"),
        )
        .select_from(
            t["checklist_items"]
            .join(t["checklists"], t["checklist_items"].c.checklist_id == t["checklists"].c.id)
            .join(t["cards"], t["checklists"].c.card_id == t["cards"].c.id)
            .join(t["boards"], t["cards"].c.board_id == t["boards"].c.id)
        )
        .where(
            and_(
                t["cards"].c.board_id.in_(board_ids),
                t["cards"].c.archived.is_(False),
                t["boards"].c.archived.is_(False),
                like(t["checklist_items"].c.text),
            )
        )
        .order_by(t["checklist_items"].c.id.desc())
    ).all()

    groups: dict[int, dict] = {}

    def ensure_group(board_id: int, board_name: str, board_slug: str) -> dict:
        if board_id not in groups:
            groups[board_id] = {
                "board_id": board_id,
                "board_name": board_name,
                "board_slug": board_slug,
                "results": [],
            }
        return groups[board_id]

    total = 0

    for board_id, board in board_rows.items():
        if limit is not None and total >= limit:
            break
        group = ensure_group(board_id, board["name"], board["slug"])
        group["results"].append({
            "type": "board",
            "id": board_id,
            "title": board["name"],
            "subtitle": board.get("description") or "",
            "url": f"/boards/{board['slug']}",
        })
        total += 1

    for row in card_rows:
        if limit is not None and total >= limit:
            break
        m = row._mapping
        group = ensure_group(m["board_id"], m["board_name"], m["board_slug"])
        subtitle = m["description"] or ""
        if subtitle and len(subtitle) > 120:
            subtitle = subtitle[:117] + "..."
        group["results"].append({
            "type": "card",
            "id": m["id"],
            "title": m["title"],
            "subtitle": subtitle,
            "url": f"/boards/{m['board_slug']}/cards/{m['id']}",
        })
        total += 1

    for row in comment_rows:
        if limit is not None and total >= limit:
            break
        m = row._mapping
        body = m["body"] or ""
        if len(body) > 120:
            body = body[:117] + "..."
        group = ensure_group(m["board_id"], m["board_name"], m["board_slug"])
        group["results"].append({
            "type": "comment",
            "id": m["comment_id"],
            "title": body,
            "subtitle": f"on «{m['card_title']}»",
            "url": f"/boards/{m['board_slug']}/cards/{m['card_id']}",
        })
        total += 1

    for row in checklist_rows:
        if limit is not None and total >= limit:
            break
        m = row._mapping
        group = ensure_group(m["board_id"], m["board_name"], m["board_slug"])
        group["results"].append({
            "type": "checklist_item",
            "id": m["id"],
            "title": m["text"],
            "subtitle": f"on «{m['card_title']}»",
            "url": f"/boards/{m['board_slug']}/cards/{m['card_id']}",
        })
        total += 1

    sorted_groups = sorted(groups.values(), key=lambda g: g["board_name"].lower())
    return {"query": q, "groups": sorted_groups, "total": total}
