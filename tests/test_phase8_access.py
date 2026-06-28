from __future__ import annotations

import json

from fastapi.testclient import TestClient
from sqlalchemy import select

from openboard.db import transaction


def _seed_private_board(engine) -> int:
    meta = engine._openboard_metadata
    boards = meta.tables["sys_boards"]
    members = meta.tables["sys_board_members"]
    columns = meta.tables["columns"]
    cards = meta.tables["cards"]
    audit = meta.tables["sys_audit_log"]

    with transaction(engine) as conn:
        board_result = conn.execute(
            boards.insert().values(
                name="Private Board",
                slug="private-board",
                position=99,
                created_by=1,
            )
        )
        board_id = board_result.inserted_primary_key[0]
        conn.execute(members.insert().values(board_id=board_id, user_id=1, role="owner"))
        column_result = conn.execute(
            columns.insert().values(
                board_id=board_id,
                name="Private Column",
                position=0,
            )
        )
        card_result = conn.execute(
            cards.insert().values(
                board_id=board_id,
                column_id=column_result.inserted_primary_key[0],
                title="Private Card",
                position=0,
                created_by=1,
            )
        )
        card_id = card_result.inserted_primary_key[0]
        conn.execute(
            audit.insert().values(
                user_id=1,
                board_id=board_id,
                object_type="card",
                object_id=card_id,
                operation="created private card",
            )
        )
        return card_id


def _login_manager(client: TestClient) -> None:
    client.post("/logout")
    response = client.post(
        "/login",
        data={"email": "manager@example.local", "password": "manager"},
    )
    assert response.status_code == 200


def test_stats_only_include_accessible_boards(app_state) -> None:
    engine, client = app_state
    _seed_private_board(engine)
    _login_manager(client)

    response = client.get("/stats")

    assert response.status_code == 200
    assert "Statistics" in response.text
    assert "Private Column" not in response.text


def test_activity_only_includes_accessible_boards(app_state) -> None:
    engine, client = app_state
    _seed_private_board(engine)
    _login_manager(client)

    response = client.get("/activity")

    assert response.status_code == 200
    assert "created private card" not in response.text


def test_calendar_due_rejects_card_outside_board(app_state) -> None:
    engine, client = app_state
    private_card_id = _seed_private_board(engine)
    _login_manager(client)

    response = client.post(
        f"/boards/product-development/cards/{private_card_id}/calendar-due",
        content=json.dumps({"due_date": "2026-07-01"}),
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 404
    assert response.json() == {"ok": False}


def test_calendar_due_requires_editor(app_state) -> None:
    """A board viewer must not be able to change a card's due date.

    Regression: the calendar-due endpoint used to require only viewer access,
    letting viewers mutate cards.
    """
    engine, client = app_state

    # Demote manager to viewer on the product-development board.
    with transaction(engine) as conn:
        members = engine._openboard_metadata.tables["sys_board_members"]
        conn.execute(
            members.update()
            .where(members.c.board_id == 1, members.c.user_id == 2)
            .values(role="viewer")
        )
    _login_manager(client)

    response = client.post(
        "/boards/product-development/cards/1/calendar-due",
        content=json.dumps({"due_date": "2026-07-01"}),
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 403
    assert response.json()["ok"] is False


def test_card_delete_rejects_card_outside_board(app_state) -> None:
    engine, client = app_state
    private_card_id = _seed_private_board(engine)
    _login_manager(client)

    response = client.post(
        f"/boards/product-development/cards/{private_card_id}/delete",
        follow_redirects=False,
    )

    assert response.status_code == 303
    with transaction(engine) as conn:
        cards = engine._openboard_metadata.tables["cards"]
        row = conn.execute(select(cards.c.id).where(cards.c.id == private_card_id)).first()
        assert row is not None


def test_card_move_rejects_column_outside_board(app_state) -> None:
    engine, client = app_state
    _seed_private_board(engine)
    with transaction(engine) as conn:
        columns = engine._openboard_metadata.tables["columns"]
        private_column_id = conn.execute(
            select(columns.c.id).where(columns.c.name == "Private Column").limit(1)
        ).scalar_one()

    client.post("/login", data={"email": "admin@example.local", "password": "admin"})
    response = client.post(
        "/boards/product-development/cards/1/move",
        content=json.dumps({"column_id": private_column_id, "position": 0}),
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 404
    assert response.json()["ok"] is False
    assert "error" in response.json()


def test_comment_delete_requires_author_or_admin(app_state) -> None:
    engine, client = app_state
    _login_manager(client)

    response = client.post(
        "/boards/product-development/comments/1/delete",
        follow_redirects=False,
    )

    assert response.status_code == 303
    with transaction(engine) as conn:
        comments = engine._openboard_metadata.tables["comments"]
        row = conn.execute(select(comments.c.id).where(comments.c.id == 1)).first()
        assert row is not None
