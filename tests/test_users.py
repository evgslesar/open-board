from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select

from openboard.db import transaction


def _login_manager(client: TestClient) -> None:
    client.post("/logout")
    response = client.post(
        "/login", data={"email": "manager@example.local", "password": "manager"}
    )
    assert response.status_code == 200


def test_admin_sees_users_page(auth_client: TestClient) -> None:
    response = auth_client.get("/users")
    assert response.status_code == 200
    assert "Add user" in response.text
    assert "Admin" in response.text
    assert "Manager" in response.text


def test_member_gets_403_on_users_page(app_state) -> None:
    _, client = app_state
    _login_manager(client)

    response = client.get("/users")

    assert response.status_code == 403


def test_admin_creates_user(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    response = auth_client.post("/users/new", data={
        "name": "New Person",
        "email": "new.person@example.local",
        "password": "secret123",
        "role": "member",
    }, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].startswith("/users")
    assert "toast=" in response.headers["location"]
    with transaction(engine) as conn:
        users = engine._openboard_metadata.tables["sys_users"]
        row = conn.execute(
            select(users).where(users.c.email == "new.person@example.local")
        ).first()
        assert row is not None
        assert row._mapping["name"] == "New Person"
        assert row._mapping["role"] == "member"
        assert row._mapping["is_active"] is True


def test_create_user_rejects_duplicate_email(auth_client: TestClient) -> None:
    response = auth_client.post("/users/new", data={
        "name": "Dup",
        "email": "admin@example.local",
        "password": "secret123",
        "role": "member",
    }, follow_redirects=False)

    assert response.status_code == 400
    assert "already taken" in response.text


def test_create_user_validates_required_fields(auth_client: TestClient) -> None:
    response = auth_client.post("/users/new", data={
        "name": "",
        "email": "x@example.local",
        "password": "secret123",
    }, follow_redirects=False)

    assert response.status_code == 400
    assert "required" in response.text.lower()


def test_admin_edits_user_role(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    response = auth_client.post("/users/2/edit", data={
        "name": "Manager Renamed",
        "email": "manager@example.local",
        "role": "admin",
        "is_active": "1",
    }, follow_redirects=False)

    assert response.status_code == 303
    with transaction(engine) as conn:
        users = engine._openboard_metadata.tables["sys_users"]
        row = conn.execute(select(users).where(users.c.id == 2)).first()
        assert row._mapping["name"] == "Manager Renamed"
        assert row._mapping["role"] == "admin"


def test_edit_user_rejects_duplicate_email(auth_client: TestClient) -> None:
    response = auth_client.post("/users/2/edit", data={
        "name": "Manager",
        "email": "admin@example.local",  # already taken by admin
        "role": "member",
        "is_active": "1",
    }, follow_redirects=False)

    assert response.status_code == 400
    assert "already taken" in response.text


def test_admin_resets_password(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    response = auth_client.post("/users/2/reset-password", data={
        "password": "brandnewpass",
    }, follow_redirects=False)

    assert response.status_code == 303
    # Manager can now log in with the new password.
    from openboard.core.security import authenticate
    with transaction(engine) as conn:
        user = authenticate(conn, "manager@example.local", "brandnewpass")
        assert user["id"] == 2


def test_cannot_deactivate_last_admin(auth_client: TestClient, app_state) -> None:
    """The single active admin (id=1) cannot be deactivated."""
    engine, _ = app_state
    response = auth_client.post("/users/1/deactivate", follow_redirects=False)

    assert response.status_code == 303
    with transaction(engine) as conn:
        users = engine._openboard_metadata.tables["sys_users"]
        row = conn.execute(select(users).where(users.c.id == 1)).first()
        assert row._mapping["is_active"] is True  # unchanged


def test_cannot_demote_last_admin_via_edit(auth_client: TestClient) -> None:
    response = auth_client.post("/users/1/edit", data={
        "name": "Admin",
        "email": "admin@example.local",
        "role": "member",  # demote the only admin
        "is_active": "1",
    }, follow_redirects=False)

    assert response.status_code == 400
    assert "last active admin" in response.text


def test_can_deactivate_admin_when_another_exists(auth_client: TestClient, app_state) -> None:
    """Once a second admin exists, the first can be deactivated."""
    engine, _ = app_state
    # Promote manager to admin first.
    auth_client.post("/users/2/edit", data={
        "name": "Manager", "email": "manager@example.local",
        "role": "admin", "is_active": "1",
    }, follow_redirects=False)
    # Now deactivate the original admin.
    response = auth_client.post("/users/1/deactivate", follow_redirects=False)

    assert response.status_code == 303
    with transaction(engine) as conn:
        users = engine._openboard_metadata.tables["sys_users"]
        row = conn.execute(select(users).where(users.c.id == 1)).first()
        assert row._mapping["is_active"] is False


def test_activate_deactivated_user(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    response = auth_client.post("/users/2/activate", follow_redirects=False)

    assert response.status_code == 303
    with transaction(engine) as conn:
        users = engine._openboard_metadata.tables["sys_users"]
        row = conn.execute(select(users).where(users.c.id == 2)).first()
        assert row._mapping["is_active"] is True


def test_member_cannot_create_user(app_state) -> None:
    _, client = app_state
    _login_manager(client)

    response = client.post("/users/new", data={
        "name": "Sneaky", "email": "sneak@example.local",
        "password": "pw", "role": "admin",
    }, follow_redirects=False)

    assert response.status_code == 403
