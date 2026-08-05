from __future__ import annotations

import json

from fastapi.testclient import TestClient
from sqlalchemy import select

from openboard.db import transaction


def test_calendar_due_rejects_invalid_date(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    with transaction(engine) as conn:
        cards = engine._openboard_metadata.tables["cards"]
        original_due_date = conn.execute(
            select(cards.c.due_date).where(cards.c.id == 1)
        ).scalar_one()

    response = auth_client.post(
        "/boards/product-development/cards/1/calendar-due",
        content=json.dumps({"due_date": "not-a-date"}),
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 400
    with transaction(engine) as conn:
        due_date = conn.execute(
            select(cards.c.due_date).where(cards.c.id == 1)
        ).scalar_one()
    assert due_date == original_due_date


def test_card_due_form_rejects_invalid_date(
    auth_client: TestClient,
    app_state,
) -> None:
    engine, _ = app_state
    with transaction(engine) as conn:
        cards = engine._openboard_metadata.tables["cards"]
        original_due_date = conn.execute(
            select(cards.c.due_date).where(cards.c.id == 1)
        ).scalar_one()

    response = auth_client.post(
        "/boards/product-development/cards/1/due",
        data={"due_date": "not-a-date"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert "toast=Invalid%20due%20date" in response.headers["location"]
    with transaction(engine) as conn:
        due_date = conn.execute(
            select(cards.c.due_date).where(cards.c.id == 1)
        ).scalar_one()
    assert due_date == original_due_date


def test_column_reorder_rejects_malformed_order(auth_client: TestClient) -> None:
    response = auth_client.post(
        "/boards/product-development/columns/reorder",
        content=json.dumps({"order": "1,2"}),
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 400
    assert response.json()["error"] == "order must be a list"


def test_card_assignment_rejects_non_member(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    with transaction(engine) as conn:
        users = engine._openboard_metadata.tables["sys_users"]
        cards = engine._openboard_metadata.tables["cards"]
        outsider_id = conn.execute(
            users.insert().values(email="outsider@example.local", name="Outsider")
        ).inserted_primary_key[0]
        original_assignee = conn.execute(
            select(cards.c.assigned_to).where(cards.c.id == 1)
        ).scalar_one()

    response = auth_client.post(
        "/boards/product-development/cards/1/assign",
        data={"assigned_to": str(outsider_id)},
        follow_redirects=False,
    )

    assert response.status_code == 303
    with transaction(engine) as conn:
        assignee = conn.execute(
            select(cards.c.assigned_to).where(cards.c.id == 1)
        ).scalar_one()
    assert assignee == original_assignee


def test_card_priority_rejects_out_of_range_value(
    auth_client: TestClient,
    app_state,
) -> None:
    engine, _ = app_state
    with transaction(engine) as conn:
        cards = engine._openboard_metadata.tables["cards"]
        original_priority = conn.execute(
            select(cards.c.priority).where(cards.c.id == 1)
        ).scalar_one()

    response = auth_client.post(
        "/boards/product-development/cards/1/priority",
        data={"priority": "99"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    with transaction(engine) as conn:
        priority = conn.execute(
            select(cards.c.priority).where(cards.c.id == 1)
        ).scalar_one()
    assert priority == original_priority


def test_locale_switch_does_not_redirect_to_external_referer(
    auth_client: TestClient,
) -> None:
    response = auth_client.get(
        "/set-locale/ru",
        headers={"Referer": "https://attacker.example/phishing"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_dashboard_uses_detailed_activity_text(auth_client: TestClient) -> None:
    response = auth_client.post(
        "/boards/product-development/cards/1/move",
        content=json.dumps({"column_id": 2, "position": 0}),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 200

    dashboard = auth_client.get("/")

    assert dashboard.status_code == 200
    assert "→" in dashboard.text
