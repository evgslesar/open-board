"""Regression tests for bug fixes and the board members management feature."""
from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from openboard.core.stats import board_cfd_data
from openboard.db import transaction

ADMIN = {"email": "admin@example.local", "password": "admin"}
MANAGER = {"email": "manager@example.local", "password": "manager"}


def _login(client: TestClient, creds: dict) -> None:
    client.post("/logout")
    response = client.post("/login", data=creds)
    assert response.status_code == 200


def _members(engine):
    return engine._openboard_metadata.tables["sys_board_members"]


def _member_role(engine, board_id: int, user_id: int) -> str | None:
    with transaction(engine) as conn:
        members = _members(engine)
        row = conn.execute(
            select(members.c.role).where(
                members.c.board_id == board_id, members.c.user_id == user_id
            )
        ).first()
        return row._mapping["role"] if row else None


# --- Bug: calendar crashed with 500 on out-of-range months ---

def test_calendar_invalid_month_does_not_500(auth_client: TestClient) -> None:
    for bad in ("2024-13", "2024-00", "2024-99", "garbage", "1-2-3"):
        response = auth_client.get(f"/boards/product-development/calendar?month={bad}")
        assert response.status_code == 200, f"month={bad} should fall back to current month"


def test_calendar_valid_month_still_works(auth_client: TestClient) -> None:
    response = auth_client.get("/boards/product-development/calendar?month=2026-06")
    assert response.status_code == 200
    assert "June 2026" in response.text


# --- Bug: login was case-sensitive while emails are stored lowercased ---

def test_login_email_is_case_insensitive(app_state) -> None:
    _, client = app_state
    response = client.post(
        "/login",
        data={"email": "  Admin@Example.LOCAL  ", "password": "admin"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert client.get("/").status_code == 200


# --- Bug: voting endpoint ignored the board's voting_enabled flag ---

def test_vote_rejected_when_voting_disabled(app_state, auth_client: TestClient) -> None:
    engine, _ = app_state
    votes = engine._openboard_metadata.tables["card_votes"]
    boards = engine._openboard_metadata.tables["sys_boards"]

    with transaction(engine) as conn:
        conn.execute(boards.update().where(boards.c.id == 1).values(voting_enabled=False))

    response = auth_client.post(
        "/boards/product-development/cards/1/vote", follow_redirects=False
    )
    assert response.status_code == 303
    with transaction(engine) as conn:
        count = conn.execute(
            select(func.count()).select_from(votes).where(votes.c.card_id == 1)
        ).scalar()
    assert count == 0


def test_vote_works_when_voting_enabled(app_state, auth_client: TestClient) -> None:
    engine, _ = app_state
    votes = engine._openboard_metadata.tables["card_votes"]

    response = auth_client.post(
        "/boards/product-development/cards/1/vote", follow_redirects=False
    )
    assert response.status_code == 303
    with transaction(engine) as conn:
        count = conn.execute(
            select(func.count()).select_from(votes).where(votes.c.card_id == 1)
        ).scalar()
    assert count == 1


# --- Bug: board update accepted an empty name ---

def test_board_update_rejects_empty_name(auth_client: TestClient) -> None:
    response = auth_client.post(
        "/boards/product-development/edit",
        data={"name": "   ", "description": "x"},
        follow_redirects=False,
    )
    assert response.status_code == 400


# --- Bug: CFD chart projected current state into the past ---

def test_cfd_does_not_count_cards_before_creation(app_state, auth_client: TestClient) -> None:
    engine, _ = app_state
    response = auth_client.post(
        "/boards/product-development/columns/1/cards",
        data={"title": "CFD regression card"},
        follow_redirects=False,
    )
    assert response.status_code == 303

    with transaction(engine) as conn:
        cfd = board_cfd_data(conn, 1, days=14)

    backlog = next(d for d in cfd["datasets"] if d["label"] == "Backlog")
    # 4 seed cards live in Backlog; the new card was created today, so earlier
    # days must show only the seed cards, and today must include the new one.
    assert backlog["data"][0] == 4
    assert backlog["data"][-1] == 5


# --- Improvement: streamed attachment upload still works end to end ---

def test_attachment_upload_and_download(app_state, auth_client: TestClient) -> None:
    engine, _ = app_state
    response = auth_client.post(
        "/boards/product-development/cards/1/attachments",
        files={"file": ("note.txt", b"hello board", "text/plain")},
        follow_redirects=False,
    )
    assert response.status_code == 303

    attachments = engine._openboard_metadata.tables["attachments"]
    with transaction(engine) as conn:
        row = conn.execute(
            select(attachments).where(attachments.c.card_id == 1).limit(1)
        ).first()
    assert row is not None
    assert row._mapping["filename"] == "note.txt"

    download = auth_client.get(f"/boards/product-development/attachments/{row._mapping['id']}")
    assert download.status_code == 200
    assert download.content == b"hello board"


# --- Feature: board members management ---

def _seed_private_board(engine) -> int:
    """Board owned by admin (id=1); manager (id=2) is NOT a member."""
    meta = engine._openboard_metadata
    with transaction(engine) as conn:
        result = conn.execute(
            meta.tables["sys_boards"].insert().values(
                name="Private Board", slug="private-board", position=99, created_by=1,
            )
        )
        board_id = result.inserted_primary_key[0]
        conn.execute(meta.tables["sys_board_members"].insert().values(
            board_id=board_id, user_id=1, role="owner",
        ))
    return board_id


def test_owner_can_add_member_by_email(app_state) -> None:
    engine, client = app_state
    board_id = _seed_private_board(engine)
    _login(client, ADMIN)

    response = client.post(
        "/boards/private-board/members/add",
        data={"email": "Manager@Example.Local ", "role": "viewer"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert _member_role(engine, board_id, 2) == "viewer"


def test_add_member_rejects_unknown_email(app_state) -> None:
    engine, client = app_state
    board_id = _seed_private_board(engine)
    _login(client, ADMIN)

    response = client.post(
        "/boards/private-board/members/add",
        data={"email": "ghost@example.local", "role": "viewer"},
    )
    assert response.status_code == 200  # redirect with toast
    assert _member_role(engine, board_id, 2) is None


def test_add_member_rejects_duplicates(app_state) -> None:
    engine, client = app_state
    _login(client, ADMIN)

    response = client.post(
        "/boards/product-development/members/add",
        data={"email": MANAGER["email"], "role": "viewer"},  # already an editor
        follow_redirects=False,
    )
    assert response.status_code == 303
    # Role must be unchanged — no duplicate insert, no overwrite.
    assert _member_role(engine, 1, 2) == "editor"


def test_owner_can_change_member_role(app_state) -> None:
    engine, client = app_state
    _login(client, ADMIN)

    response = client.post(
        "/boards/product-development/members/2/role",
        data={"role": "viewer"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert _member_role(engine, 1, 2) == "viewer"


def test_owner_can_remove_member(app_state) -> None:
    engine, client = app_state
    _login(client, ADMIN)

    response = client.post(
        "/boards/product-development/members/2/remove",
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert _member_role(engine, 1, 2) is None


def test_cannot_remove_last_owner(app_state) -> None:
    engine, client = app_state
    board_id = _seed_private_board(engine)
    _login(client, ADMIN)

    response = client.post(
        "/boards/private-board/members/1/remove",
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert _member_role(engine, board_id, 1) == "owner"


def test_cannot_demote_last_owner(app_state) -> None:
    engine, client = app_state
    board_id = _seed_private_board(engine)
    _login(client, ADMIN)

    response = client.post(
        "/boards/private-board/members/1/role",
        data={"role": "editor"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert _member_role(engine, board_id, 1) == "owner"


def test_editor_cannot_manage_members(app_state) -> None:
    engine, client = app_state
    _login(client, MANAGER)  # editor on product-development

    response = client.post(
        "/boards/product-development/members/add",
        data={"email": ADMIN["email"], "role": "viewer"},
    )
    assert response.status_code == 403

    response = client.post("/boards/product-development/members/1/remove")
    assert response.status_code == 403

    response = client.post(
        "/boards/product-development/members/1/role", data={"role": "viewer"}
    )
    assert response.status_code == 403
    # Nothing changed.
    assert _member_role(engine, 1, 1) == "owner"
    assert _member_role(engine, 1, 2) == "editor"


def test_members_section_rendered_on_edit_page(app_state, auth_client: TestClient) -> None:
    response = auth_client.get("/boards/product-development/edit")
    assert response.status_code == 200
    assert 'data-testid="member-add-form"' in response.text
    assert "manager@example.local" in response.text
