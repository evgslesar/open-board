from __future__ import annotations

import json

from fastapi.testclient import TestClient


def test_login_and_dashboard(auth_client: TestClient) -> None:
    response = auth_client.get("/")
    assert response.status_code == 200
    assert "Dashboard" in response.text


def test_board_and_card_pages(auth_client: TestClient) -> None:
    board = auth_client.get("/boards/product-development")
    assert board.status_code == 200

    card = auth_client.get("/boards/product-development/cards/1")
    assert card.status_code == 200
    assert "РІ" not in card.text
    assert "СЂ" not in card.text
    assert "Vote" in card.text


def test_card_complete_missing_redirects(auth_client: TestClient) -> None:
    response = auth_client.post(
        "/boards/product-development/cards/99999/complete",
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/boards/product-development"


def test_attachment_download_missing_file(auth_client: TestClient, app_state) -> None:
    engine, client = app_state
    from sqlalchemy import select

    from openboard.db import transaction

    with transaction(engine) as conn:
        att = engine._openboard_metadata.tables["attachments"]
        cards = engine._openboard_metadata.tables["cards"]
        card = conn.execute(select(cards.c.id).limit(1)).first()
        assert card is not None
        conn.execute(
            att.insert().values(
                card_id=card._mapping["id"],
                filename="missing.txt",
                stored_filename="missing_file_xyz.txt",
                file_size=1,
                mime_type="text/plain",
                is_image=False,
                uploaded_by=1,
            )
        )
        att_id = conn.execute(select(att.c.id).order_by(att.c.id.desc()).limit(1)).scalar()

    response = client.get(
        f"/boards/product-development/attachments/{att_id}",
        follow_redirects=False,
    )
    assert response.status_code == 303


def test_card_move_api(auth_client: TestClient) -> None:
    response = auth_client.post(
        "/boards/product-development/cards/1/move",
        content=json.dumps({"column_id": 1, "position": 0}),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 200
    assert response.json() == {"ok": True}


def test_card_move_rejects_invalid_json(auth_client: TestClient) -> None:
    response = auth_client.post(
        "/boards/product-development/cards/1/move",
        content="not-json",
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 400
    assert response.json()["error"] == "Invalid JSON"


def test_column_reorder_rejects_invalid_json(auth_client: TestClient) -> None:
    response = auth_client.post(
        "/boards/product-development/columns/reorder",
        content="not-json",
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 400


def test_calendar_due_rejects_invalid_json(auth_client: TestClient) -> None:
    response = auth_client.post(
        "/boards/product-development/cards/1/calendar-due",
        content="not-json",
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 400
