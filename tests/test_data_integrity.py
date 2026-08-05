from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import and_, select

from openboard.db import transaction


def test_board_delete_removes_dependent_data(
    auth_client: TestClient,
    app_state,
) -> None:
    engine, _ = app_state

    response = auth_client.post(
        "/boards/product-development/delete",
        follow_redirects=False,
    )

    assert response.status_code == 303
    with transaction(engine) as conn:
        boards = engine._openboard_metadata.tables["sys_boards"]
        board = conn.execute(
            select(boards.c.id).where(boards.c.slug == "product-development")
        ).first()
    assert board is None


def test_card_move_rejects_archived_column(
    auth_client: TestClient,
    app_state,
) -> None:
    engine, _ = app_state
    with transaction(engine) as conn:
        columns = engine._openboard_metadata.tables["columns"]
        cards = engine._openboard_metadata.tables["cards"]
        target_column = conn.execute(
            select(columns.c.id).where(
                and_(
                    columns.c.board_id == 1,
                    columns.c.archived == False,  # noqa: E712
                )
            ).limit(1)
        ).scalar_one()
        source_card = conn.execute(
            select(cards.c.id).where(
                and_(
                    cards.c.board_id == 1,
                    cards.c.column_id != target_column,
                    cards.c.archived == False,  # noqa: E712
                )
            ).limit(1)
        ).scalar_one()
        conn.execute(
            columns.update()
            .where(columns.c.id == target_column)
            .values(archived=True)
        )

    response = auth_client.post(
        f"/boards/product-development/cards/{source_card}/move",
        content=json.dumps({"column_id": target_column, "position": 0}),
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 404


def test_attachment_upload_sanitizes_filename(
    auth_client: TestClient,
    app_state,
) -> None:
    engine, _ = app_state

    response = auth_client.post(
        "/boards/product-development/cards/1/attachments",
        files={"file": ("../../../escape.txt", b"payload", "text/plain")},
        follow_redirects=False,
    )

    assert response.status_code == 303
    with transaction(engine) as conn:
        attachments = engine._openboard_metadata.tables["attachments"]
        attachment = conn.execute(
            select(attachments).order_by(attachments.c.id.desc()).limit(1)
        ).first()
    assert attachment is not None
    assert attachment._mapping["filename"] == "escape.txt"
    stored_path = Path(attachment._mapping["stored_filename"]).resolve()
    expected_parent = (
        Path(engine.url.database).parent / "uploads" / "product-development" / "1"
    ).resolve()
    assert stored_path.parent == expected_parent


def test_attachment_delete_clears_card_cover(
    auth_client: TestClient,
    app_state,
    tmp_path: Path,
) -> None:
    engine, _ = app_state
    stored_path = tmp_path / "cover.png"
    stored_path.write_bytes(b"image")
    with transaction(engine) as conn:
        attachments = engine._openboard_metadata.tables["attachments"]
        cards = engine._openboard_metadata.tables["cards"]
        attachment_id = conn.execute(
            attachments.insert().values(
                card_id=1,
                filename="cover.png",
                stored_filename=str(stored_path),
                file_size=5,
                mime_type="image/png",
                is_image=True,
                uploaded_by=1,
            )
        ).inserted_primary_key[0]
        conn.execute(
            cards.update()
            .where(cards.c.id == 1)
            .values(cover_attachment_id=attachment_id)
        )

    response = auth_client.post(
        f"/boards/product-development/attachments/{attachment_id}/delete",
        follow_redirects=False,
    )

    assert response.status_code == 303
    with transaction(engine) as conn:
        cover_id = conn.execute(
            select(cards.c.cover_attachment_id).where(cards.c.id == 1)
        ).scalar_one()
        attachment = conn.execute(
            select(attachments.c.id).where(attachments.c.id == attachment_id)
        ).first()
    assert cover_id is None
    assert attachment is None
    assert not stored_path.exists()
