from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select

from openboard.db import transaction


def test_profile_page_renders_without_stub(auth_client: TestClient) -> None:
    response = auth_client.get("/profile")

    assert response.status_code == 200
    assert "Profile" in response.text
    assert "Change password" in response.text
    # The old Phase-9 stub text must be gone.
    assert "coming in Phase 9" not in response.text


def test_update_profile_details(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    response = auth_client.post("/profile", data={
        "name": "Admin Updated",
        "email": "admin@example.local",
        "avatar_color": "#EF4444",
        "bio": "I am the admin.",
    }, follow_redirects=False)

    assert response.status_code == 303
    with transaction(engine) as conn:
        users = engine._openboard_metadata.tables["sys_users"]
        row = conn.execute(select(users).where(users.c.id == 1)).first()
        assert row._mapping["name"] == "Admin Updated"
        assert row._mapping["avatar_color"] == "#EF4444"
        assert row._mapping["bio"] == "I am the admin."


def test_update_profile_rejects_duplicate_email(auth_client: TestClient) -> None:
    response = auth_client.post("/profile", data={
        "name": "Admin",
        "email": "manager@example.local",  # belongs to manager
        "avatar_color": "#F59E0B",
    }, follow_redirects=False)

    assert response.status_code == 400
    assert "already taken" in response.text


def test_update_profile_requires_name_and_email(auth_client: TestClient) -> None:
    response = auth_client.post("/profile", data={
        "name": "", "email": "admin@example.local",
    }, follow_redirects=False)

    assert response.status_code == 400
    assert "required" in response.text.lower()


def test_change_password_with_correct_current(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    response = auth_client.post("/profile/password", data={
        "current_password": "admin",
        "new_password": "newadminpass",
    })

    assert response.status_code == 200
    assert "Password updated" in response.text
    from openboard.core.security import authenticate
    with transaction(engine) as conn:
        user = authenticate(conn, "admin@example.local", "newadminpass")
        assert user["id"] == 1


def test_change_password_rejects_wrong_current(auth_client: TestClient) -> None:
    response = auth_client.post("/profile/password", data={
        "current_password": "wrongpassword",
        "new_password": "whatever",
    })

    assert response.status_code == 400
    assert "incorrect" in response.text.lower()


def test_change_password_rejects_empty_new(auth_client: TestClient) -> None:
    response = auth_client.post("/profile/password", data={
        "current_password": "admin",
        "new_password": "",
    })

    assert response.status_code == 400


def test_update_preferences_email_notifications(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    response = auth_client.post("/profile/preferences", data={
        "email_notifications": "1",
    }, follow_redirects=False)

    assert response.status_code == 303
    with transaction(engine) as conn:
        users = engine._openboard_metadata.tables["sys_users"]
        row = conn.execute(select(users).where(users.c.id == 1)).first()
        assert row._mapping["email_notifications"] is True


def test_preferences_uncheck_disables_notifications(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    # No checkbox in the form → email_notifications turns off.
    response = auth_client.post("/profile/preferences", data={}, follow_redirects=False)

    assert response.status_code == 303
    with transaction(engine) as conn:
        users = engine._openboard_metadata.tables["sys_users"]
        row = conn.execute(select(users).where(users.c.id == 1)).first()
        assert row._mapping["email_notifications"] is False
