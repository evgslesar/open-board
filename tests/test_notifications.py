from __future__ import annotations

import json

from fastapi.testclient import TestClient


def test_mention_creates_notification(app_state) -> None:
    _, client = app_state
    client.post("/login", data={"email": "admin@example.local", "password": "admin"})

    client.post(
        "/boards/product-development/cards/1/comments",
        data={"body": "Hey @Manager, please review this"},
    )

    client.post("/logout")
    client.post("/login", data={"email": "manager@example.local", "password": "manager"})

    response = client.get("/api/notifications/unread")
    assert response.status_code == 200
    data = response.json()
    assert data["count"] >= 1
    assert any("mentioned" in n["text"].lower() for n in data["notifications"])


def test_assignment_notification(app_state) -> None:
    _, client = app_state
    client.post("/login", data={"email": "admin@example.local", "password": "admin"})

    client.post(
        "/boards/product-development/cards/2/assign",
        data={"assigned_to": "2"},
    )

    client.post("/logout")
    client.post("/login", data={"email": "manager@example.local", "password": "manager"})

    response = client.get("/api/notifications/unread")
    data = response.json()
    assert data["count"] >= 1
    assert any("assigned" in n["text"].lower() for n in data["notifications"])


def test_watch_and_unwatch_card(auth_client: TestClient) -> None:
    response = auth_client.post(
        "/boards/product-development/cards/1/watch",
        follow_redirects=False,
    )
    assert response.status_code == 303

    page = auth_client.get("/boards/product-development/cards/1")
    assert "Watching" in page.text

    response = auth_client.post(
        "/boards/product-development/cards/1/unwatch",
        follow_redirects=False,
    )
    assert response.status_code == 303


def test_notifications_page(auth_client: TestClient) -> None:
    response = auth_client.get("/notifications")
    assert response.status_code == 200
    assert "Notifications" in response.text


def test_mark_all_read(app_state) -> None:
    _, client = app_state
    client.post("/login", data={"email": "admin@example.local", "password": "admin"})
    client.post(
        "/boards/product-development/cards/1/comments",
        data={"body": "@Manager please check"},
    )
    client.post("/logout")
    client.post("/login", data={"email": "manager@example.local", "password": "manager"})

    assert client.get("/api/notifications/unread").json()["count"] >= 1
    response = client.post("/notifications/read-all", follow_redirects=False)
    assert response.status_code == 303
    assert client.get("/api/notifications/unread").json()["count"] == 0


def test_card_move_notifies_watcher(app_state) -> None:
    _, client = app_state
    client.post("/login", data={"email": "manager@example.local", "password": "manager"})
    client.post("/boards/product-development/cards/1/watch")
    client.post("/logout")

    client.post("/login", data={"email": "admin@example.local", "password": "admin"})
    client.post(
        "/boards/product-development/cards/1/move",
        content=json.dumps({"column_id": 2, "position": 0}),
        headers={"Content-Type": "application/json"},
    )
    client.post("/logout")

    client.post("/login", data={"email": "manager@example.local", "password": "manager"})
    data = client.get("/api/notifications/unread").json()
    assert any("moved" in n["text"].lower() for n in data["notifications"])
