from __future__ import annotations

from datetime import datetime

from fastapi.testclient import TestClient
from sqlalchemy import select

from openboard.db import transaction


def _archive_card(engine, card_id: int) -> None:
    cards = engine._openboard_metadata.tables["cards"]
    with transaction(engine) as conn:
        conn.execute(
            cards.update().where(cards.c.id == card_id).values(
                archived=True, archived_at=datetime.now()
            )
        )


def _archive_column(engine, column_id: int) -> None:
    columns = engine._openboard_metadata.tables["columns"]
    with transaction(engine) as conn:
        conn.execute(
            columns.update().where(columns.c.id == column_id).values(
                archived=True, archived_at=datetime.now()
            )
        )


def _archive_board(engine, board_id: int) -> None:
    boards = engine._openboard_metadata.tables["sys_boards"]
    with transaction(engine) as conn:
        conn.execute(
            boards.update().where(boards.c.id == board_id).values(
                archived=True, archived_at=datetime.now()
            )
        )


def test_archive_page_shows_tabs(auth_client: TestClient) -> None:
    response = auth_client.get("/archive")

    assert response.status_code == 200
    assert "Boards" in response.text
    assert "Columns" in response.text
    assert "Cards" in response.text


def test_restore_card(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    _archive_card(engine, 1)

    response = auth_client.post("/archive/cards/1/restore", follow_redirects=False)

    assert response.status_code == 303
    with transaction(engine) as conn:
        cards = engine._openboard_metadata.tables["cards"]
        row = conn.execute(select(cards).where(cards.c.id == 1)).first()
        assert row._mapping["archived"] is False
        assert row._mapping["archived_at"] is None


def test_restore_column(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    _archive_column(engine, 1)

    response = auth_client.post("/archive/columns/1/restore", follow_redirects=False)

    assert response.status_code == 303
    with transaction(engine) as conn:
        columns = engine._openboard_metadata.tables["columns"]
        row = conn.execute(select(columns).where(columns.c.id == 1)).first()
        assert row._mapping["archived"] is False


def test_column_delete_soft_archives(auth_client: TestClient, app_state) -> None:
    """Deleting a column must soft-archive it (not hard-delete) so restore works."""
    engine, _ = app_state
    response = auth_client.post(
        "/boards/product-development/columns/1/delete",
        follow_redirects=False,
    )
    assert response.status_code == 303
    with transaction(engine) as conn:
        columns = engine._openboard_metadata.tables["columns"]
        cards = engine._openboard_metadata.tables["cards"]
        row = conn.execute(select(columns).where(columns.c.id == 1)).first()
        assert row is not None, "column was hard-deleted"
        assert row._mapping["archived"] is True
        assert row._mapping["archived_at"] is not None
        column_cards = conn.execute(
            select(cards).where(cards.c.column_id == 1)
        ).all()
        assert column_cards
        assert all(card._mapping["archived"] is True for card in column_cards)

    restore = auth_client.post(
        "/archive/columns/1/restore",
        follow_redirects=False,
    )
    assert restore.status_code == 303
    with transaction(engine) as conn:
        restored_cards = conn.execute(
            select(cards).where(cards.c.column_id == 1)
        ).all()
        assert all(card._mapping["archived"] is False for card in restored_cards)


def test_restore_board(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    _archive_board(engine, 1)

    response = auth_client.post("/archive/boards/1/restore", follow_redirects=False)

    assert response.status_code == 303
    with transaction(engine) as conn:
        boards = engine._openboard_metadata.tables["sys_boards"]
        row = conn.execute(select(boards).where(boards.c.id == 1)).first()
        assert row._mapping["archived"] is False


def test_restore_nonexistent_card_returns_404(auth_client: TestClient) -> None:
    response = auth_client.post("/archive/cards/99999/restore", follow_redirects=False)

    assert response.status_code == 404


def test_restore_rejects_non_owner(app_state) -> None:
    """Manager is an editor, not an owner — restore should be denied."""
    engine, client = app_state
    _archive_card(engine, 1)
    client.post("/logout")
    client.post("/login", data={
        "email": "manager@example.local", "password": "manager"
    })

    response = client.post("/archive/cards/1/restore", follow_redirects=False)

    # Manager is an editor → lacks owner rights → PermissionDenied → 500 by
    # default handler, but the card stays archived (no mutation).
    assert response.status_code == 404
    with transaction(engine) as conn:
        cards = engine._openboard_metadata.tables["cards"]
        row = conn.execute(select(cards).where(cards.c.id == 1)).first()
        assert row._mapping["archived"] is True


def test_archive_page_lists_archived_items_with_restore_button(
    auth_client: TestClient, app_state
) -> None:
    engine, _ = app_state
    _archive_card(engine, 2)
    _archive_column(engine, 2)

    response = auth_client.get("/archive")

    assert response.status_code == 200
    # Card 2's title appears and there is a restore button for it.
    assert "Design: new landing page" in response.text
    assert '/archive/cards/2/restore' in response.text
    assert '/archive/columns/2/restore' in response.text
