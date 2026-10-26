from __future__ import annotations

import json
import re
import shutil
from calendar import monthrange
from datetime import date, timedelta
from pathlib import Path
from typing import Annotated
from urllib.parse import quote, urlsplit

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from markupsafe import Markup
from sqlalchemy import and_, desc, func, select
from starlette.middleware.sessions import SessionMiddleware

from openboard.bootstrap import init_engine
from openboard.config import get_settings
from openboard.core.activity import (
    fetch_activity_entries,
    format_activity_text,
    group_activity_by_day,
)
from openboard.core.audit import log_audit
from openboard.core.board_io import export_board_csv, export_board_json, import_board_json
from openboard.core.board_templates import (
    create_board_from_template,
    list_templates,
    save_board_as_template,
)
from openboard.core.comments import render_comment_body
from openboard.core.context import RequestContext
from openboard.core.naming import unique_slug
from openboard.core.notifications import (
    ensure_board_watcher,
    ensure_card_watcher,
    fetch_notifications,
    get_card_watchers,
    is_watching_board,
    is_watching_card,
    mark_all_read,
    mark_notification_read,
    notify_assignment,
    notify_card_moved,
    notify_comment,
    notify_mentions,
    remove_board_watcher,
    remove_card_watcher,
    remove_user_watches_on_board,
    unread_count,
)
from openboard.core.search import global_search
from openboard.core.security import (
    AuthenticationError,
    PermissionDenied,
    assert_not_last_admin,
    authenticate,
    email_exists,
    hash_password,
    load_user_context,
    next_avatar_color,
    require_board_access,
    verify_password,
)
from openboard.core.stats import (
    build_chart_payload,
    card_status_summary,
    cards_by_assignee,
)
from openboard.db import transaction
from openboard.i18n import compile_translation_catalogs, supported_locales
from openboard.web.locale import (
    get_translator,
    select_locale_for_user,
    set_locale_cookie,
    translator,
)


def _table(connection, name: str):
    return connection.engine._openboard_metadata.tables[name]


def _locale_context_processor(request: Request) -> dict:
    """Inject the gettext ``_`` callable, current locale and supported locales
    into every template render. Uses the authenticated user's saved locale when
    present and no explicit cookie override is set.
    """
    user_locale = None
    user_id = request.session.get("user_id")
    if user_id is not None:
        try:
            engine = request.app.state.engine
            with transaction(engine) as conn:
                users = _table(conn, "sys_users")
                row = conn.execute(
                    select(users.c.locale).where(users.c.id == int(user_id)).limit(1)
                ).first()
            if row is not None and "locale" in row._mapping.keys():
                user_locale = row._mapping["locale"]
        except Exception:
            user_locale = None
    locale = select_locale_for_user(request, user_locale)
    return {
        "_": translator(locale),
        "locale": locale,
        "supported_locales": supported_locales(),
    }


templates = Jinja2Templates(
    directory=str(Path(__file__).resolve().parent / "templates"),
    context_processors=[_locale_context_processor],
)
def _tojson_filter(value) -> Markup:
    """Serialize ``value`` to JSON that is safe to embed in HTML.

    ``<``, ``>``, ``&`` and ``'`` are emitted as unicode escapes so user data
    cannot close a ``<script>`` block (``</script>``) or break out of a
    single-quoted HTML attribute.
    """
    dumped = (
        json.dumps(value, ensure_ascii=False, default=str)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("'", "\\u0027")
    )
    return Markup(dumped)


templates.env.filters["tojson"] = _tojson_filter
templates.env.filters["comment_html"] = render_comment_body

_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _valid_color(value: str | None, default: str | None) -> str | None:
    """Return ``value`` if it is a ``#RRGGBB`` color, else ``default``.

    Colors are rendered inside ``style="..."`` attributes, so anything other
    than a strict hex color would allow CSS injection.
    """
    value = (value or "").strip()
    return value if _HEX_COLOR_RE.match(value) else default


def _parse_wip_limit(raw: str | None) -> int | None:
    """Parse a WIP limit form value: a positive integer, otherwise ``None``."""
    try:
        value = int((raw or "").strip())
    except ValueError:
        return None
    return value if value > 0 else None


async def _read_json_object(request: Request) -> dict | None:
    """Parse the request body as a JSON object; ``None`` if invalid or not a dict."""
    try:
        data = json.loads(await request.body())
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


async def current_context(request: Request) -> RequestContext:
    user_id = request.session.get("user_id")
    if user_id is None:
        raise AuthenticationError("Not authenticated")
    engine = request.app.state.engine
    with transaction(engine) as conn:
        return load_user_context(conn, int(user_id))


CurrentContext = Annotated[RequestContext, Depends(current_context)]


def safe_redirect_path(next_path: str | None) -> str:
    """Return ``next_path`` only if it is a same-site relative path.

    Browsers treat ``\\`` like ``/``, so ``/\\evil.com`` is a protocol-relative
    URL pointing at another host; control characters are stripped by browsers
    too. Both are rejected.
    """
    if not next_path or not next_path.startswith("/"):
        return "/"
    if any(ord(ch) < 32 or ch == "\\" for ch in next_path) or next_path.startswith("//"):
        return "/"
    return next_path


def safe_referer_path(request: Request) -> str:
    referer = request.headers.get("referer")
    if not referer:
        return "/"
    parsed = urlsplit(referer)
    if parsed.netloc and parsed.netloc != request.url.netloc:
        return "/"
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    return safe_redirect_path(path)


def _wants_json(request: Request) -> bool:
    """True when the client expects a JSON API response (e.g. fetch from the board UI)."""
    ct = request.headers.get("content-type", "")
    accept = request.headers.get("accept", "")
    return "application/json" in ct or "application/json" in accept


def toast_redirect(path: str, message: str) -> RedirectResponse:
    """Redirect with a toast message surfaced via the ?toast= query parameter."""
    sep = "&" if "?" in path else "?"
    return RedirectResponse(f"{path}{sep}toast={quote(message)}", status_code=303)


def _user_boards(conn, user_id: int, include_archived: bool = False) -> list[dict]:
    boards = _table(conn, "sys_boards")
    members = _table(conn, "sys_board_members")
    columns = _table(conn, "columns")
    cards = _table(conn, "cards")

    board_ids_q = select(members.c.board_id).where(members.c.user_id == user_id)
    board_ids = [r._mapping["board_id"] for r in conn.execute(board_ids_q).all()]
    if not board_ids:
        return []

    q = select(boards).where(boards.c.id.in_(board_ids))
    if not include_archived:
        q = q.where(boards.c.archived.is_(False))
    q = q.order_by(boards.c.position, boards.c.name)
    rows = conn.execute(q).all()
    if not rows:
        return []
    ids = [row._mapping["id"] for row in rows]

    # One grouped query per table instead of two queries per board: this
    # helper feeds the sidebar on nearly every page.
    col_counts = {
        r._mapping["board_id"]: r._mapping["cnt"]
        for r in conn.execute(
            select(columns.c.board_id, func.count().label("cnt"))
            .where(and_(columns.c.board_id.in_(ids), columns.c.archived.is_(False)))
            .group_by(columns.c.board_id)
        ).all()
    }
    card_counts = {
        r._mapping["board_id"]: r._mapping["cnt"]
        for r in conn.execute(
            select(cards.c.board_id, func.count().label("cnt"))
            .where(and_(cards.c.board_id.in_(ids), cards.c.archived.is_(False)))
            .group_by(cards.c.board_id)
        ).all()
    }

    result = []
    for row in rows:
        m = dict(row._mapping)
        m["column_count"] = col_counts.get(m["id"], 0)
        m["card_count"] = card_counts.get(m["id"], 0)
        result.append(m)
    return result


def _user_board_ids(conn, user_id: int) -> list[int]:
    members = _table(conn, "sys_board_members")
    return [
        r._mapping["board_id"]
        for r in conn.execute(select(members.c.board_id).where(members.c.user_id == user_id)).all()
    ]


def _restore_board_ids(conn, user_id: int, is_admin: bool) -> set[int]:
    """Board IDs where the user may restore archived items (owner, or any member if admin)."""
    members = _table(conn, "sys_board_members")
    q = select(members.c.board_id).where(members.c.user_id == user_id)
    if not is_admin:
        q = q.where(members.c.role == "owner")
    return {r._mapping["board_id"] for r in conn.execute(q).all()}


def _dashboard_stats(conn, user_id: int) -> dict:
    cards = _table(conn, "cards")
    today = date.today()
    week_ago = today - timedelta(days=7)

    my_cards = conn.execute(
        select(func.count()).select_from(cards).where(
            and_(cards.c.assigned_to == user_id, cards.c.completed.is_(False), cards.c.archived.is_(False))
        )
    ).scalar() or 0

    overdue = conn.execute(
        select(func.count()).select_from(cards).where(
            and_(
                cards.c.assigned_to == user_id, cards.c.completed.is_(False),
                cards.c.archived.is_(False), cards.c.due_date < today, cards.c.due_date.isnot(None),
            )
        )
    ).scalar() or 0

    completed_week = conn.execute(
        select(func.count()).select_from(cards).where(
            and_(
                cards.c.completed_by == user_id, cards.c.completed.is_(True),
                cards.c.completed_at >= week_ago,
            )
        )
    ).scalar() or 0

    return {"my_cards": my_cards, "overdue": overdue, "completed_week": completed_week}


def _get_board_id(conn, slug: str) -> int:
    boards_t = _table(conn, "sys_boards")
    row = conn.execute(select(boards_t.c.id).where(boards_t.c.slug == slug).limit(1)).first()
    return row._mapping["id"] if row else 0


def _board_members(conn, board_id: int) -> list[dict]:
    members_t = _table(conn, "sys_board_members")
    users_t = _table(conn, "sys_users")
    rows = conn.execute(
        select(users_t.c.id, users_t.c.name, users_t.c.avatar_color)
        .select_from(members_t.join(users_t, members_t.c.user_id == users_t.c.id))
        .where(members_t.c.board_id == board_id)
        .order_by(users_t.c.name)
    ).all()
    return [dict(r._mapping) for r in rows]


def _board_members_full(conn, board_id: int) -> list[dict]:
    """Board members with email and role — used on the board settings page."""
    members_t = _table(conn, "sys_board_members")
    users_t = _table(conn, "sys_users")
    rows = conn.execute(
        select(
            users_t.c.id, users_t.c.name, users_t.c.email, users_t.c.avatar_color,
            members_t.c.role, members_t.c.joined_at,
        )
        .select_from(members_t.join(users_t, members_t.c.user_id == users_t.c.id))
        .where(members_t.c.board_id == board_id)
        .order_by(users_t.c.name)
    ).all()
    return [dict(r._mapping) for r in rows]


def _board_owner_count(conn, board_id: int) -> int:
    members_t = _table(conn, "sys_board_members")
    return conn.execute(
        select(func.count()).select_from(members_t).where(
            and_(members_t.c.board_id == board_id, members_t.c.role == "owner")
        )
    ).scalar() or 0


def _enrich_board_cards(conn, board_id: int, *, card_aging: bool = False) -> tuple[list[dict], list[dict], list[dict]]:
    """Load columns with enriched cards and board labels for a kanban board."""
    columns_t = _table(conn, "columns")
    cards_t = _table(conn, "cards")
    labels_t = _table(conn, "labels")
    users_t = _table(conn, "sys_users")

    cols = conn.execute(
        select(columns_t).where(and_(columns_t.c.board_id == board_id, columns_t.c.archived.is_(False)))
        .order_by(columns_t.c.position)
    ).all()
    all_cards = conn.execute(
        select(cards_t).where(and_(cards_t.c.board_id == board_id, cards_t.c.archived.is_(False)))
        .order_by(cards_t.c.position)
    ).all()
    board_labels = conn.execute(
        select(labels_t).where(labels_t.c.board_id == board_id).order_by(labels_t.c.position)
    ).all()

    cards_by_col: dict[int, list[dict]] = {}
    card_ids: list[int] = []
    for card in all_cards:
        card_ids.append(card._mapping["id"])
        cards_by_col.setdefault(card._mapping["column_id"], []).append(dict(card._mapping))

    card_labels_t = _table(conn, "card_labels")
    cl_map: dict[int, list[dict]] = {}
    label_ids_map: dict[int, list[int]] = {}
    if card_ids:
        for cl in conn.execute(
            select(
                card_labels_t.c.card_id,
                card_labels_t.c.label_id,
                labels_t.c.name.label("label_name"),
                labels_t.c.color.label("label_color"),
            )
            .select_from(card_labels_t.join(labels_t))
            .where(card_labels_t.c.card_id.in_(card_ids))
        ).all():
            m = cl._mapping
            cl_map.setdefault(m["card_id"], []).append({"name": m["label_name"], "color": m["label_color"], "id": m["label_id"]})
            label_ids_map.setdefault(m["card_id"], []).append(m["label_id"])

    assignee_ids = set()
    for col_cards in cards_by_col.values():
        for c in col_cards:
            if c.get("assigned_to"):
                assignee_ids.add(c["assigned_to"])
    assignees = {}
    if assignee_ids:
        for u in conn.execute(
            select(users_t.c.id, users_t.c.name, users_t.c.avatar_color).where(users_t.c.id.in_(assignee_ids))
        ).all():
            m = u._mapping
            assignees[m["id"]] = {"name": m["name"], "color": m["avatar_color"]}

    cl_t2 = _table(conn, "checklists")
    cl_items_t2 = _table(conn, "checklist_items")
    card_cl_counts = {}
    if card_ids:
        for r in conn.execute(
            select(
                cl_t2.c.card_id,
                func.count(cl_items_t2.c.id).label("total"),
                func.sum(cl_items_t2.c.checked).label("done"),
            )
            .select_from(cl_t2.outerjoin(cl_items_t2, cl_t2.c.id == cl_items_t2.c.checklist_id))
            .where(cl_t2.c.card_id.in_(card_ids))
            .group_by(cl_t2.c.card_id)
        ).all():
            card_cl_counts[r._mapping["card_id"]] = {
                "total": r._mapping["total"] or 0,
                "done": r._mapping["done"] or 0,
            }

    votes_t2 = _table(conn, "card_votes")
    card_vote_counts = {}
    if card_ids:
        for r in conn.execute(
            select(votes_t2.c.card_id, func.count().label("cnt"))
            .where(votes_t2.c.card_id.in_(card_ids))
            .group_by(votes_t2.c.card_id)
        ).all():
            card_vote_counts[r._mapping["card_id"]] = r._mapping["cnt"]

    att_t2 = _table(conn, "attachments")
    card_att_counts = {}
    if card_ids:
        for r in conn.execute(
            select(att_t2.c.card_id, func.count().label("cnt"))
            .where(att_t2.c.card_id.in_(card_ids))
            .group_by(att_t2.c.card_id)
        ).all():
            card_att_counts[r._mapping["card_id"]] = r._mapping["cnt"]

    for col_cards in cards_by_col.values():
        for c in col_cards:
            c["labels"] = cl_map.get(c["id"], [])
            c["label_ids"] = label_ids_map.get(c["id"], [])
            c["assignee"] = assignees.get(c.get("assigned_to"))
            c["checklist"] = card_cl_counts.get(c["id"])
            c["votes"] = card_vote_counts.get(c["id"], 0)
            c["attachment_count"] = card_att_counts.get(c["id"], 0)
            # Card aging: mark untouched cards as stale/old to surface neglect.
            c["aging"] = None
            if card_aging and not c.get("completed") and c.get("updated_at"):
                age_days = (date.today() - c["updated_at"].date()).days
                if age_days > 14:
                    c["aging"] = "old"
                elif age_days > 7:
                    c["aging"] = "stale"

    cols_data = []
    for col in cols:
        cd = dict(col._mapping)
        cd["cards"] = cards_by_col.get(cd["id"], [])
        cols_data.append(cd)

    return cols_data, [dict(label._mapping) for label in board_labels], card_ids


def _parse_month(month_str: str | None) -> tuple[int, int]:
    today = date.today()
    if not month_str:
        return today.year, today.month
    try:
        parts = month_str.split("-")
        year, month = int(parts[0]), int(parts[1])
        if not 1 <= month <= 12:
            raise ValueError(f"month out of range: {month}")
        # Keep a margin so the calendar grid (which spills into the
        # neighbouring months) never leaves the range supported by `date`.
        if not 1900 <= year <= 9000:
            raise ValueError(f"year out of range: {year}")
        return year, month
    except (ValueError, IndexError):
        return today.year, today.month


def _month_nav(year: int, month: int) -> tuple[str, str, str]:
    first = date(year, month, 1)
    prev = first - timedelta(days=1)
    if month == 12:
        nxt = date(year + 1, 1, 1)
    else:
        nxt = date(year, month + 1, 1)
    return (
        prev.strftime("%Y-%m"),
        nxt.strftime("%Y-%m"),
        first.strftime("%B %Y"),
    )


def _build_calendar_weeks(year: int, month: int, cards_by_date: dict[date, list], today: date) -> list:
    first = date(year, month, 1)
    last_day = monthrange(year, month)[1]
    last = date(year, month, last_day)
    start = first - timedelta(days=first.weekday())
    end = last + timedelta(days=6 - last.weekday())

    weeks = []
    current = start
    while current <= end:
        week = []
        for _ in range(7):
            week.append({
                "date": current,
                "in_month": current.month == month,
                "is_today": current == today,
                "cards": cards_by_date.get(current, []),
            })
            current += timedelta(days=1)
        weeks.append(week)
    return weeks


def _board_with_access(
    conn, context: RequestContext, slug: str, min_role: str = "viewer"
) -> dict | None:
    from openboard.core.security import require_board_access

    boards_t = _table(conn, "sys_boards")
    row = conn.execute(select(boards_t).where(boards_t.c.slug == slug).limit(1)).first()
    if row is None:
        return None
    board = dict(row._mapping)
    require_board_access(conn, context, board["id"], min_role=min_role)
    return board


def _card_for_board(conn, board_id: int, card_id: int) -> dict | None:
    cards_t = _table(conn, "cards")
    row = conn.execute(
        select(cards_t)
        .where(and_(cards_t.c.id == card_id, cards_t.c.board_id == board_id))
        .limit(1)
    ).first()
    return dict(row._mapping) if row else None


def _column_for_board(conn, board_id: int, column_id: int) -> dict | None:
    columns_t = _table(conn, "columns")
    row = conn.execute(
        select(columns_t)
        .where(
            and_(
                columns_t.c.id == column_id,
                columns_t.c.board_id == board_id,
                columns_t.c.archived.is_(False),
            )
        )
        .limit(1)
    ).first()
    return dict(row._mapping) if row else None


def _comment_for_board(conn, board_id: int, comment_id: int) -> dict | None:
    comments_t = _table(conn, "comments")
    cards_t = _table(conn, "cards")
    row = conn.execute(
        select(comments_t, cards_t.c.board_id.label("board_id"))
        .select_from(comments_t.join(cards_t, comments_t.c.card_id == cards_t.c.id))
        .where(and_(comments_t.c.id == comment_id, cards_t.c.board_id == board_id))
        .limit(1)
    ).first()
    return dict(row._mapping) if row else None


def _attachment_for_board(conn, board_id: int, attachment_id: int) -> dict | None:
    attachments_t = _table(conn, "attachments")
    cards_t = _table(conn, "cards")
    row = conn.execute(
        select(attachments_t, cards_t.c.board_id.label("board_id"))
        .select_from(attachments_t.join(cards_t, attachments_t.c.card_id == cards_t.c.id))
        .where(and_(attachments_t.c.id == attachment_id, cards_t.c.board_id == board_id))
        .limit(1)
    ).first()
    return dict(row._mapping) if row else None


def _checklist_for_board(conn, board_id: int, checklist_id: int) -> dict | None:
    checklists_t = _table(conn, "checklists")
    cards_t = _table(conn, "cards")
    row = conn.execute(
        select(checklists_t, cards_t.c.board_id.label("board_id"))
        .select_from(checklists_t.join(cards_t, checklists_t.c.card_id == cards_t.c.id))
        .where(and_(checklists_t.c.id == checklist_id, cards_t.c.board_id == board_id))
        .limit(1)
    ).first()
    return dict(row._mapping) if row else None


def _activity_context(
    entries: list[dict],
    *,
    has_more: bool,
    offset: int,
    load_more_url: str,
) -> dict:
    today = date.today()
    return {
        "activity_groups": group_activity_by_day(entries),
        "today": today,
        "yesterday": today - timedelta(days=1),
        "has_more": has_more,
        "next_offset": offset + len(entries),
        "load_more_url": load_more_url,
    }


def _stats_template_context(
    conn,
    context: RequestContext,
    *,
    board_ids: list[int],
    chart_data: dict,
    page_title: str = "Statistics",
    page_subtitle: str = "Overview for boards you can access.",
    show_board_progress: bool = False,
    show_cfd: bool = False,
    board_links: list[dict] | None = None,
) -> dict:
    summary = chart_data.get("summary") or card_status_summary(conn, board_ids=board_ids)
    return {
        "context": context,
        "boards": _user_boards(conn, context.user_id),
        "summary": summary,
        "by_assignee": chart_data.get("by_assignee") or cards_by_assignee(conn, board_ids),
        "avg_cycle_time_days": chart_data.get("avg_cycle_time_days"),
        "chart_data": chart_data,
        "page_title": page_title,
        "page_subtitle": page_subtitle,
        "show_board_progress": show_board_progress,
        "show_cfd": show_cfd,
        "board_links": board_links,
    }


def _can_view_user_stats(conn, context: RequestContext, target_user_id: int) -> bool:
    if context.user_id == target_user_id or context.is_admin:
        return True
    members = _table(conn, "sys_board_members")
    my_boards = {
        r._mapping["board_id"]
        for r in conn.execute(select(members.c.board_id).where(members.c.user_id == context.user_id)).all()
    }
    their_boards = {
        r._mapping["board_id"]
        for r in conn.execute(select(members.c.board_id).where(members.c.user_id == target_user_id)).all()
    }
    return bool(my_boards & their_boards)


def _checklist_item_for_board(conn, board_id: int, item_id: int) -> dict | None:
    items_t = _table(conn, "checklist_items")
    checklists_t = _table(conn, "checklists")
    cards_t = _table(conn, "cards")
    row = conn.execute(
        select(items_t, cards_t.c.board_id.label("board_id"), cards_t.c.id.label("card_id"))
        .select_from(
            items_t
            .join(checklists_t, items_t.c.checklist_id == checklists_t.c.id)
            .join(cards_t, checklists_t.c.card_id == cards_t.c.id)
        )
        .where(and_(items_t.c.id == item_id, cards_t.c.board_id == board_id))
        .limit(1)
    ).first()
    return dict(row._mapping) if row else None


def create_app() -> FastAPI:
    settings = get_settings()
    engine, metadata = init_engine()
    compile_translation_catalogs()
    app = FastAPI(title="Open Board")
    app.add_middleware(SessionMiddleware, secret_key=settings.secret_key, same_site="lax")
    app.state.engine = engine
    app.state.metadata = metadata

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        # Attachments are served with the uploader-supplied MIME type, so
        # forbid content sniffing; also disallow framing (clickjacking).
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        return response

    @app.exception_handler(AuthenticationError)
    async def on_auth_error(request: Request, _exc: AuthenticationError):
        # Drop a stale session (e.g. deactivated user) so the login page
        # does not immediately bounce back into the same dead cookie.
        request.session.clear()
        if _wants_json(request):
            return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)
        # Only GET pages make sense to come back to after logging in.
        if request.method != "GET":
            return RedirectResponse("/login", status_code=303)
        next_path = request.url.path
        if request.url.query:
            next_path = f"{next_path}?{request.url.query}"
        return RedirectResponse(f"/login?next={quote(next_path, safe='/')}", status_code=303)

    @app.exception_handler(PermissionDenied)
    async def on_permission_denied(request: Request, exc: PermissionDenied):
        if _wants_json(request):
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=403)
        return templates.TemplateResponse(request, "error.html", {"message": str(exc), "context": None}, status_code=403)

    # --- Auth ---

    @app.get("/login", response_class=HTMLResponse)
    def login_form(request: Request, next: str = "/"):
        return templates.TemplateResponse(
            request, "login.html", {"next": safe_redirect_path(next), "error": None}
        )

    @app.post("/login")
    async def login(request: Request, next: str = "/"):
        form = dict(await request.form())
        # The login form carries ``next`` as a hidden field; the query string
        # is kept as a fallback for direct POSTs.
        next = safe_redirect_path(form.get("next") or next)
        email = form.get("email", "").strip()
        password = form.get("password", "")
        try:
            with transaction(engine) as conn:
                user = authenticate(conn, email, password)
        except AuthenticationError:
            _ = get_translator(request)
            return templates.TemplateResponse(request, "login.html", {"next": next, "error": _("Invalid email or password")}, status_code=401)
        request.session.clear()
        request.session["user_id"] = user["id"]
        # Apply the user's saved locale as a cookie on first login (so the
        # interface matches their preference even if they never switched).
        saved_locale = user.get("locale") if isinstance(user, dict) else None
        if saved_locale and not request.cookies.get("lang"):
            response = RedirectResponse(safe_redirect_path(next), status_code=303)
            set_locale_cookie(response, saved_locale)
            return response
        return RedirectResponse(safe_redirect_path(next), status_code=303)

    @app.post("/logout")
    def logout(request: Request):
        request.session.clear()
        return RedirectResponse("/login", status_code=303)

    @app.get("/set-locale/{locale}")
    def set_locale(request: Request, locale: str):
        from openboard.i18n import normalize_locale

        normalized = normalize_locale(locale)
        referer = safe_referer_path(request)
        # Never bounce back onto the locale endpoint itself (can loop when
        # clients retry /set-locale without a useful Referer).
        if "/set-locale/" in referer:
            referer = "/"
        response = RedirectResponse(referer, status_code=303)
        set_locale_cookie(response, normalized)
        # Persist the choice for authenticated users.
        user_id = request.session.get("user_id")
        if user_id is not None:
            try:
                with transaction(engine) as conn:
                    users = _table(conn, "sys_users")
                    conn.execute(
                        users.update().where(users.c.id == int(user_id)).values(
                            locale=normalized
                        )
                    )
            except Exception:
                pass
        return response

    # --- Dashboard ---

    @app.get("/", response_class=HTMLResponse)
    def dashboard(request: Request, context: CurrentContext):
        with transaction(engine) as conn:
            boards = _user_boards(conn, context.user_id)
            stats = _dashboard_stats(conn, context.user_id)
            board_ids = _user_board_ids(conn, context.user_id)
            audit = _table(conn, "sys_audit_log")
            users = _table(conn, "sys_users")
            recent_query = (
                select(audit, users.c.name.label("actor_name"), users.c.avatar_color.label("actor_color"))
                .outerjoin(users, audit.c.user_id == users.c.id)
            )
            if board_ids:
                recent_query = recent_query.where(audit.c.board_id.in_(board_ids))
            else:
                recent_query = recent_query.where(audit.c.id == -1)
            recent = conn.execute(recent_query.order_by(desc(audit.c.occurred_at)).limit(10)).all()
            recent_activity = []
            for row in recent:
                m = row._mapping
                recent_activity.append({
                    "actor_name": m.get("actor_name") or "System",
                    "actor_color": m.get("actor_color") or "#6B7280",
                    "action_text": format_activity_text(dict(m)),
                    "time_ago": m["occurred_at"].strftime("%d.%m %H:%M"),
                })
        return templates.TemplateResponse(request, "dashboard.html", {
            "boards": boards, "stats": stats, "recent_activity": recent_activity, "context": context,
        })

    # --- Board CRUD ---

    @app.get("/boards/new", response_class=HTMLResponse)
    def board_new_form(request: Request, context: CurrentContext):
        return templates.TemplateResponse(request, "board_form.html", {"board": {}, "is_new": True, "context": context})

    @app.post("/boards/new")
    async def board_create(request: Request, context: CurrentContext):
        _ = get_translator(request, context.locale)
        form = dict(await request.form())
        name = form.get("name", "").strip()
        if not name:
            return templates.TemplateResponse(request, "board_form.html", {"board": {"name": name, "description": form.get("description", "")}, "is_new": True, "error": _("Name required"), "context": context}, status_code=400)
        description = form.get("description", "").strip()
        bg_color = _valid_color(form.get("background_color"), None)
        voting_enabled = form.get("voting_enabled") == "1"
        card_aging_enabled = form.get("card_aging_enabled") == "1"
        with transaction(engine) as conn:
            slug = unique_slug(conn, name)
            boards_t = _table(conn, "sys_boards")
            members_t = _table(conn, "sys_board_members")
            result = conn.execute(boards_t.insert().values(name=name, slug=slug, description=description or None, position=0, background_color=bg_color, voting_enabled=voting_enabled, card_aging_enabled=card_aging_enabled, created_by=context.user_id))
            board_id = result.inserted_primary_key[0]
            conn.execute(members_t.insert().values(board_id=board_id, user_id=context.user_id, role="owner"))
            log_audit(conn, context, "board", "created board", board_id=board_id, object_id=board_id, after={"name": name, "slug": slug})
        return toast_redirect(f"/boards/{slug}", _("Board created"))

    @app.get("/boards/{slug}/edit", response_class=HTMLResponse)
    def board_edit_form(request: Request, slug: str, context: CurrentContext):
        _ = get_translator(request, context.locale)
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="owner")
            if board is None:
                return templates.TemplateResponse(request, "error.html", {"message": _("Board not found"), "context": context}, status_code=404)
            board_members = _board_members_full(conn, board["id"])
        return templates.TemplateResponse(request, "board_form.html", {"board": board, "is_new": False, "context": context, "board_members": board_members})

    @app.post("/boards/{slug}/edit")
    async def board_update(request: Request, slug: str, context: CurrentContext):
        _ = get_translator(request, context.locale)
        form = dict(await request.form())
        name = form.get("name", "").strip()
        description = form.get("description", "").strip()
        bg_color = _valid_color(form.get("background_color"), None)
        voting_enabled = form.get("voting_enabled") == "1"
        card_aging_enabled = form.get("card_aging_enabled") == "1"
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="owner")
            if board is None:
                return templates.TemplateResponse(request, "error.html", {"message": _("Board not found"), "context": context}, status_code=404)
            if not name:
                form_board = {**board, "name": name, "description": description,
                              "background_color": bg_color,
                              "voting_enabled": voting_enabled,
                              "card_aging_enabled": card_aging_enabled}
                return templates.TemplateResponse(request, "board_form.html", {
                    "board": form_board, "is_new": False,
                    "error": _("Name required"), "context": context,
                    "board_members": _board_members_full(conn, board["id"]),
                }, status_code=400)
            boards_t = _table(conn, "sys_boards")
            conn.execute(boards_t.update().where(boards_t.c.id == board["id"]).values(name=name, description=description or None, background_color=bg_color, voting_enabled=voting_enabled, card_aging_enabled=card_aging_enabled))
            log_audit(conn, context, "board", "updated board", board_id=board["id"], object_id=board["id"], after={"name": name})
        return toast_redirect(f"/boards/{slug}", _("Board updated"))

    @app.post("/boards/{slug}/archive")
    def board_archive(request: Request, slug: str, context: CurrentContext):
        _ = get_translator(request, context.locale)
        from openboard.core.schema import utcnow
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="owner")
            if board is None:
                return RedirectResponse("/", status_code=303)
            boards_t = _table(conn, "sys_boards")
            conn.execute(boards_t.update().where(boards_t.c.id == board["id"]).values(archived=True, archived_at=utcnow()))
            log_audit(conn, context, "board", "archived board", board_id=board["id"], object_id=board["id"], after={"name": board["name"]})
        return toast_redirect("/", _("Board archived"))

    @app.post("/boards/{slug}/delete")
    def board_delete(slug: str, context: CurrentContext):
        deleted_slug = None
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="owner")
            if board is None:
                return RedirectResponse("/", status_code=303)
            boards_t = _table(conn, "sys_boards")
            members_t = _table(conn, "sys_board_members")
            columns_t = _table(conn, "columns")
            cards_t = _table(conn, "cards")
            bid = board["id"]
            deleted_slug = board["slug"]
            log_audit(conn, context, "board", "deleted board", board_id=bid, object_id=bid, before={"name": board["name"]})
            card_ids = select(cards_t.c.id).where(cards_t.c.board_id == bid)
            checklist_ids = select(_table(conn, "checklists").c.id).where(
                _table(conn, "checklists").c.card_id.in_(card_ids)
            )
            field_ids = select(_table(conn, "custom_fields").c.id).where(
                _table(conn, "custom_fields").c.board_id == bid
            )
            conn.execute(
                _table(conn, "checklist_items").delete().where(
                    _table(conn, "checklist_items").c.checklist_id.in_(checklist_ids)
                )
            )
            for table_name in (
                "card_labels",
                "comments",
                "attachments",
                "card_votes",
                "checklists",
                "card_watchers",
            ):
                table = _table(conn, table_name)
                conn.execute(table.delete().where(table.c.card_id.in_(card_ids)))
            custom_values = _table(conn, "custom_field_values")
            conn.execute(
                custom_values.delete().where(
                    (custom_values.c.card_id.in_(card_ids))
                    | (custom_values.c.field_id.in_(field_ids))
                )
            )
            conn.execute(cards_t.delete().where(cards_t.c.board_id == bid))
            conn.execute(_table(conn, "labels").delete().where(
                _table(conn, "labels").c.board_id == bid
            ))
            conn.execute(_table(conn, "custom_fields").delete().where(
                _table(conn, "custom_fields").c.board_id == bid
            ))
            conn.execute(_table(conn, "board_watchers").delete().where(
                _table(conn, "board_watchers").c.board_id == bid
            ))
            conn.execute(_table(conn, "notifications").delete().where(
                _table(conn, "notifications").c.board_id == bid
            ))
            conn.execute(columns_t.delete().where(columns_t.c.board_id == bid))
            conn.execute(members_t.delete().where(members_t.c.board_id == bid))
            conn.execute(boards_t.delete().where(boards_t.c.id == bid))
        if deleted_slug:
            shutil.rmtree(Path(settings.upload_dir) / deleted_slug, ignore_errors=True)
        return RedirectResponse("/", status_code=303)

    @app.get("/boards/{slug}/export")
    def board_export(slug: str, context: CurrentContext, format: str = "json"):
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug)
            if board is None:
                return JSONResponse({"error": "Board not found"}, status_code=404)
            if format == "csv":
                content = export_board_csv(conn, board["id"])
                filename = f"{slug}.csv"
                return Response(
                    content=content,
                    media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'},
                )
            payload = export_board_json(conn, board["id"])
        filename = f"{slug}.json"
        return JSONResponse(
            payload,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.post("/boards/{slug}/save-template")
    async def board_save_template(request: Request, slug: str, context: CurrentContext):
        _ = get_translator(request, context.locale)
        form = dict(await request.form())
        name = form.get("name", "").strip()
        description = form.get("description", "").strip() or None
        if not name:
            return toast_redirect(f"/boards/{slug}/edit", _("Template name is required"))
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="owner")
            if board is None:
                return RedirectResponse("/", status_code=303)
            save_board_as_template(conn, board["id"], name, description, context.user_id)
            log_audit(conn, context, "board", "saved board template",
                      board_id=board["id"], after={"template_name": name})
        return toast_redirect("/templates", _('Template "{name}" saved').format(name=name))

    @app.post("/boards/import")
    async def board_import(request: Request, context: CurrentContext):
        _ = get_translator(request, context.locale)
        form = await request.form()
        upload = form.get("file")
        if upload is None or not getattr(upload, "filename", None):
            return toast_redirect("/templates", _("Choose a JSON file to import"))
        raw = await upload.read()
        try:
            data = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return toast_redirect("/templates", _("Invalid JSON file"))
        if not isinstance(data, dict):
            return toast_redirect("/templates", _("Invalid JSON file"))
        try:
            with transaction(engine) as conn:
                board_id, slug = import_board_json(conn, context.user_id, data)
                log_audit(conn, context, "board", "imported board",
                          board_id=board_id, object_id=board_id,
                          after={"name": slug})
        except ValueError as exc:
            return toast_redirect("/templates", _(str(exc)))
        return toast_redirect(f"/boards/{slug}", _("Board imported"))

    # --- Board members ---

    @app.post("/boards/{slug}/members/add")
    async def board_member_add(request: Request, slug: str, context: CurrentContext):
        _ = get_translator(request, context.locale)
        form = dict(await request.form())
        email_addr = form.get("email", "").strip().lower()
        role = form.get("role", "editor")
        if role not in ("owner", "editor", "viewer"):
            role = "editor"
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="owner")
            if board is None:
                return RedirectResponse("/", status_code=303)
            if not email_addr:
                return toast_redirect(f"/boards/{slug}/edit", _("Email is required"))
            users_t = _table(conn, "sys_users")
            user_row = conn.execute(
                select(users_t.c.id).where(
                    and_(users_t.c.email == email_addr, users_t.c.is_active.is_(True))
                ).limit(1)
            ).first()
            if user_row is None:
                return toast_redirect(
                    f"/boards/{slug}/edit",
                    _("No active user with email {email}").format(email=email_addr),
                )
            member_id = user_row._mapping["id"]
            members_t = _table(conn, "sys_board_members")
            existing = conn.execute(
                select(members_t.c.user_id).where(
                    and_(members_t.c.board_id == board["id"], members_t.c.user_id == member_id)
                ).limit(1)
            ).first()
            if existing is not None:
                return toast_redirect(f"/boards/{slug}/edit", _("User is already a member"))
            conn.execute(members_t.insert().values(
                board_id=board["id"], user_id=member_id, role=role,
            ))
            log_audit(conn, context, "board", "added member", board_id=board["id"],
                      object_id=member_id, after={"user_id": member_id, "role": role})
        return toast_redirect(f"/boards/{slug}/edit", _("Member added"))

    @app.post("/boards/{slug}/members/{member_id}/remove")
    def board_member_remove(request: Request, slug: str, member_id: int, context: CurrentContext):
        _ = get_translator(request, context.locale)
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="owner")
            if board is None:
                return RedirectResponse("/", status_code=303)
            members_t = _table(conn, "sys_board_members")
            row = conn.execute(
                select(members_t.c.role).where(
                    and_(members_t.c.board_id == board["id"], members_t.c.user_id == member_id)
                ).limit(1)
            ).first()
            if row is None:
                return toast_redirect(f"/boards/{slug}/edit", _("Member not found"))
            if row._mapping["role"] == "owner" and _board_owner_count(conn, board["id"]) <= 1:
                return toast_redirect(f"/boards/{slug}/edit", _("Cannot remove the last owner"))
            conn.execute(members_t.delete().where(
                and_(members_t.c.board_id == board["id"], members_t.c.user_id == member_id)
            ))
            remove_user_watches_on_board(conn, board["id"], member_id)
            log_audit(conn, context, "board", "removed member",
                      board_id=board["id"], object_id=member_id)
        return toast_redirect(f"/boards/{slug}/edit", _("Member removed"))

    @app.post("/boards/{slug}/members/{member_id}/role")
    async def board_member_role(request: Request, slug: str, member_id: int, context: CurrentContext):
        _ = get_translator(request, context.locale)
        form = dict(await request.form())
        role = form.get("role", "")
        if role not in ("owner", "editor", "viewer"):
            return toast_redirect(f"/boards/{slug}/edit", _("Invalid role"))
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="owner")
            if board is None:
                return RedirectResponse("/", status_code=303)
            members_t = _table(conn, "sys_board_members")
            row = conn.execute(
                select(members_t.c.role).where(
                    and_(members_t.c.board_id == board["id"], members_t.c.user_id == member_id)
                ).limit(1)
            ).first()
            if row is None:
                return toast_redirect(f"/boards/{slug}/edit", _("Member not found"))
            if (row._mapping["role"] == "owner" and role != "owner"
                    and _board_owner_count(conn, board["id"]) <= 1):
                return toast_redirect(f"/boards/{slug}/edit", _("Cannot demote the last owner"))
            conn.execute(members_t.update().where(
                and_(members_t.c.board_id == board["id"], members_t.c.user_id == member_id)
            ).values(role=role))
            log_audit(conn, context, "board", "changed member role", board_id=board["id"],
                      object_id=member_id, after={"role": role})
        return toast_redirect(f"/boards/{slug}/edit", _("Role updated"))

    @app.get("/templates", response_class=HTMLResponse)
    def templates_page(request: Request, context: CurrentContext):
        with transaction(engine) as conn:
            all_templates = list_templates(conn)
            boards_sidebar = _user_boards(conn, context.user_id)
        return templates.TemplateResponse(request, "templates.html", {
            "all_templates": all_templates,
            "context": context,
            "boards": boards_sidebar,
        })

    @app.post("/boards/from-template/{template_id}")
    async def board_from_template(request: Request, template_id: int, context: CurrentContext):
        _ = get_translator(request, context.locale)
        form = dict(await request.form())
        name = form.get("name", "").strip() or None
        try:
            with transaction(engine) as conn:
                board_id, slug = create_board_from_template(
                    conn, context.user_id, template_id, name=name,
                )
                log_audit(conn, context, "board", "created board from template",
                          board_id=board_id, object_id=board_id)
        except ValueError as exc:
            return toast_redirect("/templates", str(exc))
        return toast_redirect(f"/boards/{slug}", _("Board created from template"))

    # --- Board View (Kanban) ---

    @app.get("/boards/{slug}", response_class=HTMLResponse)
    def board_view(request: Request, slug: str, context: CurrentContext):
        _ = get_translator(request, context.locale)
        with transaction(engine) as conn:
            boards_t = _table(conn, "sys_boards")
            board = conn.execute(select(boards_t).where(boards_t.c.slug == slug).limit(1)).first()
            if board is None:
                return templates.TemplateResponse(request, "error.html", {"message": _("Board not found"), "context": context}, status_code=404)
            board = dict(board._mapping)

            from openboard.core.security import require_board_access
            require_board_access(conn, context, board["id"])

            cols_data, board_labels, _ = _enrich_board_cards(
                conn, board["id"], card_aging=bool(board.get("card_aging_enabled"))
            )
            board_members = _board_members(conn, board["id"])
            watching_board = is_watching_board(conn, board["id"], context.user_id)
            boards_sidebar = _user_boards(conn, context.user_id)

        return templates.TemplateResponse(request, "board_view.html", {
            "board": board, "columns": cols_data,
            "labels": board_labels, "board_members": board_members,
            "watching_board": watching_board,
            "boards": boards_sidebar, "active_board": board["id"], "context": context, "today": date.today(),
        })

    @app.get("/boards/{slug}/calendar", response_class=HTMLResponse)
    def board_calendar(request: Request, slug: str, context: CurrentContext, month: str | None = None):
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug)
            if board is None:
                return templates.TemplateResponse(request, "error.html", {"message": "Board not found", "context": context}, status_code=404)

            year, mon = _parse_month(month)
            today = date.today()
            cards_t = _table(conn, "cards")
            all_cards = conn.execute(
                select(cards_t).where(
                    and_(cards_t.c.board_id == board["id"], cards_t.c.archived.is_(False))
                ).order_by(cards_t.c.title)
            ).all()

            cards_by_date: dict[date, list] = {}
            no_due_cards = []
            for row in all_cards:
                card = dict(row._mapping)
                if card.get("due_date"):
                    cards_by_date.setdefault(card["due_date"], []).append(card)
                else:
                    no_due_cards.append(card)

            weeks = _build_calendar_weeks(year, mon, cards_by_date, today)
            prev_month, next_month, month_label = _month_nav(year, mon)
            boards_sidebar = _user_boards(conn, context.user_id)

        return templates.TemplateResponse(request, "board_calendar.html", {
            "board": board, "weeks": weeks, "no_due_cards": no_due_cards,
            "prev_month": prev_month, "next_month": next_month, "month_label": month_label,
            "boards": boards_sidebar, "active_board": board["id"], "context": context,
        })

    @app.post("/boards/{slug}/cards/{card_id}/calendar-due")
    async def card_calendar_due(request: Request, slug: str, card_id: int, context: CurrentContext):
        from datetime import datetime as _dt
        data = await _read_json_object(request)
        if data is None:
            return JSONResponse({"ok": False, "error": "Invalid JSON"}, status_code=400)
        due_str = data.get("due_date")
        due_val = None
        if due_str:
            try:
                due_val = _dt.strptime(str(due_str), "%Y-%m-%d").date()
            except ValueError:
                return JSONResponse(
                    {"ok": False, "error": "Invalid due_date"},
                    status_code=400,
                )
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="editor")
            if board is None:
                return JSONResponse({"ok": False}, status_code=404)
            cards_t = _table(conn, "cards")
            result = conn.execute(
                cards_t.update()
                .where(and_(cards_t.c.id == card_id, cards_t.c.board_id == board["id"]))
                .values(due_date=due_val)
            )
            if result.rowcount == 0:
                return JSONResponse({"ok": False}, status_code=404)
            log_audit(conn, context, "card", "changed due date", board_id=board["id"], object_id=card_id, after={"due_date": str(due_val) if due_val else None})
        return JSONResponse({"ok": True})

    # --- Columns ---

    @app.post("/boards/{slug}/columns")
    async def column_create(request: Request, slug: str, context: CurrentContext):
        form = dict(await request.form())
        name = form.get("name", "").strip()
        color = _valid_color(form.get("color"), "#6B7280")
        wip = _parse_wip_limit(form.get("wip_limit"))
        if not name:
            return RedirectResponse(f"/boards/{slug}", status_code=303)
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="editor")
            if board is None:
                return RedirectResponse("/", status_code=303)
            bid = board["id"]
            columns_t = _table(conn, "columns")
            max_pos = conn.execute(select(func.max(columns_t.c.position)).where(columns_t.c.board_id == bid)).scalar() or 0
            result = conn.execute(columns_t.insert().values(board_id=bid, name=name, position=max_pos + 1, color=color, wip_limit=wip))
            col_id = result.inserted_primary_key[0]
            log_audit(conn, context, "column", "created column", board_id=bid, object_id=col_id, after={"name": name})
        return RedirectResponse(f"/boards/{slug}", status_code=303)

    @app.post("/boards/{slug}/columns/{col_id}/edit")
    async def column_edit(request: Request, slug: str, col_id: int, context: CurrentContext):
        form = dict(await request.form())
        name = form.get("name", "").strip()
        color = _valid_color(form.get("color"), "#6B7280")
        wip = _parse_wip_limit(form.get("wip_limit"))
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="editor")
            col = None if board is None else _column_for_board(conn, board["id"], col_id)
            if col is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            # Keep the current name rather than blanking the column header.
            name = name or col["name"]
            columns_t = _table(conn, "columns")
            conn.execute(columns_t.update().where(columns_t.c.id == col_id).values(name=name, color=color, wip_limit=wip))
            log_audit(conn, context, "column", "renamed column", board_id=board["id"], object_id=col_id, after={"name": name})
        return RedirectResponse(f"/boards/{slug}", status_code=303)

    @app.post("/boards/{slug}/columns/{col_id}/delete")
    def column_delete(slug: str, col_id: int, context: CurrentContext):
        from openboard.core.schema import utcnow

        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="editor")
            if board is None or _column_for_board(conn, board["id"], col_id) is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            columns_t = _table(conn, "columns")
            col = _column_for_board(conn, board["id"], col_id)
            if col:
                log_audit(
                    conn,
                    context,
                    "column",
                    "archived column",
                    board_id=board["id"],
                    object_id=col_id,
                    before={"name": col["name"]},
                )
            archived_at = utcnow()
            cards_t = _table(conn, "cards")
            conn.execute(
                cards_t.update()
                .where(
                    and_(
                        cards_t.c.column_id == col_id,
                        cards_t.c.archived.is_(False),
                    )
                )
                .values(archived=True, archived_at=archived_at)
            )
            # Archive active cards with the same timestamp so restoring the
            # column can restore only the cards archived along with it.
            conn.execute(
                columns_t.update()
                .where(columns_t.c.id == col_id)
                .values(archived=True, archived_at=archived_at)
            )
        return RedirectResponse(f"/boards/{slug}", status_code=303)

    @app.post("/boards/{slug}/columns/reorder")
    async def column_reorder(request: Request, slug: str, context: CurrentContext):
        data = await _read_json_object(request)
        if data is None:
            return JSONResponse({"ok": False, "error": "Invalid JSON"}, status_code=400)
        order = data.get("order", [])
        if not isinstance(order, list):
            return JSONResponse({"ok": False, "error": "order must be a list"}, status_code=400)
        try:
            column_ids = [int(col_id) for col_id in order]
        except (TypeError, ValueError):
            return JSONResponse(
                {"ok": False, "error": "order must contain column IDs"},
                status_code=400,
            )
        if len(column_ids) != len(set(column_ids)):
            return JSONResponse(
                {"ok": False, "error": "order contains duplicate column IDs"},
                status_code=400,
            )
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="editor")
            if board is None:
                return JSONResponse({"ok": False}, status_code=404)
            columns_t = _table(conn, "columns")
            for i, col_id in enumerate(column_ids):
                col = _column_for_board(conn, board["id"], col_id)
                if col is None:
                    return JSONResponse({"ok": False}, status_code=404)
                conn.execute(columns_t.update().where(columns_t.c.id == col_id).values(position=i))
            log_audit(conn, context, "column", "reordered columns", board_id=board["id"])
        return JSONResponse({"ok": True})

    # --- Cards ---

    @app.post("/boards/{slug}/columns/{col_id}/cards")
    async def card_create(request: Request, slug: str, col_id: int, context: CurrentContext):
        form = dict(await request.form())
        title = form.get("title", "").strip()
        if not title:
            return RedirectResponse(f"/boards/{slug}", status_code=303)
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="editor")
            if board is None or _column_for_board(conn, board["id"], col_id) is None:
                return RedirectResponse("/", status_code=303)
            bid = board["id"]
            cards_t = _table(conn, "cards")
            max_pos = conn.execute(select(func.max(cards_t.c.position)).where(cards_t.c.column_id == col_id)).scalar() or 0
            result = conn.execute(cards_t.insert().values(board_id=bid, column_id=col_id, title=title, position=max_pos + 1, created_by=context.user_id))
            card_id = result.inserted_primary_key[0]
            ensure_card_watcher(conn, card_id, context.user_id)
            log_audit(conn, context, "card", "created card", board_id=bid, object_id=card_id, after={"title": title, "column_id": col_id})
        return RedirectResponse(f"/boards/{slug}", status_code=303)

    @app.get("/boards/{slug}/cards/{card_id}", response_class=HTMLResponse)
    def card_modal(request: Request, slug: str, card_id: int, context: CurrentContext):
        _ = get_translator(request, context.locale)
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug)
            if board is None:
                return templates.TemplateResponse(request, "error.html", {"message": _("Board not found"), "context": context}, status_code=404)

            cards_t = _table(conn, "cards")
            card = conn.execute(select(cards_t).where(cards_t.c.id == card_id).limit(1)).first()
            if card is None:
                return templates.TemplateResponse(request, "error.html", {"message": _("Card not found"), "context": context}, status_code=404)
            card = dict(card._mapping)
            if card["board_id"] != board["id"]:
                return templates.TemplateResponse(request, "error.html", {"message": _("Card not found"), "context": context}, status_code=404)

            labels_t = _table(conn, "labels")
            card_labels_t = _table(conn, "card_labels")
            all_labels = conn.execute(select(labels_t).where(labels_t.c.board_id == card["board_id"]).order_by(labels_t.c.position)).all()
            card_label_ids = {r._mapping["label_id"] for r in conn.execute(select(card_labels_t.c.label_id).where(card_labels_t.c.card_id == card_id)).all()}

            comments_t = _table(conn, "comments")
            users_t = _table(conn, "sys_users")
            comments = conn.execute(select(comments_t, users_t.c.name.label("author_name"), users_t.c.avatar_color.label("author_color")).outerjoin(users_t, comments_t.c.user_id == users_t.c.id).where(comments_t.c.card_id == card_id).order_by(comments_t.c.created_at)).all()

            attachments_t = _table(conn, "attachments")
            attachments = conn.execute(select(attachments_t).where(attachments_t.c.card_id == card_id).order_by(attachments_t.c.created_at)).all()

            checklists_t = _table(conn, "checklists")
            checklist_items_t = _table(conn, "checklist_items")
            checklists = conn.execute(select(checklists_t).where(checklists_t.c.card_id == card_id).order_by(checklists_t.c.position)).all()
            items_by_checklist: dict[int, list[dict]] = {}
            if checklists:
                for item in conn.execute(
                    select(checklist_items_t)
                    .where(checklist_items_t.c.checklist_id.in_([cl._mapping["id"] for cl in checklists]))
                    .order_by(checklist_items_t.c.position, checklist_items_t.c.id)
                ).all():
                    items_by_checklist.setdefault(item._mapping["checklist_id"], []).append(dict(item._mapping))
            checklist_data = []
            for cl in checklists:
                cl_m = dict(cl._mapping)
                cl_m["item_list"] = items_by_checklist.get(cl_m["id"], [])
                checked = sum(1 for i in cl_m["item_list"] if i["checked"])
                cl_m["progress"] = f"{checked}/{len(cl_m['item_list'])}"
                checklist_data.append(cl_m)

            members_t = _table(conn, "sys_board_members")
            board_members = conn.execute(select(users_t.c.id, users_t.c.name, users_t.c.avatar_color).select_from(members_t.join(users_t, members_t.c.user_id == users_t.c.id)).where(members_t.c.board_id == card["board_id"])).all()

            columns_t = _table(conn, "columns")
            col = conn.execute(select(columns_t.c.name).where(columns_t.c.id == card["column_id"]).limit(1)).first()
            card["column_name"] = col._mapping["name"] if col else ""

            # Voting
            votes_t = _table(conn, "card_votes")
            vote_count = conn.execute(select(func.count()).select_from(votes_t).where(votes_t.c.card_id == card_id)).scalar() or 0
            has_voted = conn.execute(select(votes_t.c.id).where(and_(votes_t.c.card_id == card_id, votes_t.c.user_id == context.user_id)).limit(1)).first() is not None

            # Board voting setting
            boards_t2 = _table(conn, "sys_boards")
            board_row = conn.execute(select(boards_t2.c.voting_enabled).where(boards_t2.c.id == card["board_id"]).limit(1)).first()
            voting_enabled = board_row._mapping["voting_enabled"] if board_row else True

            # Cover attachment
            cover_attachment = None
            if card.get("cover_attachment_id"):
                cover_row = conn.execute(select(attachments_t).where(attachments_t.c.id == card["cover_attachment_id"]).limit(1)).first()
                if cover_row:
                    cover_attachment = dict(cover_row._mapping)

            boards_sidebar = _user_boards(conn, context.user_id)
            card_watchers = get_card_watchers(conn, card_id)
            watching_card = is_watching_card(conn, card_id, context.user_id)
            members_with_email = conn.execute(
                select(users_t.c.id, users_t.c.name, users_t.c.email, users_t.c.avatar_color)
                .select_from(members_t.join(users_t, members_t.c.user_id == users_t.c.id))
                .where(members_t.c.board_id == card["board_id"])
            ).all()

        return templates.TemplateResponse(request, "card_modal.html", {
            "card": card, "all_labels": [dict(label._mapping) for label in all_labels],
            "card_label_ids": card_label_ids, "comments": [dict(c._mapping) for c in comments],
            "attachments": [dict(a._mapping) for a in attachments],
            "checklists": checklist_data,
            "board_members": [dict(m._mapping) for m in board_members],
            "board_members_full": [dict(m._mapping) for m in members_with_email],
            "card_watchers": card_watchers, "watching_card": watching_card,
            "vote_count": vote_count, "has_voted": has_voted,
            "voting_enabled": voting_enabled, "cover_attachment": cover_attachment,
            "slug": slug, "context": context, "boards": boards_sidebar,
        })

    @app.post("/boards/{slug}/cards/{card_id}/edit")
    async def card_edit(request: Request, slug: str, card_id: int, context: CurrentContext):
        form = dict(await request.form())
        title = form.get("title", "").strip()
        description = form.get("description", "").strip()
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="editor")
            if board is None or _card_for_board(conn, board["id"], card_id) is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            cards_t = _table(conn, "cards")
            values = {}
            if title:
                values["title"] = title
            values["description"] = description or None
            conn.execute(cards_t.update().where(cards_t.c.id == card_id).values(**values))
            log_audit(conn, context, "card", "updated card", board_id=board["id"], object_id=card_id, after={"title": title or None})
        return RedirectResponse(f"/boards/{slug}/cards/{card_id}", status_code=303)

    @app.post("/boards/{slug}/cards/{card_id}/move")
    async def card_move(request: Request, slug: str, card_id: int, context: CurrentContext):
        data = await _read_json_object(request)
        if data is None:
            return JSONResponse({"ok": False, "error": "Invalid JSON"}, status_code=400)
        raw_col = data.get("column_id")
        if raw_col is None:
            return JSONResponse({"ok": False, "error": "column_id is required"}, status_code=400)
        try:
            new_col = int(raw_col)
            new_pos = int(data.get("position", 0))
        except (TypeError, ValueError):
            return JSONResponse({"ok": False, "error": "Invalid column_id or position"}, status_code=400)
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="editor")
            if board is None:
                return JSONResponse({"ok": False, "error": "Board not found"}, status_code=404)
            if _column_for_board(conn, board["id"], new_col) is None:
                return JSONResponse({"ok": False, "error": "Column not found"}, status_code=404)
            cards_t = _table(conn, "cards")
            m = _card_for_board(conn, board["id"], card_id)
            if m is None:
                return JSONResponse({"ok": False, "error": "Card not found"}, status_code=404)
            old_col = m["column_id"]

            # Re-number the target column so the card lands exactly at the
            # requested index; otherwise positions collide with the cards
            # already there and the order is lost on reload.
            siblings = [
                r._mapping["id"]
                for r in conn.execute(
                    select(cards_t.c.id)
                    .where(and_(
                        cards_t.c.column_id == new_col,
                        cards_t.c.archived.is_(False),
                        cards_t.c.id != card_id,
                    ))
                    .order_by(cards_t.c.position, cards_t.c.id)
                ).all()
            ]
            siblings.insert(min(max(new_pos, 0), len(siblings)), card_id)
            for pos, cid in enumerate(siblings):
                values = {"position": pos}
                if cid == card_id:
                    values["column_id"] = new_col
                conn.execute(cards_t.update().where(cards_t.c.id == cid).values(**values))

            if old_col != new_col:
                columns_t = _table(conn, "columns")
                from_row = conn.execute(select(columns_t.c.name).where(columns_t.c.id == old_col).limit(1)).first()
                to_row = conn.execute(select(columns_t.c.name).where(columns_t.c.id == new_col).limit(1)).first()
                from_col = from_row._mapping["name"] if from_row else "?"
                to_col = to_row._mapping["name"] if to_row else "?"
                notify_card_moved(
                    conn,
                    card_id=card_id,
                    actor_id=context.user_id,
                    board_id=m["board_id"],
                    card_title=m["title"],
                )
                log_audit(
                    conn, context, "card", "moved card", board_id=board["id"], object_id=card_id,
                    after={"title": m["title"], "from_column": from_col, "to_column": to_col,
                           "column_id": new_col, "from_column_id": old_col},
                )
        return JSONResponse({"ok": True})

    @app.post("/boards/{slug}/cards/{card_id}/assign")
    async def card_assign(request: Request, slug: str, card_id: int, context: CurrentContext):
        form = dict(await request.form())
        assignee = form.get("assigned_to")
        try:
            new_assignee = int(assignee) if assignee else None
        except (TypeError, ValueError):
            return RedirectResponse(f"/boards/{slug}/cards/{card_id}", status_code=303)
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="editor")
            if board is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            cards_t = _table(conn, "cards")
            card = _card_for_board(conn, board["id"], card_id)
            if card is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            old_assignee = card["assigned_to"]
            if new_assignee is not None:
                members_t = _table(conn, "sys_board_members")
                member = conn.execute(
                    select(members_t.c.user_id).where(
                        and_(
                            members_t.c.board_id == board["id"],
                            members_t.c.user_id == new_assignee,
                        )
                    ).limit(1)
                ).first()
                if member is None:
                    return RedirectResponse(
                        f"/boards/{slug}/cards/{card_id}",
                        status_code=303,
                    )
            conn.execute(cards_t.update().where(cards_t.c.id == card_id).values(assigned_to=new_assignee))
            if new_assignee and new_assignee != old_assignee:
                m = card
                ensure_card_watcher(conn, card_id, new_assignee)
                notify_assignment(
                    conn,
                    assignee_id=new_assignee,
                    actor_id=context.user_id,
                    board_id=m["board_id"],
                    card_id=card_id,
                    card_title=m["title"],
                )
            log_audit(conn, context, "card", "assigned user", board_id=board["id"], object_id=card_id, after={"assigned_to": new_assignee})
        return RedirectResponse(f"/boards/{slug}/cards/{card_id}", status_code=303)

    @app.post("/boards/{slug}/cards/{card_id}/priority")
    async def card_priority(request: Request, slug: str, card_id: int, context: CurrentContext):
        form = dict(await request.form())
        try:
            priority = int(form.get("priority", 0))
        except (TypeError, ValueError):
            return RedirectResponse(f"/boards/{slug}/cards/{card_id}", status_code=303)
        if priority not in range(5):
            return RedirectResponse(f"/boards/{slug}/cards/{card_id}", status_code=303)
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="editor")
            if board is None or _card_for_board(conn, board["id"], card_id) is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            cards_t = _table(conn, "cards")
            conn.execute(cards_t.update().where(cards_t.c.id == card_id).values(priority=priority))
            log_audit(conn, context, "card", "changed priority", board_id=board["id"], object_id=card_id, after={"priority": priority})
        return RedirectResponse(f"/boards/{slug}/cards/{card_id}", status_code=303)

    @app.post("/boards/{slug}/cards/{card_id}/due")
    async def card_due_date(request: Request, slug: str, card_id: int, context: CurrentContext):
        from datetime import datetime as _dt
        _ = get_translator(request, context.locale)
        form = dict(await request.form())
        due_str = form.get("due_date", "").strip()
        due_val = None
        if due_str:
            try:
                due_val = _dt.strptime(due_str, "%Y-%m-%d").date()
            except ValueError:
                return toast_redirect(
                    f"/boards/{slug}/cards/{card_id}",
                    _("Invalid due date"),
                )
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="editor")
            if board is None or _card_for_board(conn, board["id"], card_id) is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            cards_t = _table(conn, "cards")
            conn.execute(cards_t.update().where(cards_t.c.id == card_id).values(due_date=due_val))
            log_audit(conn, context, "card", "changed due date", board_id=board["id"], object_id=card_id, after={"due_date": str(due_val) if due_val else None})
        return RedirectResponse(f"/boards/{slug}/cards/{card_id}", status_code=303)

    @app.post("/boards/{slug}/cards/{card_id}/complete")
    def card_complete(request: Request, slug: str, card_id: int, context: CurrentContext):
        _ = get_translator(request, context.locale)
        from openboard.core.schema import utcnow
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="editor")
            if board is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            cards_t = _table(conn, "cards")
            card = _card_for_board(conn, board["id"], card_id)
            if card is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            new_val = not card["completed"]
            conn.execute(cards_t.update().where(cards_t.c.id == card_id).values(completed=new_val, completed_at=utcnow() if new_val else None, completed_by=context.user_id if new_val else None))
            log_audit(conn, context, "card", "completed card" if new_val else "reopened card", board_id=board["id"], object_id=card_id, after={"title": card["title"]})
        return toast_redirect(f"/boards/{slug}/cards/{card_id}",
                              _("Card completed") if new_val else _("Card reopened"))

    @app.post("/boards/{slug}/cards/{card_id}/delete")
    def card_delete(slug: str, card_id: int, context: CurrentContext):
        files_to_remove: list[str] = []
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="editor")
            if board is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            card = _card_for_board(conn, board["id"], card_id)
            if card is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            cards_t = _table(conn, "cards")
            log_audit(conn, context, "card", "deleted card", board_id=board["id"], object_id=card_id, before={"title": card["title"]})
            att_t = _table(conn, "attachments")
            files_to_remove = [
                r._mapping["stored_filename"]
                for r in conn.execute(
                    select(att_t.c.stored_filename).where(att_t.c.card_id == card_id)
                ).all()
            ]
            # Remove dependent rows explicitly so deletion works on databases
            # that predate the ondelete=CASCADE schema (and as a belt-and-
            # suspenders alongside the cascading FKs).
            for dep in ("card_labels", "comments", "attachments", "card_votes",
                        "card_watchers"):
                dep_t = _table(conn, dep)
                conn.execute(dep_t.delete().where(dep_t.c.card_id == card_id))
            # Checklists + their items.
            checklists_t = _table(conn, "checklists")
            cl_rows = conn.execute(
                select(checklists_t.c.id).where(checklists_t.c.card_id == card_id)
            ).all()
            cl_ids = [r._mapping["id"] for r in cl_rows] if cl_rows else []
            if cl_ids:
                cl_items_t = _table(conn, "checklist_items")
                conn.execute(cl_items_t.delete().where(cl_items_t.c.checklist_id.in_(cl_ids)))
            conn.execute(checklists_t.delete().where(checklists_t.c.card_id == card_id))
            conn.execute(cards_t.delete().where(cards_t.c.id == card_id))
        # Remove files only after the transaction committed.
        for stored in files_to_remove:
            try:
                Path(stored).unlink(missing_ok=True)
            except OSError:
                pass
        shutil.rmtree(Path(settings.upload_dir) / slug / str(card_id), ignore_errors=True)
        return RedirectResponse(f"/boards/{slug}", status_code=303)

    @app.post("/boards/{slug}/cards/{card_id}/archive")
    def card_archive(request: Request, slug: str, card_id: int, context: CurrentContext):
        _ = get_translator(request, context.locale)
        from openboard.core.schema import utcnow
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="editor")
            card = None if board is None else _card_for_board(conn, board["id"], card_id)
            if card is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            cards_t = _table(conn, "cards")
            conn.execute(cards_t.update().where(cards_t.c.id == card_id).values(archived=True, archived_at=utcnow()))
            log_audit(conn, context, "card", "archived card", board_id=board["id"], object_id=card_id, after={"title": card["title"]})
        return toast_redirect(f"/boards/{slug}", _("Card archived"))

    # --- Labels ---

    @app.post("/boards/{slug}/labels")
    async def label_create(request: Request, slug: str, context: CurrentContext):
        form = dict(await request.form())
        name = form.get("name", "").strip()
        color = _valid_color(form.get("color"), "#3B82F6")
        if not name:
            return RedirectResponse(f"/boards/{slug}", status_code=303)
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="editor")
            if board is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            labels_t = _table(conn, "labels")
            bid = board["id"]
            max_pos = conn.execute(select(func.max(labels_t.c.position)).where(labels_t.c.board_id == bid)).scalar() or 0
            result = conn.execute(labels_t.insert().values(board_id=bid, name=name, color=color, position=max_pos + 1))
            label_id = result.inserted_primary_key[0]
            log_audit(conn, context, "label", "created label", board_id=bid, object_id=label_id, after={"name": name})
        return RedirectResponse(f"/boards/{slug}", status_code=303)

    @app.post("/boards/{slug}/cards/{card_id}/labels")
    async def card_labels_update(request: Request, slug: str, card_id: int, context: CurrentContext):
        form = await request.form()
        label_ids = [int(v) for v in form.getlist("label_ids") if str(v).isdigit()]
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="editor")
            if board is None or _card_for_board(conn, board["id"], card_id) is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            labels_t = _table(conn, "labels")
            valid_label_ids = {
                r._mapping["id"]
                for r in conn.execute(
                    select(labels_t.c.id).where(labels_t.c.board_id == board["id"])
                ).all()
            }
            card_labels_t = _table(conn, "card_labels")
            conn.execute(card_labels_t.delete().where(card_labels_t.c.card_id == card_id))
            for lid in label_ids:
                if lid in valid_label_ids:
                    conn.execute(card_labels_t.insert().values(card_id=card_id, label_id=lid))
            log_audit(conn, context, "card", "added label", board_id=board["id"], object_id=card_id, after={"label_ids": label_ids})
        return RedirectResponse(f"/boards/{slug}/cards/{card_id}", status_code=303)

    # --- Comments ---

    @app.post("/boards/{slug}/cards/{card_id}/comments")
    async def comment_create(request: Request, slug: str, card_id: int, context: CurrentContext):
        form = dict(await request.form())
        body = form.get("body", "").strip()
        if not body:
            return RedirectResponse(f"/boards/{slug}/cards/{card_id}", status_code=303)
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="editor")
            if board is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            card_m = _card_for_board(conn, board["id"], card_id)
            if card_m is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            comments_t = _table(conn, "comments")
            result = conn.execute(comments_t.insert().values(card_id=card_id, user_id=context.user_id, body=body))
            comment_id = result.inserted_primary_key[0]
            ensure_card_watcher(conn, card_id, context.user_id)
            notify_mentions(
                conn,
                body=body,
                board_id=card_m["board_id"],
                card_id=card_id,
                comment_id=comment_id,
                actor_id=context.user_id,
                card_title=card_m["title"],
            )
            notify_comment(
                conn,
                card_id=card_id,
                comment_id=comment_id,
                actor_id=context.user_id,
                board_id=card_m["board_id"],
                card_title=card_m["title"],
                body=body,
            )
            log_audit(conn, context, "comment", "commented", board_id=card_m["board_id"], object_id=card_id, after={"comment_id": comment_id})
        return RedirectResponse(f"/boards/{slug}/cards/{card_id}", status_code=303)

    @app.post("/boards/{slug}/comments/{comment_id}/delete")
    def comment_delete(slug: str, comment_id: int, context: CurrentContext):
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="editor")
            if board is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            comment = _comment_for_board(conn, board["id"], comment_id)
            if comment is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            if comment["user_id"] != context.user_id and not context.is_admin:
                return RedirectResponse(f"/boards/{slug}/cards/{comment['card_id']}", status_code=303)
            card_id = comment["card_id"]
            comments_t = _table(conn, "comments")
            log_audit(conn, context, "comment", "deleted comment", board_id=board["id"], object_id=comment_id)
            conn.execute(comments_t.delete().where(comments_t.c.id == comment_id))
        return RedirectResponse(f"/boards/{slug}/cards/{card_id}", status_code=303)

    # --- Attachments ---

    @app.post("/boards/{slug}/cards/{card_id}/attachments")
    async def attachment_upload(
        request: Request, slug: str, card_id: int, context: CurrentContext,
    ):
        import uuid
        from pathlib import Path

        from openboard.config import get_settings as _gs
        settings = _gs()

        form = await request.form()
        upload = form.get("file")
        if upload is None or not hasattr(upload, "read"):
            return RedirectResponse(f"/boards/{slug}/cards/{card_id}", status_code=303)

        def _too_large():
            return templates.TemplateResponse(request, "error.html",
                {"message": "File too large (max 10 MB)", "context": context}, status_code=413)

        # Reject oversized uploads early via Content-Length, then stream the
        # body in chunks so a huge request cannot exhaust memory.
        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                if int(content_length) > settings.max_upload_size + 1024 * 1024:
                    return _too_large()
            except ValueError:
                pass

        chunks = []
        size = 0
        while chunk := await upload.read(1024 * 1024):
            size += len(chunk)
            if size > settings.max_upload_size:
                return _too_large()
            chunks.append(chunk)
        content = b"".join(chunks)

        raw_filename = getattr(upload, "filename", "") or "unnamed"
        filename = Path(raw_filename.replace("\\", "/")).name
        if filename in {"", ".", ".."}:
            filename = "unnamed"
        mime_type = getattr(upload, "content_type", "") or ""
        is_image = mime_type.startswith("image/")
        stored_name = uuid.uuid4().hex

        # Save to uploads/{slug}/{card_id}/
        upload_path = Path(settings.upload_dir) / slug / str(card_id)
        file_path = upload_path / stored_name
        try:
            with transaction(engine) as conn:
                board = _board_with_access(conn, context, slug, min_role="editor")
                if board is None or _card_for_board(conn, board["id"], card_id) is None:
                    return RedirectResponse(f"/boards/{slug}", status_code=303)
                upload_path.mkdir(parents=True, exist_ok=True)
                file_path.write_bytes(content)
                att_t = _table(conn, "attachments")
                conn.execute(att_t.insert().values(
                    card_id=card_id, filename=filename, stored_filename=str(file_path),
                    file_size=len(content), mime_type=mime_type, is_image=is_image,
                    uploaded_by=context.user_id,
                ))
                log_audit(conn, context, "attachment", "uploaded file", board_id=board["id"], object_id=card_id, after={"filename": filename})
        except Exception:
            file_path.unlink(missing_ok=True)
            raise
        return RedirectResponse(f"/boards/{slug}/cards/{card_id}", status_code=303)

    @app.get("/boards/{slug}/attachments/{att_id}")
    def attachment_download(slug: str, att_id: int, context: CurrentContext):
        from pathlib import Path

        from fastapi.responses import FileResponse
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug)
            if board is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            m = _attachment_for_board(conn, board["id"], att_id)
            if m is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
        path = m["stored_filename"]
        if not Path(path).exists():
            return RedirectResponse(f"/boards/{slug}", status_code=303)
        return FileResponse(path, filename=m["filename"], media_type=m.get("mime_type") or "application/octet-stream")

    @app.post("/boards/{slug}/attachments/{att_id}/delete")
    def attachment_delete(slug: str, att_id: int, context: CurrentContext):
        from pathlib import Path
        path = None
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="editor")
            if board is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            att_t = _table(conn, "attachments")
            attachment = _attachment_for_board(conn, board["id"], att_id)
            if attachment is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            card_id = attachment["card_id"]
            path = Path(attachment["stored_filename"])
            cards_t = _table(conn, "cards")
            conn.execute(
                cards_t.update()
                .where(
                    and_(
                        cards_t.c.id == card_id,
                        cards_t.c.cover_attachment_id == att_id,
                    )
                )
                .values(cover_attachment_id=None)
            )
            log_audit(conn, context, "attachment", "deleted file", board_id=board["id"], object_id=att_id, before={"filename": attachment["filename"]})
            conn.execute(att_t.delete().where(att_t.c.id == att_id))
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        return RedirectResponse(f"/boards/{slug}/cards/{card_id}", status_code=303)

    @app.post("/boards/{slug}/cards/{card_id}/attachments/{att_id}/cover")
    def attachment_set_cover(slug: str, card_id: int, att_id: int, context: CurrentContext):
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="editor")
            if board is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            card = _card_for_board(conn, board["id"], card_id)
            attachment = _attachment_for_board(conn, board["id"], att_id)
            if card is None or attachment is None or attachment["card_id"] != card_id:
                return RedirectResponse(f"/boards/{slug}/cards/{card_id}", status_code=303)
            cards_t = _table(conn, "cards")
            conn.execute(cards_t.update().where(cards_t.c.id == card_id).values(cover_attachment_id=att_id))
            log_audit(conn, context, "card", "set cover", board_id=board["id"], object_id=card_id)
        return RedirectResponse(f"/boards/{slug}/cards/{card_id}", status_code=303)

    @app.post("/boards/{slug}/cards/{card_id}/remove-cover")
    def card_remove_cover(slug: str, card_id: int, context: CurrentContext):
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="editor")
            if board is None or _card_for_board(conn, board["id"], card_id) is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            cards_t = _table(conn, "cards")
            conn.execute(cards_t.update().where(cards_t.c.id == card_id).values(cover_attachment_id=None))
            log_audit(conn, context, "card", "removed cover", board_id=board["id"], object_id=card_id)
        return RedirectResponse(f"/boards/{slug}/cards/{card_id}", status_code=303)

    # --- Voting ---

    @app.post("/boards/{slug}/cards/{card_id}/vote")
    def card_vote(request: Request, slug: str, card_id: int, context: CurrentContext):
        _ = get_translator(request, context.locale)
        from sqlalchemy import and_ as _and

        from openboard.core.schema import utcnow
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug)
            if board is None or _card_for_board(conn, board["id"], card_id) is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            if not board.get("voting_enabled"):
                return toast_redirect(
                    f"/boards/{slug}/cards/{card_id}", _("Voting is disabled on this board")
                )
            votes_t = _table(conn, "card_votes")
            existing = conn.execute(
                select(votes_t.c.id).where(_and(votes_t.c.card_id == card_id, votes_t.c.user_id == context.user_id)).limit(1)
            ).first()
            if existing is None:
                conn.execute(votes_t.insert().values(card_id=card_id, user_id=context.user_id, voted_at=utcnow()))
                log_audit(conn, context, "card", "voted", board_id=board["id"], object_id=card_id)
        return toast_redirect(f"/boards/{slug}/cards/{card_id}", _("Vote added"))

    @app.post("/boards/{slug}/cards/{card_id}/unvote")
    def card_unvote(slug: str, card_id: int, context: CurrentContext):
        from sqlalchemy import and_ as _and
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug)
            if board is None or _card_for_board(conn, board["id"], card_id) is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            votes_t = _table(conn, "card_votes")
            conn.execute(votes_t.delete().where(_and(votes_t.c.card_id == card_id, votes_t.c.user_id == context.user_id)))
            log_audit(conn, context, "card", "unvoted", board_id=board["id"], object_id=card_id)
        return RedirectResponse(f"/boards/{slug}/cards/{card_id}", status_code=303)

    # --- Checklists ---

    @app.post("/boards/{slug}/cards/{card_id}/checklists")
    async def checklist_create(request: Request, slug: str, card_id: int, context: CurrentContext):
        form = dict(await request.form())
        title = form.get("title", "Checklist").strip() or "Checklist"
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="editor")
            if board is None or _card_for_board(conn, board["id"], card_id) is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            cl_t = _table(conn, "checklists")
            max_pos = conn.execute(select(func.max(cl_t.c.position)).where(cl_t.c.card_id == card_id)).scalar() or 0
            result = conn.execute(cl_t.insert().values(card_id=card_id, title=title, position=max_pos + 1))
            cl_id = result.inserted_primary_key[0]
            log_audit(conn, context, "checklist", "created checklist", board_id=board["id"], object_id=card_id, after={"title": title, "checklist_id": cl_id})
        return RedirectResponse(f"/boards/{slug}/cards/{card_id}", status_code=303)

    @app.post("/boards/{slug}/checklists/{cl_id}/delete")
    def checklist_delete(slug: str, cl_id: int, context: CurrentContext):
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="editor")
            checklist = None if board is None else _checklist_for_board(conn, board["id"], cl_id)
            if checklist is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            card_id = checklist["card_id"]
            cl_t = _table(conn, "checklists")
            items_t = _table(conn, "checklist_items")
            log_audit(conn, context, "checklist", "deleted checklist", board_id=board["id"], object_id=card_id, before={"title": checklist.get("title")})
            conn.execute(items_t.delete().where(items_t.c.checklist_id == cl_id))
            conn.execute(cl_t.delete().where(cl_t.c.id == cl_id))
        return RedirectResponse(f"/boards/{slug}/cards/{card_id}", status_code=303)

    @app.post("/boards/{slug}/checklists/{cl_id}/items")
    async def checklist_item_add(request: Request, slug: str, cl_id: int, context: CurrentContext):
        form = dict(await request.form())
        text = form.get("text", "").strip()
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="editor")
            checklist = None if board is None else _checklist_for_board(conn, board["id"], cl_id)
            if checklist is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            card_id = checklist["card_id"]
            if text:
                items_t = _table(conn, "checklist_items")
                max_pos = conn.execute(select(func.max(items_t.c.position)).where(items_t.c.checklist_id == cl_id)).scalar() or 0
                conn.execute(items_t.insert().values(checklist_id=cl_id, text=text, position=max_pos + 1))
                log_audit(conn, context, "checklist", "added checklist item", board_id=board["id"], object_id=card_id, after={"text": text})
        # Keep the card open: checklist items are usually added in a batch.
        return RedirectResponse(f"/boards/{slug}/cards/{card_id}", status_code=303)

    @app.post("/boards/{slug}/checklists/items/{item_id}/toggle")
    def checklist_item_toggle(slug: str, item_id: int, context: CurrentContext):
        from openboard.core.schema import utcnow
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="editor")
            item = None if board is None else _checklist_item_for_board(conn, board["id"], item_id)
            if item is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            card_id = item["card_id"]
            items_t = _table(conn, "checklist_items")
            row = conn.execute(select(items_t).where(items_t.c.id == item_id).limit(1)).first()
            if row:
                new_val = not row._mapping["checked"]
                conn.execute(items_t.update().where(items_t.c.id == item_id).values(
                    checked=new_val, completed_at=utcnow() if new_val else None,
                ))
                if new_val:
                    log_audit(conn, context, "checklist", "checked checklist item", board_id=board["id"], object_id=card_id, after={"text": row._mapping.get("text")})
        return RedirectResponse(f"/boards/{slug}/cards/{card_id}", status_code=303)

    @app.post("/boards/{slug}/checklists/items/{item_id}/delete")
    def checklist_item_delete(slug: str, item_id: int, context: CurrentContext):
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug, min_role="editor")
            item = None if board is None else _checklist_item_for_board(conn, board["id"], item_id)
            if item is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            card_id = item["card_id"]
            items_t = _table(conn, "checklist_items")
            log_audit(conn, context, "checklist", "deleted checklist item", board_id=board["id"], object_id=card_id)
            conn.execute(items_t.delete().where(items_t.c.id == item_id))
        return RedirectResponse(f"/boards/{slug}/cards/{card_id}", status_code=303)

    # --- Notifications & Watch ---

    @app.get("/notifications", response_class=HTMLResponse)
    def notifications_page(request: Request, context: CurrentContext):
        with transaction(engine) as conn:
            items = fetch_notifications(conn, context.user_id, limit=100)
            count = unread_count(conn, context.user_id)
            boards_sidebar = _user_boards(conn, context.user_id)
        return templates.TemplateResponse(request, "notifications.html", {
            "notifications": items,
            "unread_count": count,
            "context": context,
            "boards": boards_sidebar,
        })

    @app.get("/api/notifications/unread")
    def api_notifications_unread(context: CurrentContext):
        with transaction(engine) as conn:
            count = unread_count(conn, context.user_id)
            items = fetch_notifications(conn, context.user_id, limit=10)
        return JSONResponse({
            "count": count,
            "notifications": [
                {
                    "id": n["id"],
                    "text": n["text"],
                    "url": n["url"],
                    "time_ago": n["time_ago"],
                    "read": n["read"],
                    "actor_name": n.get("actor_name"),
                    "actor_color": n.get("actor_color"),
                }
                for n in items
            ],
        })

    @app.get("/notifications/panel", response_class=HTMLResponse)
    def notifications_panel(request: Request, context: CurrentContext):
        with transaction(engine) as conn:
            items = fetch_notifications(conn, context.user_id, limit=10)
        return templates.TemplateResponse(request, "partials/notifications_panel.html", {
            "notifications": items,
        })

    @app.post("/notifications/{notification_id}/read")
    def notification_read(notification_id: int, context: CurrentContext):
        with transaction(engine) as conn:
            mark_notification_read(conn, context.user_id, notification_id)
        return RedirectResponse("/notifications", status_code=303)

    @app.post("/notifications/read-all")
    def notifications_read_all(context: CurrentContext):
        with transaction(engine) as conn:
            mark_all_read(conn, context.user_id)
        return RedirectResponse("/notifications", status_code=303)

    @app.post("/boards/{slug}/cards/{card_id}/watch")
    def card_watch(slug: str, card_id: int, context: CurrentContext):
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug)
            if board is None or _card_for_board(conn, board["id"], card_id) is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            ensure_card_watcher(conn, card_id, context.user_id)
            log_audit(conn, context, "card", "watch", board_id=board["id"], object_id=card_id)
        return RedirectResponse(f"/boards/{slug}/cards/{card_id}", status_code=303)

    @app.post("/boards/{slug}/cards/{card_id}/unwatch")
    def card_unwatch(slug: str, card_id: int, context: CurrentContext):
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug)
            if board is None or _card_for_board(conn, board["id"], card_id) is None:
                return RedirectResponse(f"/boards/{slug}", status_code=303)
            remove_card_watcher(conn, card_id, context.user_id)
            log_audit(conn, context, "card", "unwatch", board_id=board["id"], object_id=card_id)
        return RedirectResponse(f"/boards/{slug}/cards/{card_id}", status_code=303)

    @app.post("/boards/{slug}/watch")
    def board_watch(slug: str, context: CurrentContext):
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug)
            if board:
                ensure_board_watcher(conn, board["id"], context.user_id)
                log_audit(conn, context, "board", "watch", board_id=board["id"])
        return RedirectResponse(f"/boards/{slug}", status_code=303)

    @app.post("/boards/{slug}/unwatch")
    def board_unwatch(slug: str, context: CurrentContext):
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug)
            if board:
                remove_board_watcher(conn, board["id"], context.user_id)
                log_audit(conn, context, "board", "unwatch", board_id=board["id"])
        return RedirectResponse(f"/boards/{slug}", status_code=303)

    @app.get("/search", response_class=HTMLResponse)
    def search_page(request: Request, context: CurrentContext, q: str = ""):
        q = q.strip()
        if not q:
            return RedirectResponse("/", status_code=303)
        with transaction(engine) as conn:
            data = global_search(conn, context.user_id, q)
            boards_sidebar = _user_boards(conn, context.user_id)
        return templates.TemplateResponse(request, "search.html", {
            "query": data["query"],
            "groups": data["groups"],
            "total": data["total"],
            "context": context,
            "boards": boards_sidebar,
        })

    @app.get("/api/search")
    def api_search(context: CurrentContext, q: str = "", limit: int = 10):
        limit = min(max(limit, 1), 50)
        with transaction(engine) as conn:
            data = global_search(conn, context.user_id, q, limit=limit)
        flat = []
        for group in data["groups"]:
            for item in group["results"]:
                flat.append({
                    "type": item["type"],
                    "id": item["id"],
                    "title": item["title"],
                    "subtitle": item.get("subtitle", ""),
                    "board_name": group["board_name"],
                    "board_slug": group["board_slug"],
                    "url": item["url"],
                })
        return JSONResponse({"query": data["query"], "results": flat, "total": data["total"]})

    @app.get("/activity", response_class=HTMLResponse)
    def activity_page(request: Request, context: CurrentContext, offset: int = 0):
        offset = max(offset, 0)
        with transaction(engine) as conn:
            board_ids = _user_board_ids(conn, context.user_id)
            entries, has_more = fetch_activity_entries(
                conn, board_ids=board_ids, offset=offset, limit=50,
            )
            ctx = _activity_context(
                entries, has_more=has_more, offset=offset, load_more_url="/activity",
            )
            boards_sidebar = _user_boards(conn, context.user_id)
        template = "partials/activity_entries.html" if request.headers.get("HX-Request") else "activity.html"
        return templates.TemplateResponse(request, template, {
            "context": context, "boards": boards_sidebar, **ctx,
        })

    @app.get("/boards/{slug}/activity", response_class=HTMLResponse)
    def board_activity_page(request: Request, slug: str, context: CurrentContext, offset: int = 0):
        _ = get_translator(request, context.locale)
        offset = max(offset, 0)
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug)
            if board is None:
                return templates.TemplateResponse(
                    request, "error.html",
                    {"message": _("Board not found"), "context": context},
                    status_code=404,
                )
            entries, has_more = fetch_activity_entries(
                conn, board_id=board["id"], offset=offset, limit=50,
            )
            ctx = _activity_context(
                entries, has_more=has_more, offset=offset,
                load_more_url=f"/boards/{slug}/activity",
            )
            boards_sidebar = _user_boards(conn, context.user_id)
        template = "partials/activity_entries.html" if request.headers.get("HX-Request") else "activity.html"
        return templates.TemplateResponse(request, template, {
            "context": context, "boards": boards_sidebar,
            "title": _("Activity: {name}").format(name=board["name"]),
            "subtitle": _("Recent actions on this board"),
            **ctx,
        })

    @app.get("/boards/{slug}/cards/{card_id}/activity", response_class=HTMLResponse)
    def card_activity_page(request: Request, slug: str, card_id: int, context: CurrentContext, offset: int = 0):
        _ = get_translator(request, context.locale)
        offset = max(offset, 0)
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug)
            if board is None:
                return templates.TemplateResponse(
                    request, "error.html",
                    {"message": _("Board not found"), "context": context},
                    status_code=404,
                )
            card = _card_for_board(conn, board["id"], card_id)
            if card is None:
                return templates.TemplateResponse(
                    request, "error.html",
                    {"message": _("Card not found"), "context": context},
                    status_code=404,
                )
            entries, has_more = fetch_activity_entries(
                conn, board_id=board["id"], card_id=card_id, offset=offset, limit=50,
            )
            ctx = _activity_context(
                entries, has_more=has_more, offset=offset,
                load_more_url=f"/boards/{slug}/cards/{card_id}/activity",
            )
            boards_sidebar = _user_boards(conn, context.user_id)
        template = "partials/activity_entries.html" if request.headers.get("HX-Request") else "activity.html"
        return templates.TemplateResponse(request, template, {
            "context": context, "boards": boards_sidebar,
            "title": _("Activity: {name}").format(name=card["title"]),
            "subtitle": _("Recent actions on {name}").format(name=board["name"]),
            **ctx,
        })

    @app.get("/stats", response_class=HTMLResponse)
    def stats_page(request: Request, context: CurrentContext):
        with transaction(engine) as conn:
            board_ids = _user_board_ids(conn, context.user_id)
            chart_data = build_chart_payload(conn, board_ids=board_ids) if board_ids else {
                "summary": {"total_cards": 0, "completed": 0, "in_progress": 0, "overdue": 0},
                "daily_activity": {"labels": [], "values": []},
                "action_breakdown": {"labels": [], "values": []},
                "throughput_weekly": {"labels": [], "created": [], "completed": []},
                "by_column": [], "by_priority": [], "by_assignee": [],
                "avg_cycle_time_days": None,
            }
            board_links = [{"name": b["name"], "slug": b["slug"]} for b in _user_boards(conn, context.user_id)]
            payload = _stats_template_context(
                conn, context, board_ids=board_ids, chart_data=chart_data, board_links=board_links,
            )
        return templates.TemplateResponse(request, "stats.html", payload)

    @app.get("/stats/users/{user_id}", response_class=HTMLResponse)
    def stats_user_page(request: Request, user_id: int, context: CurrentContext):
        _ = get_translator(request, context.locale)
        with transaction(engine) as conn:
            if not _can_view_user_stats(conn, context, user_id):
                return templates.TemplateResponse(
                    request, "error.html",
                    {"message": _("Access denied"), "context": context},
                    status_code=403,
                )
            users_t = _table(conn, "sys_users")
            user = conn.execute(select(users_t).where(users_t.c.id == user_id).limit(1)).first()
            if user is None:
                return templates.TemplateResponse(
                    request, "error.html",
                    {"message": _("User not found"), "context": context},
                    status_code=404,
                )
            user = dict(user._mapping)
            board_ids = _user_board_ids(conn, context.user_id)
            chart_data = build_chart_payload(conn, board_ids=board_ids, user_id=user_id)
            payload = _stats_template_context(
                conn, context, board_ids=board_ids, chart_data=chart_data,
                page_title=_("Statistics: {name}").format(name=user["name"]),
                page_subtitle=_("Personal metrics across shared boards."),
            )
        return templates.TemplateResponse(request, "stats.html", payload)

    @app.get("/stats/boards/{slug}", response_class=HTMLResponse)
    def stats_board_page(request: Request, slug: str, context: CurrentContext):
        _ = get_translator(request, context.locale)
        with transaction(engine) as conn:
            board = _board_with_access(conn, context, slug)
            if board is None:
                return templates.TemplateResponse(
                    request, "error.html",
                    {"message": _("Board not found"), "context": context},
                    status_code=404,
                )
            chart_data = build_chart_payload(conn, board_id=board["id"])
            payload = _stats_template_context(
                conn, context, board_ids=[board["id"]], chart_data=chart_data,
                page_title=_("Statistics: {name}").format(name=board["name"]),
                page_subtitle=_("Board metrics and flow."),
                show_board_progress=True,
                show_cfd=True,
            )
        return templates.TemplateResponse(request, "stats.html", payload)

    @app.get("/api/stats/activity-data")
    def api_stats_activity_data(
        context: CurrentContext,
        scope: str = "global",
        user_id: int | None = None,
        board_slug: str | None = None,
    ):
        with transaction(engine) as conn:
            if scope == "board":
                if not board_slug:
                    return JSONResponse({"error": "board_slug required"}, status_code=400)
                board = _board_with_access(conn, context, board_slug)
                if board is None:
                    return JSONResponse({"error": "Board not found"}, status_code=404)
                data = build_chart_payload(conn, board_id=board["id"])
            elif scope == "user":
                target_id = user_id if user_id is not None else context.user_id
                if not _can_view_user_stats(conn, context, target_id):
                    return JSONResponse({"error": "Access denied"}, status_code=403)
                board_ids = _user_board_ids(conn, context.user_id)
                data = build_chart_payload(conn, board_ids=board_ids, user_id=target_id)
            else:
                board_ids = _user_board_ids(conn, context.user_id)
                data = build_chart_payload(conn, board_ids=board_ids)
        return JSONResponse(data)

    @app.get("/users", response_class=HTMLResponse)
    def users_page(request: Request, context: CurrentContext):
        if not context.is_admin:
            return templates.TemplateResponse(request, "error.html",
                {"message": "Admin access required", "context": context}, status_code=403)
        with transaction(engine) as conn:
            users_t = _table(conn, "sys_users")
            all_users = conn.execute(select(users_t).order_by(users_t.c.created_at)).all()
            boards_sidebar = _user_boards(conn, context.user_id)
        return templates.TemplateResponse(request, "users.html", {
            "all_users": [dict(u._mapping) for u in all_users],
            "context": context, "boards": boards_sidebar,
        })

    def _admin_or_403(request, context):
        if not context.is_admin:
            return templates.TemplateResponse(request, "error.html",
                {"message": "Admin access required", "context": context}, status_code=403)
        return None

    @app.get("/users/new", response_class=HTMLResponse)
    def user_new_form(request: Request, context: CurrentContext):
        err = _admin_or_403(request, context)
        if err:
            return err
        with transaction(engine) as conn:
            boards_sidebar = _user_boards(conn, context.user_id)
        return templates.TemplateResponse(request, "user_form.html", {
            "user": {}, "is_new": True, "context": context, "boards": boards_sidebar,
        })

    @app.post("/users/new")
    async def user_create(request: Request, context: CurrentContext):
        _ = get_translator(request, context.locale)
        err = _admin_or_403(request, context)
        if err:
            return err
        form = dict(await request.form())
        name = form.get("name", "").strip()
        email_addr = form.get("email", "").strip().lower()
        password = form.get("password", "")
        role = form.get("role", "member")
        if role not in ("admin", "member"):
            role = "member"
        if not name or not email_addr or not password:
            with transaction(engine) as conn:
                boards_sidebar = _user_boards(conn, context.user_id)
            return templates.TemplateResponse(request, "user_form.html", {
                "user": {"name": name, "email": email_addr, "role": role},
                "is_new": True, "error": _("All fields are required"),
                "context": context, "boards": boards_sidebar,
            }, status_code=400)
        with transaction(engine) as conn:
            if email_exists(conn, email_addr):
                boards_sidebar = _user_boards(conn, context.user_id)
                return templates.TemplateResponse(request, "user_form.html", {
                    "user": {"name": name, "email": email_addr, "role": role},
                    "is_new": True, "error": _("Email {email} is already taken").format(email=email_addr),
                    "context": context, "boards": boards_sidebar,
                }, status_code=400)
            users_t = _table(conn, "sys_users")
            result = conn.execute(users_t.insert().values(
                email=email_addr, name=name,
                password_hash=hash_password(password),
                avatar_color=next_avatar_color(conn),
                role=role, is_active=True,
            ))
            new_id = result.inserted_primary_key[0]
            log_audit(conn, context, "user", "created user",
                      object_id=new_id, after={"name": name, "email": email_addr, "role": role})
        return toast_redirect("/users", _("User {name} created").format(name=name))

    @app.get("/users/{user_id}/edit", response_class=HTMLResponse)
    def user_edit_form(request: Request, user_id: int, context: CurrentContext):
        _ = get_translator(request, context.locale)
        err = _admin_or_403(request, context)
        if err:
            return err
        with transaction(engine) as conn:
            users_t = _table(conn, "sys_users")
            row = conn.execute(select(users_t).where(users_t.c.id == user_id).limit(1)).first()
            if row is None:
                return templates.TemplateResponse(request, "error.html",
                    {"message": _("User not found"), "context": context}, status_code=404)
            boards_sidebar = _user_boards(conn, context.user_id)
        return templates.TemplateResponse(request, "user_form.html", {
            "user": dict(row._mapping), "is_new": False,
            "context": context, "boards": boards_sidebar,
        })

    @app.post("/users/{user_id}/edit")
    async def user_update(request: Request, user_id: int, context: CurrentContext):
        _ = get_translator(request, context.locale)
        err = _admin_or_403(request, context)
        if err:
            return err
        form = dict(await request.form())
        name = form.get("name", "").strip()
        email_addr = form.get("email", "").strip().lower()
        role = form.get("role", "member")
        if role not in ("admin", "member"):
            role = "member"
        is_active = form.get("is_active") == "1"
        if not name or not email_addr:
            with transaction(engine) as conn:
                users_t = _table(conn, "sys_users")
                row = conn.execute(select(users_t).where(users_t.c.id == user_id).limit(1)).first()
                boards_sidebar = _user_boards(conn, context.user_id)
            user = dict(row._mapping) if row else {}
            user.update({"name": name, "email": email_addr, "role": role, "is_active": is_active})
            return templates.TemplateResponse(request, "user_form.html", {
                "user": user, "is_new": False,
                "error": _("Name and email are required"),
                "context": context, "boards": boards_sidebar,
            }, status_code=400)
        with transaction(engine) as conn:
            users_t = _table(conn, "sys_users")
            row = conn.execute(select(users_t).where(users_t.c.id == user_id).limit(1)).first()
            if row is None:
                return templates.TemplateResponse(request, "error.html",
                    {"message": _("User not found"), "context": context}, status_code=404)
            current = dict(row._mapping)

            # Guard against removing the last admin (demotion or deactivation).
            was_admin = current["role"] == "admin" and current["is_active"]
            losing_admin = was_admin and (role != "admin" or not is_active)
            if losing_admin:
                try:
                    assert_not_last_admin(conn, user_id)
                except PermissionDenied as exc:
                    boards_sidebar = _user_boards(conn, context.user_id)
                    return templates.TemplateResponse(request, "user_form.html", {
                        "user": current, "is_new": False, "error": str(exc),
                        "context": context, "boards": boards_sidebar,
                    }, status_code=400)

            if email_exists(conn, email_addr, exclude_id=user_id):
                boards_sidebar = _user_boards(conn, context.user_id)
                return templates.TemplateResponse(request, "user_form.html", {
                    "user": current, "is_new": False,
                    "error": _("Email {email} is already taken").format(email=email_addr),
                    "context": context, "boards": boards_sidebar,
                }, status_code=400)

            conn.execute(users_t.update().where(users_t.c.id == user_id).values(
                name=name, email=email_addr, role=role, is_active=is_active,
            ))
            log_audit(conn, context, "user", "updated user",
                      object_id=user_id, after={"name": name, "email": email_addr, "role": role, "is_active": is_active})
        return toast_redirect("/users", _("User updated"))

    @app.post("/users/{user_id}/reset-password")
    async def user_reset_password(request: Request, user_id: int, context: CurrentContext):
        _ = get_translator(request, context.locale)
        err = _admin_or_403(request, context)
        if err:
            return err
        form = dict(await request.form())
        password = form.get("password", "")
        if not password:
            return RedirectResponse(f"/users/{user_id}/edit", status_code=303)
        with transaction(engine) as conn:
            users_t = _table(conn, "sys_users")
            row = conn.execute(select(users_t.c.id).where(users_t.c.id == user_id).limit(1)).first()
            if row is None:
                return templates.TemplateResponse(request, "error.html",
                    {"message": _("User not found"), "context": context}, status_code=404)
            conn.execute(users_t.update().where(users_t.c.id == user_id).values(
                password_hash=hash_password(password),
            ))
            log_audit(conn, context, "user", "reset password", object_id=user_id)
        return toast_redirect(f"/users/{user_id}/edit", _("Password reset"))

    @app.post("/users/{user_id}/deactivate")
    def user_deactivate(user_id: int, context: CurrentContext):
        if not context.is_admin:
            return RedirectResponse("/users", status_code=303)
        with transaction(engine) as conn:
            users_t = _table(conn, "sys_users")
            try:
                assert_not_last_admin(conn, user_id)
            except PermissionDenied:
                return RedirectResponse("/users", status_code=303)
            conn.execute(users_t.update().where(users_t.c.id == user_id).values(is_active=False))
            log_audit(conn, context, "user", "deactivated user", object_id=user_id)
        return RedirectResponse("/users", status_code=303)

    @app.post("/users/{user_id}/activate")
    def user_activate(user_id: int, context: CurrentContext):
        if not context.is_admin:
            return RedirectResponse("/users", status_code=303)
        with transaction(engine) as conn:
            users_t = _table(conn, "sys_users")
            conn.execute(users_t.update().where(users_t.c.id == user_id).values(is_active=True))
            log_audit(conn, context, "user", "activated user", object_id=user_id)
        return RedirectResponse("/users", status_code=303)

    @app.get("/archive", response_class=HTMLResponse)
    def archive_page(request: Request, context: CurrentContext):
        with transaction(engine) as conn:
            boards_t = _table(conn, "sys_boards")
            cards_t = _table(conn, "cards")
            columns_t = _table(conn, "columns")
            members = _table(conn, "sys_board_members")

            board_ids = [r._mapping["board_id"] for r in conn.execute(
                select(members.c.board_id).where(members.c.user_id == context.user_id)
            ).all()]

            archived_boards = conn.execute(
                select(boards_t).where(boards_t.c.id.in_(board_ids) if board_ids else boards_t.c.id == -1).where(boards_t.c.archived.is_(True))
            ).all() if board_ids else []

            archived_cards = conn.execute(
                select(cards_t).where(
                    and_(cards_t.c.board_id.in_(board_ids) if board_ids else cards_t.c.id == -1,
                         cards_t.c.archived.is_(True))
                ).order_by(cards_t.c.archived_at.desc()).limit(50)
            ).all() if board_ids else []

            # Archived columns with their board name for context.
            archived_columns = []
            if board_ids:
                rows = conn.execute(
                    select(columns_t, boards_t.c.name.label("board_name"))
                    .select_from(columns_t.join(boards_t, columns_t.c.board_id == boards_t.c.id))
                    .where(and_(columns_t.c.board_id.in_(board_ids), columns_t.c.archived.is_(True)))
                    .order_by(columns_t.c.archived_at.desc()).limit(50)
                ).all()
                archived_columns = [dict(r._mapping) for r in rows]

            restore_ids = _restore_board_ids(conn, context.user_id, context.is_admin)
            boards_sidebar = _user_boards(conn, context.user_id)
        return templates.TemplateResponse(request, "archive.html", {
            "archived_boards": [
                {**dict(b._mapping), "can_restore": b._mapping["id"] in restore_ids}
                for b in archived_boards
            ],
            "archived_cards": [
                {**dict(c._mapping), "can_restore": c._mapping["board_id"] in restore_ids}
                for c in archived_cards
            ],
            "archived_columns": [
                {**col, "can_restore": col["board_id"] in restore_ids}
                for col in archived_columns
            ],
            "context": context, "boards": boards_sidebar,
        })

    def _restore_or_404(request, context):
        return templates.TemplateResponse(request, "error.html",
            {"message": "Item not found or you don't have permission to restore it",
             "context": context}, status_code=404)

    def _require_owner_or_404(conn, ctx: RequestContext, board_id: int, request: Request):
        try:
            require_board_access(conn, ctx, board_id, min_role="owner")
        except PermissionDenied:
            return _restore_or_404(request, ctx)
        return None

    @app.post("/archive/boards/{board_id}/restore")
    def archive_restore_board(request: Request, board_id: int, context: CurrentContext):
        _ = get_translator(request, context.locale)
        with transaction(engine) as conn:
            boards_t = _table(conn, "sys_boards")
            row = conn.execute(select(boards_t).where(boards_t.c.id == board_id).limit(1)).first()
            if row is None:
                return _restore_or_404(request, context)
            denied = _require_owner_or_404(conn, context, board_id, request)
            if denied:
                return denied
            conn.execute(boards_t.update().where(boards_t.c.id == board_id).values(
                archived=False, archived_at=None))
            log_audit(conn, context, "board", "restored board",
                      board_id=board_id, object_id=board_id, after={"name": row._mapping["name"]})
        return toast_redirect("/archive", _("Board restored"))

    @app.post("/archive/columns/{column_id}/restore")
    def archive_restore_column(request: Request, column_id: int, context: CurrentContext):
        _ = get_translator(request, context.locale)
        with transaction(engine) as conn:
            columns_t = _table(conn, "columns")
            row = conn.execute(select(columns_t).where(columns_t.c.id == column_id).limit(1)).first()
            if row is None:
                return _restore_or_404(request, context)
            board_id = row._mapping["board_id"]
            denied = _require_owner_or_404(conn, context, board_id, request)
            if denied:
                return denied
            archived_at = row._mapping["archived_at"]
            if archived_at is not None:
                cards_t = _table(conn, "cards")
                conn.execute(
                    cards_t.update()
                    .where(
                        and_(
                            cards_t.c.column_id == column_id,
                            cards_t.c.archived.is_(True),
                            cards_t.c.archived_at == archived_at,
                        )
                    )
                    .values(archived=False, archived_at=None)
                )
            conn.execute(columns_t.update().where(columns_t.c.id == column_id).values(
                archived=False, archived_at=None))
            log_audit(conn, context, "column", "restored column",
                      board_id=board_id, object_id=column_id, after={"name": row._mapping["name"]})
        return toast_redirect("/archive", _("Column restored"))

    @app.post("/archive/cards/{card_id}/restore")
    def archive_restore_card(request: Request, card_id: int, context: CurrentContext):
        _ = get_translator(request, context.locale)
        with transaction(engine) as conn:
            cards_t = _table(conn, "cards")
            row = conn.execute(select(cards_t).where(cards_t.c.id == card_id).limit(1)).first()
            if row is None:
                return _restore_or_404(request, context)
            board_id = row._mapping["board_id"]
            denied = _require_owner_or_404(conn, context, board_id, request)
            if denied:
                return denied
            values = {"archived": False, "archived_at": None}
            # If the card's column is archived too, the restored card would be
            # invisible; move it to the first active column instead.
            if _column_for_board(conn, board_id, row._mapping["column_id"]) is None:
                columns_t = _table(conn, "columns")
                target = conn.execute(
                    select(columns_t.c.id)
                    .where(and_(columns_t.c.board_id == board_id,
                                columns_t.c.archived.is_(False)))
                    .order_by(columns_t.c.position).limit(1)
                ).first()
                if target is None:
                    return toast_redirect(
                        "/archive", _("Restore a column of this board first")
                    )
                values["column_id"] = target._mapping["id"]
            conn.execute(cards_t.update().where(cards_t.c.id == card_id).values(**values))
            log_audit(conn, context, "card", "restored card",
                      board_id=board_id, object_id=card_id, after={"title": row._mapping["title"]})
        return toast_redirect("/archive", _("Card restored"))

    @app.get("/profile", response_class=HTMLResponse)
    def profile_page(request: Request, context: CurrentContext,
                     profile_error: str | None = None,
                     password_error: str | None = None,
                     password_changed: bool = False):
        with transaction(engine) as conn:
            users_t = _table(conn, "sys_users")
            row = conn.execute(select(users_t).where(users_t.c.id == context.user_id).limit(1)).first()
            boards_sidebar = _user_boards(conn, context.user_id)
        return templates.TemplateResponse(request, "profile.html", {
            "user": dict(row._mapping) if row else {},
            "profile_error": profile_error,
            "password_error": password_error,
            "password_changed": password_changed,
            "context": context, "boards": boards_sidebar,
        })

    @app.post("/profile")
    async def profile_update(request: Request, context: CurrentContext):
        _ = get_translator(request, context.locale)
        form = dict(await request.form())
        name = form.get("name", "").strip()
        email_addr = form.get("email", "").strip().lower()
        avatar_color = _valid_color(form.get("avatar_color"), "#F59E0B")
        bio = form.get("bio", "").strip() or None
        if not name or not email_addr:
            with transaction(engine) as conn:
                users_t = _table(conn, "sys_users")
                row = conn.execute(select(users_t).where(users_t.c.id == context.user_id).limit(1)).first()
                boards_sidebar = _user_boards(conn, context.user_id)
            user = dict(row._mapping) if row else {}
            user.update({"name": name, "email": email_addr, "avatar_color": avatar_color, "bio": bio})
            return templates.TemplateResponse(request, "profile.html", {
                "user": user,
                "profile_error": _("Name and email are required"),
                "context": context, "boards": boards_sidebar,
            }, status_code=400)
        with transaction(engine) as conn:
            if email_exists(conn, email_addr, exclude_id=context.user_id):
                users_t = _table(conn, "sys_users")
                row = conn.execute(select(users_t).where(users_t.c.id == context.user_id).limit(1)).first()
                boards_sidebar = _user_boards(conn, context.user_id)
                user = dict(row._mapping) if row else {}
                user.update({"name": name, "email": email_addr, "avatar_color": avatar_color, "bio": bio})
                return templates.TemplateResponse(request, "profile.html", {
                    "user": user,
                    "profile_error": _("Email {email} is already taken").format(email=email_addr),
                    "context": context, "boards": boards_sidebar,
                }, status_code=400)
            users_t = _table(conn, "sys_users")
            conn.execute(users_t.update().where(users_t.c.id == context.user_id).values(
                name=name, email=email_addr, avatar_color=avatar_color, bio=bio,
            ))
            log_audit(conn, context, "user", "updated profile",
                      object_id=context.user_id,
                      after={"name": name, "email": email_addr, "avatar_color": avatar_color})
        return toast_redirect("/profile", _("Profile saved"))

    @app.post("/profile/password")
    async def profile_password(request: Request, context: CurrentContext):
        _ = get_translator(request, context.locale)
        form = dict(await request.form())
        current_password = form.get("current_password", "")
        new_password = form.get("new_password", "")
        with transaction(engine) as conn:
            users_t = _table(conn, "sys_users")
            row = conn.execute(select(users_t).where(users_t.c.id == context.user_id).limit(1)).first()
            user_data = dict(row._mapping) if row else {}
            boards_sidebar = _user_boards(conn, context.user_id)
            if not verify_password(current_password, user_data.get("password_hash")):
                return templates.TemplateResponse(request, "profile.html", {
                    "user": user_data, "password_error": _("Current password is incorrect"),
                    "context": context, "boards": boards_sidebar,
                }, status_code=400)
            if not new_password:
                return templates.TemplateResponse(request, "profile.html", {
                    "user": user_data, "password_error": _("New password cannot be empty"),
                    "context": context, "boards": boards_sidebar,
                }, status_code=400)
            conn.execute(users_t.update().where(users_t.c.id == context.user_id).values(
                password_hash=hash_password(new_password),
            ))
            log_audit(conn, context, "user", "changed password", object_id=context.user_id)
        return templates.TemplateResponse(request, "profile.html", {
            "user": user_data, "password_changed": True,
            "context": context, "boards": boards_sidebar,
        })

    @app.post("/profile/preferences")
    async def profile_preferences(request: Request, context: CurrentContext):
        _ = get_translator(request, context.locale)
        form = dict(await request.form())
        email_notifications = form.get("email_notifications") == "1"
        from openboard.i18n import normalize_locale

        new_locale = normalize_locale(form.get("locale", "").strip()) or context.locale
        with transaction(engine) as conn:
            users_t = _table(conn, "sys_users")
            conn.execute(users_t.update().where(users_t.c.id == context.user_id).values(
                email_notifications=email_notifications,
                locale=new_locale,
            ))
            log_audit(conn, context, "user", "updated preferences",
                      object_id=context.user_id,
                      after={"email_notifications": email_notifications, "locale": new_locale})
        response = toast_redirect("/profile", _("Preferences saved"))
        set_locale_cookie(response, new_locale)
        return response


    return app
