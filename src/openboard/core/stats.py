from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import and_, desc, func, select
from sqlalchemy.engine import Connection


def _table(connection: Connection, name: str):
    return connection.engine._openboard_metadata.tables[name]


def _priority_name(priority: int) -> str:
    return {4: "Urgent", 3: "High", 2: "Medium", 1: "Low"}.get(priority, "None")


def _week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _date_labels(start: date, days: int) -> list[str]:
    return [(start + timedelta(days=i)).isoformat() for i in range(days)]


def card_status_summary(conn: Connection, *, board_ids: list[int] | None = None, user_id: int | None = None) -> dict[str, int]:
    cards_t = _table(conn, "cards")
    today = date.today()
    conditions = [cards_t.c.archived.is_(False)]
    if board_ids is not None:
        conditions.append(cards_t.c.board_id.in_(board_ids) if board_ids else cards_t.c.id == -1)
    if user_id is not None:
        conditions.append(cards_t.c.assigned_to == user_id)

    base = and_(*conditions)
    total = conn.execute(select(func.count()).select_from(cards_t).where(base)).scalar() or 0
    completed = conn.execute(
        select(func.count()).select_from(cards_t).where(and_(base, cards_t.c.completed.is_(True)))
    ).scalar() or 0
    overdue = conn.execute(
        select(func.count()).select_from(cards_t).where(
            and_(
                base,
                cards_t.c.completed.is_(False),
                cards_t.c.due_date.isnot(None),
                cards_t.c.due_date < today,
            )
        )
    ).scalar() or 0
    return {
        "total_cards": total,
        "completed": completed,
        "in_progress": total - completed,
        "overdue": overdue,
    }


def cards_by_column(conn: Connection, board_ids: list[int]) -> list[dict[str, Any]]:
    cards_t = _table(conn, "cards")
    columns_t = _table(conn, "columns")
    if not board_ids:
        return []
    rows = conn.execute(
        select(columns_t.c.name, func.count(cards_t.c.id).label("count"))
        .select_from(
            columns_t.outerjoin(
                cards_t,
                and_(cards_t.c.column_id == columns_t.c.id, cards_t.c.archived.is_(False)),
            )
        )
        .where(and_(columns_t.c.board_id.in_(board_ids), columns_t.c.archived.is_(False)))
        .group_by(columns_t.c.id, columns_t.c.name, columns_t.c.position)
        .order_by(columns_t.c.position)
    ).all()
    return [dict(r._mapping) for r in rows]


def cards_by_priority(conn: Connection, board_ids: list[int]) -> list[dict[str, Any]]:
    cards_t = _table(conn, "cards")
    if not board_ids:
        return []
    rows = conn.execute(
        select(cards_t.c.priority, func.count().label("count"))
        .where(and_(cards_t.c.board_id.in_(board_ids), cards_t.c.archived.is_(False)))
        .group_by(cards_t.c.priority)
        .order_by(cards_t.c.priority.desc())
    ).all()
    return [{"priority": r._mapping["priority"], "name": _priority_name(r._mapping["priority"]), "count": r._mapping["count"]} for r in rows]


def cards_by_assignee(conn: Connection, board_ids: list[int]) -> list[dict[str, Any]]:
    cards_t = _table(conn, "cards")
    users_t = _table(conn, "sys_users")
    if not board_ids:
        return []
    rows = conn.execute(
        select(users_t.c.name, users_t.c.avatar_color, func.count(cards_t.c.id).label("count"))
        .select_from(cards_t.join(users_t, cards_t.c.assigned_to == users_t.c.id))
        .where(and_(cards_t.c.board_id.in_(board_ids), cards_t.c.archived.is_(False)))
        .group_by(users_t.c.id, users_t.c.name, users_t.c.avatar_color)
        .order_by(desc("count"))
    ).all()
    return [dict(r._mapping) for r in rows]


def board_progress(conn: Connection, board_id: int) -> dict[str, int]:
    cards_t = _table(conn, "cards")
    total = conn.execute(
        select(func.count()).select_from(cards_t).where(
            and_(cards_t.c.board_id == board_id, cards_t.c.archived.is_(False))
        )
    ).scalar() or 0
    completed = conn.execute(
        select(func.count()).select_from(cards_t).where(
            and_(cards_t.c.board_id == board_id, cards_t.c.archived.is_(False), cards_t.c.completed.is_(True))
        )
    ).scalar() or 0
    return {"total": total, "completed": completed, "open": total - completed}


def avg_cycle_time_days(conn: Connection, *, board_ids: list[int] | None = None, user_id: int | None = None) -> float | None:
    cards_t = _table(conn, "cards")
    conditions = [
        cards_t.c.completed.is_(True),
        cards_t.c.completed_at.isnot(None),
        cards_t.c.archived.is_(False),
    ]
    if board_ids is not None:
        conditions.append(cards_t.c.board_id.in_(board_ids) if board_ids else cards_t.c.id == -1)
    if user_id is not None:
        conditions.append(cards_t.c.assigned_to == user_id)

    rows = conn.execute(
        select(cards_t.c.created_at, cards_t.c.completed_at).where(and_(*conditions))
    ).all()
    if not rows:
        return None
    total_days = 0.0
    for row in rows:
        m = row._mapping
        delta = m["completed_at"] - m["created_at"]
        total_days += delta.total_seconds() / 86400
    return round(total_days / len(rows), 1)


def daily_audit_activity(
    conn: Connection,
    *,
    board_ids: list[int] | None = None,
    user_id: int | None = None,
    days: int = 14,
) -> dict[str, list[Any]]:
    audit = _table(conn, "sys_audit_log")
    start = date.today() - timedelta(days=days - 1)
    conditions = [func.date(audit.c.occurred_at) >= start]
    if board_ids is not None:
        conditions.append(audit.c.board_id.in_(board_ids) if board_ids else audit.c.id == -1)
    if user_id is not None:
        conditions.append(audit.c.user_id == user_id)

    rows = conn.execute(
        select(func.date(audit.c.occurred_at).label("day"), func.count().label("count"))
        .where(and_(*conditions))
        .group_by(func.date(audit.c.occurred_at))
        .order_by(func.date(audit.c.occurred_at))
    ).all()
    counts = {str(r._mapping["day"]): r._mapping["count"] for r in rows}
    labels = _date_labels(start, days)
    return {"labels": labels, "values": [counts.get(label, 0) for label in labels]}


def audit_action_breakdown(
    conn: Connection,
    *,
    board_ids: list[int] | None = None,
    user_id: int | None = None,
) -> dict[str, list[Any]]:
    audit = _table(conn, "sys_audit_log")
    conditions = []
    if board_ids is not None:
        conditions.append(audit.c.board_id.in_(board_ids) if board_ids else audit.c.id == -1)
    if user_id is not None:
        conditions.append(audit.c.user_id == user_id)

    query = select(audit.c.operation, func.count().label("count")).group_by(audit.c.operation).order_by(desc("count"))
    if conditions:
        query = query.where(and_(*conditions))
    rows = conn.execute(query.limit(8)).all()
    return {
        "labels": [r._mapping["operation"] for r in rows],
        "values": [r._mapping["count"] for r in rows],
    }


def weekly_throughput(
    conn: Connection,
    *,
    board_ids: list[int] | None = None,
    user_id: int | None = None,
    weeks: int = 8,
) -> dict[str, list[Any]]:
    cards_t = _table(conn, "cards")
    today = date.today()
    week_starts = [_week_start(today - timedelta(weeks=weeks - 1 - i)) for i in range(weeks)]
    labels = [ws.isoformat() for ws in week_starts]
    created_counts = [0] * weeks
    completed_counts = [0] * weeks

    conditions = []
    if board_ids is not None:
        conditions.append(cards_t.c.board_id.in_(board_ids) if board_ids else cards_t.c.id == -1)
    if user_id is not None:
        conditions.append(cards_t.c.assigned_to == user_id)

    created_rows = conn.execute(
        select(cards_t.c.created_at).where(and_(*(conditions + [cards_t.c.created_at.isnot(None)])) if conditions else cards_t.c.created_at.isnot(None))
    ).all()
    for row in created_rows:
        d = row._mapping["created_at"].date()
        ws = _week_start(d)
        if ws in week_starts:
            created_counts[week_starts.index(ws)] += 1

    completed_rows = conn.execute(
        select(cards_t.c.completed_at).where(
            and_(
                *(conditions + [cards_t.c.completed.is_(True), cards_t.c.completed_at.isnot(None)])
            ) if conditions else and_(cards_t.c.completed.is_(True), cards_t.c.completed_at.isnot(None))
        )
    ).all()
    for row in completed_rows:
        d = row._mapping["completed_at"].date()
        ws = _week_start(d)
        if ws in week_starts:
            completed_counts[week_starts.index(ws)] += 1

    return {"labels": labels, "created": created_counts, "completed": completed_counts}


def board_cfd_data(conn: Connection, board_id: int, days: int = 14) -> dict[str, Any]:
    columns_t = _table(conn, "columns")
    cards_t = _table(conn, "cards")
    audit = _table(conn, "sys_audit_log")

    columns = [
        dict(r._mapping)
        for r in conn.execute(
            select(columns_t.c.id, columns_t.c.name)
            .where(and_(columns_t.c.board_id == board_id, columns_t.c.archived.is_(False)))
            .order_by(columns_t.c.position)
        ).all()
    ]
    if not columns:
        return {"labels": [], "datasets": []}

    start = date.today() - timedelta(days=days - 1)
    labels = _date_labels(start, days)

    card_state: dict[int, int] = {}
    for row in conn.execute(
        select(cards_t.c.id, cards_t.c.column_id).where(
            and_(cards_t.c.board_id == board_id, cards_t.c.archived.is_(False))
        )
    ).all():
        card_state[row._mapping["id"]] = row._mapping["column_id"]

    col_ids_by_name = {c["name"]: c["id"] for c in columns}

    # (day, operation, card_id, new_col_id, old_col_id)
    events: list[tuple[date, str, int, int | None, int | None]] = []
    for row in conn.execute(
        select(audit.c.occurred_at, audit.c.operation, audit.c.object_id, audit.c.after_json)
        .where(
            and_(
                audit.c.board_id == board_id,
                audit.c.object_type == "card",
                func.date(audit.c.occurred_at) >= start,
            )
        )
        .order_by(audit.c.occurred_at)
    ).all():
        m = row._mapping
        op = m["operation"]
        card_id = m["object_id"]
        if card_id is None:
            continue
        day = m["occurred_at"].date() if isinstance(m["occurred_at"], datetime) else m["occurred_at"]
        if op in ("created card", "moved card"):
            after = json.loads(m["after_json"]) if m.get("after_json") else {}
            col_id = after.get("column_id")
            # Newer entries store the source column id; older ones only the name.
            old_col_id = after.get("from_column_id") or col_ids_by_name.get(
                after.get("from_column")
            )
            if col_id:
                events.append((day, op, card_id, col_id, old_col_id))
        elif op in ("deleted card", "archived card"):
            events.append((day, op, card_id, None, None))

    # Reconstruct the state at the window start by undoing the recorded
    # events on top of the current state, walking backwards in time.
    # Otherwise cards created during the window would be counted on days
    # before they existed.
    state_at_start = dict(card_state)
    for _day, op, cid, _new_col, old_col_id in reversed(events):
        if op == "created card":
            state_at_start.pop(cid, None)
        elif op == "moved card" and old_col_id is not None:
            state_at_start[cid] = old_col_id
        # deleted/archived cards cannot be placed back into a column
        # reliably, so they are left out (approximation).

    datasets = []
    for col in columns:
        counts = []
        state = dict(state_at_start)
        event_idx = 0
        for label in labels:
            day = date.fromisoformat(label)
            while event_idx < len(events) and events[event_idx][0] <= day:
                _, _op, cid, col_id, _old = events[event_idx]
                if col_id is None:
                    state.pop(cid, None)
                else:
                    state[cid] = col_id
                event_idx += 1
            counts.append(sum(1 for cid, ccol in state.items() if ccol == col["id"]))
        datasets.append({"label": col["name"], "data": counts})

    return {"labels": labels, "datasets": datasets}


def build_chart_payload(
    conn: Connection,
    *,
    board_ids: list[int] | None = None,
    board_id: int | None = None,
    user_id: int | None = None,
) -> dict[str, Any]:
    if board_id is not None:
        ids = [board_id]
    else:
        ids = board_ids or []

    payload: dict[str, Any] = {
        "summary": card_status_summary(conn, board_ids=ids, user_id=user_id),
        "daily_activity": daily_audit_activity(conn, board_ids=ids, user_id=user_id),
        "action_breakdown": audit_action_breakdown(conn, board_ids=ids, user_id=user_id),
        "throughput_weekly": weekly_throughput(conn, board_ids=ids, user_id=user_id),
        "avg_cycle_time_days": avg_cycle_time_days(conn, board_ids=ids, user_id=user_id),
        "by_column": cards_by_column(conn, ids),
        "by_priority": cards_by_priority(conn, ids),
        "by_assignee": cards_by_assignee(conn, ids),
    }
    if board_id is not None:
        payload["board_progress"] = board_progress(conn, board_id)
        payload["cfd"] = board_cfd_data(conn, board_id)
    return payload
