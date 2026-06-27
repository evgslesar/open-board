from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openboard.bootstrap import init_engine
from openboard.cli import _seed_boards, _seed_users
from openboard.db import transaction


@pytest.fixture()
def app_state(tmp_path: Path) -> Iterator[tuple[object, TestClient]]:
    db_path = tmp_path / "test.db"
    os.environ["OPENBOARD_DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"
    os.environ["OPENBOARD_SECRET_KEY"] = "test-secret-key"
    os.environ["OPENBOARD_UPLOAD_DIR"] = str(tmp_path / "uploads")

    engine, _ = init_engine()
    with transaction(engine) as conn:
        _seed_users(conn)
        _seed_boards(conn)

    from openboard.web.app import create_app

    client = TestClient(create_app())
    yield engine, client


@pytest.fixture()
def auth_client(app_state: tuple[object, TestClient]) -> TestClient:
    _, client = app_state
    response = client.post(
        "/login",
        data={"email": "admin@example.local", "password": "admin"},
    )
    assert response.status_code == 200
    return client
