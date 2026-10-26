"""Regression tests for issues found during the code review."""
from __future__ import annotations

import json

from fastapi.testclient import TestClient
from sqlalchemy import select

from openboard.core.board_io import export_board_csv
from openboard.core.comments import render_comment_body
from openboard.core.naming import slugify
from openboard.core.security import hash_password, verify_password
from openboard.db import transaction
from openboard.web.app import _tojson_filter, safe_redirect_path


def _tables(engine):
    return engine._openboard_metadata.tables


def _login(client: TestClient, email: str, password: str):
    return client.post(
        "/login", data={"email": email, "password": password}, follow_redirects=False
    )


# --- Auth / redirects -------------------------------------------------------


def test_login_honours_hidden_next_field(app_state) -> None:
    _, client = app_state
    response = client.post(
        "/login",
        data={"email": "admin@example.local", "password": "admin", "next": "/stats"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/stats"


def test_login_rejects_backslash_open_redirect(app_state) -> None:
    _, client = app_state
    response = client.post(
        "/login",
        data={"email": "admin@example.local", "password": "admin", "next": "/\\evil.example"},
        follow_redirects=False,
    )
    assert response.headers["location"] == "/"


def test_safe_redirect_path() -> None:
    assert safe_redirect_path("/boards/x?y=1") == "/boards/x?y=1"
    for bad in ("//evil", "/\\evil", "https://evil", "/\tevil", "", None):
        assert safe_redirect_path(bad) == "/"


def test_unauthenticated_redirect_encodes_next(app_state) -> None:
    _, client = app_state
    response = client.get("/search?q=a&b=c", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=/search%3Fq%3Da%26b%3Dc"


def test_long_password_does_not_crash() -> None:
    long_pw = "x" * 100
    hashed = hash_password(long_pw)
    assert verify_password(long_pw, hashed)
    assert not verify_password("wrong", hashed)
    assert not verify_password("x", "not-a-bcrypt-hash")


def test_login_with_long_password_returns_401(app_state) -> None:
    _, client = app_state
    assert _login(client, "admin@example.local", "a" * 200).status_code == 401


def test_login_email_case_insensitive(app_state) -> None:
    _, client = app_state
    response = _login(client, "  Admin@Example.Local ", "admin")
    assert response.status_code == 303


# --- XSS / rendering --------------------------------------------------------


def test_tojson_escapes_script_breakout() -> None:
    out = str(_tojson_filter({"name": "</script><script>alert('x')</script>"}))
    assert "</script>" not in out
    assert "'" not in out
    assert json.loads(out)["name"] == "</script><script>alert('x')</script>"


def test_stats_page_escapes_column_names(auth_client: TestClient) -> None:
    auth_client.post(
        "/boards/product-development/columns",
        data={"name": "</script><script>alert(1)</script>"},
    )
    html = auth_client.get("/stats/boards/product-development").text
    assert "</script><script>alert(1)" not in html


def test_confirm_dialog_with_quote_in_name(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    with transaction(engine) as conn:
        users = _tables(engine)["sys_users"]
        conn.execute(users.update().where(users.c.email == "manager@example.local")
                     .values(name="O'Brien');alert(1);//"))
    html = auth_client.get("/users").text
    # The name must only appear HTML-escaped inside a data attribute, never
    # inside inline JavaScript.
    assert "confirm('Deactivate" not in html
    assert "data-confirm=" in html


def test_comment_mentions_with_backslash_in_name(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    with transaction(engine) as conn:
        users = _tables(engine)["sys_users"]
        conn.execute(users.update().where(users.c.email == "admin@example.local")
                     .values(name="Ad\\min \\1"))
    response = auth_client.get("/boards/product-development/cards/1")
    assert response.status_code == 200


def test_render_comment_body_mentions() -> None:
    members = [{"name": "Jane Doe", "email": "jane@example.local"},
               {"name": "x<b>", "email": "evil@example.local"}]
    html = str(render_comment_body("hi @JaneDoe and @jane, @x<b> <i>", members))
    assert html.count('<span class="text-primary font-medium">@Jane Doe</span>') == 2
    assert "<b>" not in html and "<i>" not in html
    assert "@x&lt;b&gt;</span>" in html


# --- Slugs ------------------------------------------------------------------


def test_board_named_new_gets_reachable_slug(auth_client: TestClient) -> None:
    response = auth_client.post("/boards/new", data={"name": "New"}, follow_redirects=False)
    location = response.headers["location"]
    assert not location.startswith("/boards/new?")
    slug = location.split("?")[0].rsplit("/", 1)[-1]
    assert auth_client.get(f"/boards/{slug}").status_code == 200


def test_slugify_transliterates_cyrillic() -> None:
    assert slugify("Разработка продукта") == "razrabotka-produkta"
    assert slugify("Café Plan") == "cafe-plan"
    assert slugify("!!!") == "board"
    assert len(slugify("a" * 500)) <= 80


# --- Input validation -------------------------------------------------------


def test_json_endpoints_reject_non_object(auth_client: TestClient) -> None:
    for path in (
        "/boards/product-development/cards/1/move",
        "/boards/product-development/columns/reorder",
        "/boards/product-development/cards/1/calendar-due",
    ):
        response = auth_client.post(path, content="[1, 2]",
                                    headers={"Content-Type": "application/json"})
        assert response.status_code == 400, path


def test_calendar_extreme_year(auth_client: TestClient) -> None:
    for month in ("9999-12", "0001-01", "abc"):
        response = auth_client.get(f"/boards/product-development/calendar?month={month}")
        assert response.status_code == 200, month


def test_import_rejects_malformed_files(auth_client: TestClient) -> None:
    payloads = [
        b"[1]",
        b'{"version": 1, "columns": "oops"}',
        b'{"version": 1, "columns": [{"name": "A"}], "cards": [{"column_index": 0}]}',
        b'{"version": 1, "columns": [{}]}',
    ]
    for raw in payloads:
        response = auth_client.post(
            "/boards/import",
            files={"file": ("b.json", raw, "application/json")},
            follow_redirects=False,
        )
        assert response.status_code == 303, raw
        assert response.headers["location"].startswith("/templates?toast="), raw


def test_import_sanitizes_values(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    payload = {
        "version": 1,
        "board": {"name": "Sanitized", "background_color": "red;background:url(x)"},
        "columns": [{"name": "Col", "color": "javascript:1", "wip_limit": -3}],
        "labels": [],
        "cards": [{"column_index": 99, "title": "T", "priority": 42,
                   "due_date": "not-a-date", "assignee_email": "manager@example.local"}],
    }
    response = auth_client.post(
        "/boards/import",
        files={"file": ("b.json", json.dumps(payload).encode(), "application/json")},
        follow_redirects=False,
    )
    assert response.status_code == 303
    t = _tables(engine)
    with transaction(engine) as conn:
        board = conn.execute(select(t["sys_boards"]).where(t["sys_boards"].c.name == "Sanitized")).first()
        assert board._mapping["background_color"] is None
        col = conn.execute(select(t["columns"]).where(t["columns"].c.board_id == board._mapping["id"])).first()
        assert col._mapping["color"] == "#6B7280"
        assert col._mapping["wip_limit"] is None
        card = conn.execute(select(t["cards"]).where(t["cards"].c.board_id == board._mapping["id"])).first()
        assert card._mapping["priority"] == 0
        assert card._mapping["due_date"] is None
        # Manager is not a member of the imported board -> not assigned.
        assert card._mapping["assigned_to"] is None


def test_colors_are_validated(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    auth_client.post(
        "/boards/product-development/labels",
        data={"name": "Evil", "color": "red\" onmouseover=\"alert(1)"},
    )
    auth_client.post(
        "/boards/product-development/columns",
        data={"name": "Styled", "color": "#123456", "wip_limit": "-1"},
    )
    t = _tables(engine)
    with transaction(engine) as conn:
        label = conn.execute(select(t["labels"]).where(t["labels"].c.name == "Evil")).first()
        assert label._mapping["color"] == "#3B82F6"
        col = conn.execute(select(t["columns"]).where(t["columns"].c.name == "Styled")).first()
        assert col._mapping["color"] == "#123456"
        assert col._mapping["wip_limit"] is None


def test_column_edit_keeps_name_when_blank(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    auth_client.post("/boards/product-development/columns/1/edit", data={"name": "  "})
    with transaction(engine) as conn:
        cols = _tables(engine)["columns"]
        name = conn.execute(select(cols.c.name).where(cols.c.id == 1)).scalar()
    assert name == "Backlog"


def test_csv_export_neutralizes_formulas(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    auth_client.post("/boards/product-development/columns/1/cards",
                     data={"title": "=HYPERLINK(\"http://evil\")"})
    with transaction(engine) as conn:
        csv_text = export_board_csv(conn, 1)
    assert "'=HYPERLINK" in csv_text
    assert "\n=HYPERLINK" not in csv_text


# --- Card move ordering -----------------------------------------------------


def test_card_move_reorders_positions(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    cards = _tables(engine)["cards"]
    with transaction(engine) as conn:
        before = [r._mapping["id"] for r in conn.execute(
            select(cards.c.id).where(cards.c.column_id == 2).order_by(cards.c.position)
        ).all()]
    assert len(before) >= 2
    moving = before[-1]
    auth_client.post(
        f"/boards/product-development/cards/{moving}/move",
        content=json.dumps({"column_id": 2, "position": 0}),
        headers={"Content-Type": "application/json"},
    )
    with transaction(engine) as conn:
        rows = conn.execute(
            select(cards.c.id, cards.c.position).where(cards.c.column_id == 2)
            .order_by(cards.c.position)
        ).all()
    after = [r._mapping["id"] for r in rows]
    assert after == [moving] + before[:-1]
    assert [r._mapping["position"] for r in rows] == list(range(len(rows)))


def test_reorder_within_column_does_not_notify_or_log_move(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    t = _tables(engine)
    auth_client.post(
        "/boards/product-development/cards/1/move",
        content=json.dumps({"column_id": 1, "position": 2}),
        headers={"Content-Type": "application/json"},
    )
    with transaction(engine) as conn:
        moved = conn.execute(
            select(t["sys_audit_log"].c.id).where(t["sys_audit_log"].c.operation == "moved card")
        ).first()
        notif = conn.execute(
            select(t["notifications"].c.id).where(t["notifications"].c.type == "card_moved")
        ).first()
    assert moved is None
    assert notif is None


# --- Privacy ----------------------------------------------------------------


def test_saved_template_excludes_comments_and_assignees(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    auth_client.post(
        "/boards/product-development/save-template",
        data={"name": "Private Check"},
    )
    t = _tables(engine)
    with transaction(engine) as conn:
        raw = conn.execute(
            select(t["sys_board_templates"].c.data_json)
            .where(t["sys_board_templates"].c.name == "Private Check")
        ).scalar()
    data = json.loads(raw)
    for card in data["cards"]:
        assert "comments" not in card
        assert "assignee_email" not in card
        assert "attachments" not in card
    assert "competitor analysis?" not in raw


def test_removed_member_stops_getting_notifications(auth_client: TestClient, app_state) -> None:
    engine, client = app_state
    t = _tables(engine)
    with transaction(engine) as conn:
        manager_id = conn.execute(
            select(t["sys_users"].c.id).where(t["sys_users"].c.email == "manager@example.local")
        ).scalar()
        conn.execute(t["card_watchers"].insert().values(card_id=1, user_id=manager_id))

    auth_client.post(f"/boards/product-development/members/{manager_id}/remove")
    auth_client.post(
        "/boards/product-development/cards/1/comments", data={"body": "secret update"}
    )
    with transaction(engine) as conn:
        notes = conn.execute(
            select(t["notifications"].c.id).where(t["notifications"].c.user_id == manager_id)
        ).all()
        watches = conn.execute(
            select(t["card_watchers"].c.card_id).where(t["card_watchers"].c.user_id == manager_id)
        ).all()
    assert notes == []
    assert watches == []


def test_search_skips_archived_boards(auth_client: TestClient) -> None:
    auth_client.post("/boards/product-development/archive")
    data = auth_client.get("/api/search?q=Bug").json()
    assert data["total"] == 0


# --- Archive / files --------------------------------------------------------


def test_restore_card_from_archived_column_moves_it(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    cards = _tables(engine)["cards"]
    auth_client.post("/boards/product-development/cards/1/archive")
    auth_client.post("/boards/product-development/columns/1/delete")
    auth_client.post("/archive/cards/1/restore")
    with transaction(engine) as conn:
        row = conn.execute(select(cards).where(cards.c.id == 1)).first()
    assert row._mapping["archived"] is False
    assert row._mapping["column_id"] != 1


def test_card_delete_removes_attachment_files(auth_client: TestClient, app_state, tmp_path) -> None:
    engine, _ = app_state
    auth_client.post(
        "/boards/product-development/cards/2/attachments",
        files={"file": ("note.txt", b"hello", "text/plain")},
    )
    att = _tables(engine)["attachments"]
    with transaction(engine) as conn:
        stored = conn.execute(select(att.c.stored_filename).where(att.c.card_id == 2)).scalar()
    from pathlib import Path

    assert Path(stored).exists()
    auth_client.post("/boards/product-development/cards/2/delete")
    assert not Path(stored).exists()


def test_sortable_loads_before_alpine(auth_client: TestClient) -> None:
    """Alpine runs init() hooks right after its deferred script executes, so
    SortableJS must come first or drag-and-drop silently breaks."""
    html = auth_client.get("/boards/product-development").text
    sortable = html.index("Sortable.min.js")
    alpine = html.index("alpinejs")
    assert sortable < alpine


def test_security_headers(auth_client: TestClient) -> None:
    response = auth_client.get("/")
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
