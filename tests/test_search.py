from __future__ import annotations

from fastapi.testclient import TestClient


def test_search_page(auth_client: TestClient) -> None:
    response = auth_client.get("/search?q=bug")
    assert response.status_code == 200
    assert "Bug: login redirect" in response.text or "bug" in response.text.lower()


def test_search_page_empty_redirects(auth_client: TestClient) -> None:
    response = auth_client.get("/search", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_api_search(auth_client: TestClient) -> None:
    response = auth_client.get("/api/search?q=Research&limit=5")
    assert response.status_code == 200
    data = response.json()
    assert data["total"] >= 1
    assert any("Research" in r["title"] for r in data["results"])


def test_api_search_empty(auth_client: TestClient) -> None:
    response = auth_client.get("/api/search?q=")
    assert response.status_code == 200
    assert response.json()["total"] == 0


def test_board_calendar(auth_client: TestClient) -> None:
    response = auth_client.get("/boards/product-development/calendar")
    assert response.status_code == 200
    assert "Calendar" in response.text
    assert "No due date" in response.text


def test_calendar_due_update(auth_client: TestClient) -> None:
    import json
    from datetime import date, timedelta

    new_due = (date.today() + timedelta(days=10)).isoformat()
    response = auth_client.post(
        "/boards/product-development/cards/1/calendar-due",
        content=json.dumps({"due_date": new_due}),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 200
    assert response.json() == {"ok": True}


def test_board_view_has_filters(auth_client: TestClient) -> None:
    response = auth_client.get("/boards/product-development")
    assert response.status_code == 200
    assert "Filter cards" in response.text
    assert "Calendar" in response.text
    assert "All assignees" in response.text
