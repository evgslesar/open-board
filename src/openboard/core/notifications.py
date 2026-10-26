from __future__ import annotations

import re

from sqlalchemy import and_, desc, func, select

from openboard.core.schema import utcnow


def _meta(conn):
    return conn.engine._openboard_metadata.tables


def _skip(user_id: int, actor_id: int | None) -> bool:
    return actor_id is not None and user_id == actor_id


def create_notification(
    conn,
    *,
    user_id: int,
    ntype: str,
    actor_id: int | None = None,
    board_id: int | None = None,
    card_id: int | None = None,
    comment_id: int | None = None,
    text: str | None = None,
) -> None:
    if _skip(user_id, actor_id):
        return
    notif = _meta(conn)["notifications"]
    conn.execute(
        notif.insert().values(
            user_id=user_id,
            type=ntype,
            actor_id=actor_id,
            board_id=board_id,
            card_id=card_id,
            comment_id=comment_id,
            text=text,
        )
    )


def ensure_card_watcher(conn, card_id: int, user_id: int) -> None:
    cw = _meta(conn)["card_watchers"]
    exists = conn.execute(
        select(cw.c.user_id).where(and_(cw.c.card_id == card_id, cw.c.user_id == user_id)).limit(1)
    ).first()
    if exists is None:
        conn.execute(cw.insert().values(card_id=card_id, user_id=user_id))


def remove_card_watcher(conn, card_id: int, user_id: int) -> None:
    cw = _meta(conn)["card_watchers"]
    conn.execute(cw.delete().where(and_(cw.c.card_id == card_id, cw.c.user_id == user_id)))


def is_watching_card(conn, card_id: int, user_id: int) -> bool:
    cw = _meta(conn)["card_watchers"]
    return conn.execute(
        select(cw.c.user_id).where(and_(cw.c.card_id == card_id, cw.c.user_id == user_id)).limit(1)
    ).first() is not None


def ensure_board_watcher(conn, board_id: int, user_id: int) -> None:
    bw = _meta(conn)["board_watchers"]
    exists = conn.execute(
        select(bw.c.user_id).where(and_(bw.c.board_id == board_id, bw.c.user_id == user_id)).limit(1)
    ).first()
    if exists is None:
        conn.execute(bw.insert().values(board_id=board_id, user_id=user_id))


def remove_board_watcher(conn, board_id: int, user_id: int) -> None:
    bw = _meta(conn)["board_watchers"]
    conn.execute(bw.delete().where(and_(bw.c.board_id == board_id, bw.c.user_id == user_id)))


def is_watching_board(conn, board_id: int, user_id: int) -> bool:
    bw = _meta(conn)["board_watchers"]
    return conn.execute(
        select(bw.c.user_id).where(and_(bw.c.board_id == board_id, bw.c.user_id == user_id)).limit(1)
    ).first() is not None


def get_card_watchers(conn, card_id: int) -> list[dict]:
    cw = _meta(conn)["card_watchers"]
    users = _meta(conn)["sys_users"]
    rows = conn.execute(
        select(users.c.id, users.c.name, users.c.avatar_color)
        .select_from(cw.join(users, cw.c.user_id == users.c.id))
        .where(cw.c.card_id == card_id)
        .order_by(users.c.name)
    ).all()
    return [dict(r._mapping) for r in rows]


def board_member_users(conn, board_id: int) -> list[dict]:
    members = _meta(conn)["sys_board_members"]
    users = _meta(conn)["sys_users"]
    rows = conn.execute(
        select(users.c.id, users.c.name, users.c.email, users.c.avatar_color)
        .select_from(members.join(users, members.c.user_id == users.c.id))
        .where(members.c.board_id == board_id)
    ).all()
    return [dict(r._mapping) for r in rows]


def find_mentioned_user_ids(conn, body: str, board_id: int) -> set[int]:
    tokens = re.findall(r"@([\w.-]+)", body)
    if not tokens:
        return set()
    members = board_member_users(conn, board_id)
    matched: set[int] = set()
    for token in tokens:
        key = token.lower()
        for member in members:
            name_key = member["name"].lower().replace(" ", "")
            email_key = member["email"].split("@")[0].lower()
            if key in (name_key, email_key):
                matched.add(member["id"])
    return matched


def card_subscriber_ids(conn, card_id: int) -> set[int]:
    """Users to notify about a card: watchers, assignee and creator.

    Only current board members are returned, so people removed from a
    board stop receiving notifications (which include card titles and
    comment snippets) about it.
    """
    cw = _meta(conn)["card_watchers"]
    cards = _meta(conn)["cards"]
    members = _meta(conn)["sys_board_members"]
    card = conn.execute(select(cards).where(cards.c.id == card_id).limit(1)).first()
    if card is None:
        return set()
    m = dict(card._mapping)
    ids = {r._mapping["user_id"] for r in conn.execute(select(cw.c.user_id).where(cw.c.card_id == card_id)).all()}
    if m.get("assigned_to"):
        ids.add(m["assigned_to"])
    if m.get("created_by"):
        ids.add(m["created_by"])
    if not ids:
        return ids
    member_ids = {
        r._mapping["user_id"]
        for r in conn.execute(
            select(members.c.user_id).where(
                and_(members.c.board_id == m["board_id"], members.c.user_id.in_(ids))
            )
        ).all()
    }
    return ids & member_ids


def remove_user_watches_on_board(conn, board_id: int, user_id: int) -> None:
    """Drop a user's board and card watches for ``board_id`` (e.g. on removal)."""
    cw = _meta(conn)["card_watchers"]
    cards = _meta(conn)["cards"]
    remove_board_watcher(conn, board_id, user_id)
    conn.execute(
        cw.delete().where(
            and_(
                cw.c.user_id == user_id,
                cw.c.card_id.in_(select(cards.c.id).where(cards.c.board_id == board_id)),
            )
        )
    )


def _actor_name(conn, actor_id: int | None) -> str:
    if actor_id is None:
        return "Someone"
    users = _meta(conn)["sys_users"]
    row = conn.execute(select(users.c.name).where(users.c.id == actor_id).limit(1)).first()
    return row._mapping["name"] if row else "Someone"


def notify_assignment(
    conn, *, assignee_id: int, actor_id: int, board_id: int, card_id: int, card_title: str
) -> None:
    actor = _actor_name(conn, actor_id)
    create_notification(
        conn,
        user_id=assignee_id,
        ntype="assignment",
        actor_id=actor_id,
        board_id=board_id,
        card_id=card_id,
        text=f"{actor} assigned you to «{card_title}»",
    )


def notify_mentions(
    conn,
    *,
    body: str,
    board_id: int,
    card_id: int,
    comment_id: int,
    actor_id: int,
    card_title: str,
) -> None:
    actor = _actor_name(conn, actor_id)
    for user_id in find_mentioned_user_ids(conn, body, board_id):
        create_notification(
            conn,
            user_id=user_id,
            ntype="mention",
            actor_id=actor_id,
            board_id=board_id,
            card_id=card_id,
            comment_id=comment_id,
            text=f"{actor} mentioned you in «{card_title}»",
        )


def notify_comment(
    conn,
    *,
    card_id: int,
    comment_id: int,
    actor_id: int,
    board_id: int,
    card_title: str,
    body: str,
) -> None:
    actor = _actor_name(conn, actor_id)
    snippet = body if len(body) <= 80 else body[:77] + "..."
    recipients = card_subscriber_ids(conn, card_id) - {actor_id}
    mentioned = find_mentioned_user_ids(conn, body, board_id)

    comments = _meta(conn)["comments"]
    prior_authors = {
        r._mapping["user_id"]
        for r in conn.execute(
            select(comments.c.user_id)
            .where(and_(comments.c.card_id == card_id, comments.c.id != comment_id))
        ).all()
    }

    for user_id in recipients:
        if user_id in mentioned:
            continue
        if user_id in prior_authors:
            create_notification(
                conn,
                user_id=user_id,
                ntype="comment_reply",
                actor_id=actor_id,
                board_id=board_id,
                card_id=card_id,
                comment_id=comment_id,
                text=f"{actor} replied on «{card_title}»: {snippet}",
            )
        else:
            create_notification(
                conn,
                user_id=user_id,
                ntype="comment",
                actor_id=actor_id,
                board_id=board_id,
                card_id=card_id,
                comment_id=comment_id,
                text=f"{actor} commented on «{card_title}»: {snippet}",
            )


def notify_card_moved(
    conn, *, card_id: int, actor_id: int, board_id: int, card_title: str
) -> None:
    actor = _actor_name(conn, actor_id)
    for user_id in card_subscriber_ids(conn, card_id) - {actor_id}:
        create_notification(
            conn,
            user_id=user_id,
            ntype="card_moved",
            actor_id=actor_id,
            board_id=board_id,
            card_id=card_id,
            text=f"{actor} moved «{card_title}»",
        )


def unread_count(conn, user_id: int) -> int:
    notif = _meta(conn)["notifications"]
    return conn.execute(
        select(func.count()).select_from(notif).where(and_(notif.c.user_id == user_id, notif.c.read.is_(False)))
    ).scalar() or 0


def fetch_notifications(conn, user_id: int, *, limit: int = 50, unread_only: bool = False) -> list[dict]:
    notif = _meta(conn)["notifications"]
    users = _meta(conn)["sys_users"]
    boards = _meta(conn)["sys_boards"]
    cards = _meta(conn)["cards"]

    q = (
        select(
            notif,
            users.c.name.label("actor_name"),
            users.c.avatar_color.label("actor_color"),
            boards.c.slug.label("board_slug"),
            boards.c.name.label("board_name"),
            cards.c.title.label("card_title"),
        )
        .outerjoin(users, notif.c.actor_id == users.c.id)
        .outerjoin(boards, notif.c.board_id == boards.c.id)
        .outerjoin(cards, notif.c.card_id == cards.c.id)
        .where(notif.c.user_id == user_id)
    )
    if unread_only:
        q = q.where(notif.c.read.is_(False))
    q = q.order_by(desc(notif.c.created_at)).limit(limit)

    items = []
    for row in conn.execute(q).all():
        m = dict(row._mapping)
        slug = m.get("board_slug")
        card_id = m.get("card_id")
        m["url"] = f"/boards/{slug}/cards/{card_id}" if slug and card_id else "/notifications"
        m["time_ago"] = m["created_at"].strftime("%d.%m %H:%M")
        items.append(m)
    return items


def mark_notification_read(conn, user_id: int, notification_id: int) -> bool:
    notif = _meta(conn)["notifications"]
    row = conn.execute(
        select(notif.c.id).where(and_(notif.c.id == notification_id, notif.c.user_id == user_id)).limit(1)
    ).first()
    if row is None:
        return False
    conn.execute(
        notif.update().where(notif.c.id == notification_id).values(read=True, read_at=utcnow())
    )
    return True


def mark_all_read(conn, user_id: int) -> None:
    notif = _meta(conn)["notifications"]
    conn.execute(
        notif.update().where(and_(notif.c.user_id == user_id, notif.c.read.is_(False))).values(
            read=True, read_at=utcnow()
        )
    )
