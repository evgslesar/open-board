"""Phase 10 — card aging, board settings toggles, toasts."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select

from openboard.db import transaction


def _enable_card_aging(engine, board_id: int = 1) -> None:
    boards = engine._openboard_metadata.tables["sys_boards"]
    with transaction(engine) as conn:
        conn.execute(
            boards.update().where(boards.c.id == board_id).values(card_aging_enabled=True)
        )


def _age_card(engine, card_id: int, days: int) -> None:
    """Set a card's updated_at far enough in the past to trigger aging."""
    cards = engine._openboard_metadata.tables["cards"]
    old = date.today() - timedelta(days=days)
    with transaction(engine) as conn:
        conn.execute(
            cards.update().where(cards.c.id == card_id).values(updated_at=old)
        )


def _card_class_for(response_text: str, card_id: int) -> str:
    """Return the class attribute of the card-item div with the given id.

    Each card is rendered as:
        <div class="card-item ..." id="card-N" ...>
    with attributes split across lines. We isolate the single card div by
    matching from its opening tag up to the next card's opening tag, then
    read the class attribute within that slice.
    """
    id_marker = f'id="card-{card_id}"'
    start = response_text.find(id_marker)
    assert start != -1, f"card-{card_id} not found"
    # Walk backwards to the opening <div ... class="card-item of THIS card.
    # The nearest preceding 'class="card-item' marks this card's opening tag.
    div_open = response_text.rfind('class="card-item', 0, start)
    assert div_open != -1, f"opening tag for card-{card_id} not found"
    cls_match = re.match(r'class="(card-item[^"]*)"', response_text[div_open:])
    assert cls_match is not None
    return cls_match.group(1)


def test_card_aging_marks_old_card(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    _enable_card_aging(engine)
    _age_card(engine, 1, days=20)  # older than 14 days → "old"

    response = auth_client.get("/boards/product-development")

    assert response.status_code == 200
    assert "card-aging-old" in _card_class_for(response.text, 1)
    assert "💤" in response.text


def test_card_aging_marks_stale_card(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    _enable_card_aging(engine)
    _age_card(engine, 2, days=10)  # between 7 and 14 → "stale"

    response = auth_client.get("/boards/product-development")

    assert response.status_code == 200
    assert "card-aging-stale" in _card_class_for(response.text, 2)


def test_card_aging_disabled_by_default(auth_client: TestClient, app_state) -> None:
    """Without card_aging_enabled, aging classes are not applied to cards."""
    engine, _ = app_state
    _age_card(engine, 1, days=30)

    response = auth_client.get("/boards/product-development")

    assert response.status_code == 200
    # No card element should carry an aging class.
    for card_id in range(1, 4):
        cls = _card_class_for(response.text, card_id)
        assert "card-aging-old" not in cls
        assert "card-aging-stale" not in cls


def test_board_settings_toggle_voting(auth_client: TestClient, app_state) -> None:
    """The board edit form can disable voting."""
    engine, _ = app_state
    response = auth_client.post("/boards/product-development/edit", data={
        "name": "Product Development",
        "description": "Demo board for Open Board",
        "background_color": "#1E3A8A",
        # voting_enabled intentionally omitted → False
        "card_aging_enabled": "1",
    }, follow_redirects=False)

    assert response.status_code == 303
    with transaction(engine) as conn:
        boards = engine._openboard_metadata.tables["sys_boards"]
        row = conn.execute(select(boards).where(boards.c.id == 1)).first()
        assert row._mapping["voting_enabled"] is False
        assert row._mapping["card_aging_enabled"] is True


def test_board_create_with_card_aging(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    response = auth_client.post("/boards/new", data={
        "name": "Aging Test Board",
        "description": "",
        "background_color": "#1E3A8A",
        "card_aging_enabled": "1",
    }, follow_redirects=False)

    assert response.status_code == 303
    with transaction(engine) as conn:
        boards = engine._openboard_metadata.tables["sys_boards"]
        row = conn.execute(
            select(boards).where(boards.c.name == "Aging Test Board")
        ).first()
        assert row is not None
        assert row._mapping["card_aging_enabled"] is True


def test_toast_query_param_does_not_break_page(auth_client: TestClient) -> None:
    """A toast query parameter must be accepted without error."""
    response = auth_client.get("/profile?toast=Welcome%20back")

    assert response.status_code == 200


def test_card_complete_shows_toast(auth_client: TestClient, app_state) -> None:
    response = auth_client.post(
        "/boards/product-development/cards/1/complete", follow_redirects=False
    )

    assert response.status_code == 303
    assert "toast=" in response.headers["location"]


def test_archive_restore_shows_toast(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    cards = engine._openboard_metadata.tables["cards"]
    with transaction(engine) as conn:
        conn.execute(
            cards.update().where(cards.c.id == 1).values(
                archived=True, archived_at=datetime.now()
            )
        )

    response = auth_client.post("/archive/cards/1/restore", follow_redirects=False)

    assert response.status_code == 303
    assert "toast=" in response.headers["location"]
