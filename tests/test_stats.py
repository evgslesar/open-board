from __future__ import annotations

from fastapi.testclient import TestClient

from openboard.core.audit import log_audit
from openboard.core.context import RequestContext
from openboard.db import transaction


def _login_admin(client: TestClient) -> None:
    client.post("/logout")
    response = client.post(
        "/login",
        data={"email": "admin@example.local", "password": "admin"},
    )
    assert response.status_code == 200


def test_stats_page_renders_charts(app_state) -> None:
    _, client = app_state
    _login_admin(client)

    response = client.get("/stats")

    assert response.status_code == 200
    assert "Statistics" in response.text
    assert "chart-daily" in response.text
    assert "Chart" in response.text


def test_stats_board_page(app_state) -> None:
    _, client = app_state
    _login_admin(client)

    response = client.get("/stats/boards/product-development")

    assert response.status_code == 200
    assert "Statistics: Product Development" in response.text
    assert "chart-cfd" in response.text


def test_stats_user_page_self(app_state) -> None:
    _, client = app_state
    _login_admin(client)

    response = client.get("/stats/users/1")

    assert response.status_code == 200
    assert "Statistics:" in response.text


def test_api_stats_activity_data_global(app_state) -> None:
    _, client = app_state
    _login_admin(client)

    response = client.get("/api/stats/activity-data?scope=global")

    assert response.status_code == 200
    data = response.json()
    assert "summary" in data
    assert "daily_activity" in data
    assert "throughput_weekly" in data


def test_api_stats_activity_data_board(app_state) -> None:
    _, client = app_state
    _login_admin(client)

    response = client.get("/api/stats/activity-data?scope=board&board_slug=product-development")

    assert response.status_code == 200
    data = response.json()
    assert "board_progress" in data
    assert "cfd" in data


def test_activity_logs_card_create(app_state) -> None:
    _, client = app_state
    _login_admin(client)

    client.post(
        "/boards/product-development/columns/1/cards",
        data={"title": "Audit Test Card"},
        follow_redirects=False,
    )

    response = client.get("/activity")
    assert response.status_code == 200
    assert "created card" in response.text
    assert "Audit Test Card" in response.text


def test_audit_log_written_on_card_move(app_state) -> None:
    engine, client = app_state
    _login_admin(client)

    with transaction(engine) as conn:
        context = RequestContext(
            user_id=1,
            is_admin=True,
            user_name="Admin",
            user_email="admin@example.local",
        )
        log_audit(
            conn,
            context,
            "card",
            "created card",
            board_id=1,
            object_id=999,
            after={"title": "X", "column_id": 1},
        )

    client.post(
        "/boards/product-development/cards/1/move",
        content='{"column_id": 2, "position": 0}',
        headers={"Content-Type": "application/json"},
    )

    with transaction(engine) as conn:
        audit = engine._openboard_metadata.tables["sys_audit_log"]
        from sqlalchemy import select

        rows = conn.execute(
            select(audit.c.operation).where(audit.c.operation == "moved card")
        ).all()
        assert len(rows) >= 1
