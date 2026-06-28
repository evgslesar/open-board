from __future__ import annotations

import json

from fastapi.testclient import TestClient
from sqlalchemy import select

from openboard.core.board_io import export_board_json
from openboard.core.board_templates import list_templates
from openboard.db import transaction


def test_export_json_download(auth_client: TestClient) -> None:
    response = auth_client.get("/boards/product-development/export?format=json")

    assert response.status_code == 200
    data = response.json()
    assert data["version"] == 1
    assert data["board"]["name"] == "Product Development"
    assert len(data["columns"]) >= 4
    assert len(data["cards"]) >= 10


def test_export_csv_download(auth_client: TestClient) -> None:
    response = auth_client.get("/boards/product-development/export?format=csv")

    assert response.status_code == 200
    assert "text/csv" in response.headers["content-type"]
    lines = response.text.strip().splitlines()
    assert lines[0].startswith("title,column")
    assert len(lines) > 1


def test_roundtrip_import(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    export_resp = auth_client.get("/boards/product-development/export?format=json")
    payload = export_resp.json()
    payload["board"]["name"] = "Imported Copy"

    response = auth_client.post(
        "/boards/import",
        files={"file": ("board.json", json.dumps(payload).encode(), "application/json")},
        follow_redirects=False,
    )

    assert response.status_code == 303
    with transaction(engine) as conn:
        boards = engine._openboard_metadata.tables["sys_boards"]
        row = conn.execute(
            select(boards).where(boards.c.name == "Imported Copy")
        ).first()
        assert row is not None


def test_templates_page_lists_builtins(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    with transaction(engine) as conn:
        tpls = list_templates(conn)
    assert len(tpls) >= 4

    response = auth_client.get("/templates")

    assert response.status_code == 200
    assert "Kanban Basic" in response.text
    assert "Bug Tracker" in response.text


def test_create_board_from_template(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    with transaction(engine) as conn:
        tpls = list_templates(conn)
    bug_tpl = next(t for t in tpls if t["name"] == "Bug Tracker")

    response = auth_client.post(
        f"/boards/from-template/{bug_tpl['id']}",
        data={"name": "My Bug Board"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    with transaction(engine) as conn:
        boards = engine._openboard_metadata.tables["sys_boards"]
        row = conn.execute(select(boards).where(boards.c.name == "My Bug Board")).first()
        assert row is not None
        columns = engine._openboard_metadata.tables["columns"]
        col_count = conn.execute(
            select(columns).where(columns.c.board_id == row._mapping["id"])
        ).all()
        assert len(col_count) == 5


def test_save_board_as_template(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    with transaction(engine) as conn:
        before_count = len(list_templates(conn))

    response = auth_client.post(
        "/boards/product-development/save-template",
        data={"name": "Product Dev Template", "description": "Saved from demo"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    with transaction(engine) as conn:
        tpls = list_templates(conn)
        assert len(tpls) == before_count + 1
        saved = next(t for t in tpls if t["name"] == "Product Dev Template")
        assert saved["is_builtin"] is False
        data = json.loads(saved["data_json"])
        assert data["board"]["name"] == "Product Development"


def test_export_includes_checklists(auth_client: TestClient, app_state) -> None:
    engine, _ = app_state
    with transaction(engine) as conn:
        data = export_board_json(conn, 1)
    for card in data["cards"]:
        assert "checklists" in card
