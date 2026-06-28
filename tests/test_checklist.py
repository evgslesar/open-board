"""Checklist actions must keep the card open.

Card-level operations performed while viewing a card should redirect back to
the card detail page, not the board. Checklists are edited item-by-item (and a
checklist almost always has more than one item), so bouncing back to the board
after every action is a regression. These tests pin the redirect targets.
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from openboard.db import transaction

BOARD_SLUG = "product-development"
CARD_ID = 1
CARD_URL = f"/boards/{BOARD_SLUG}/cards/{CARD_ID}"


def _create_checklist(auth_client: TestClient, title: str = "Steps") -> int:
    """Create a checklist via the UI and return its id."""
    auth_client.post(
        f"/boards/{BOARD_SLUG}/cards/{CARD_ID}/checklists", data={"title": title}
    )

    # Read the id back from the card page HTML.
    html = auth_client.get(CARD_URL).text
    marker = 'action="/boards/product-development/checklists/'
    start = html.find(marker)
    assert start != -1, "checklist not rendered on card page"
    tail = html[start + len(marker):]
    digits = ""
    for ch in tail:
        if ch.isdigit():
            digits += ch
        elif digits:
            break
    assert digits, "could not parse checklist id"
    return int(digits)


def test_create_checklist_keeps_card_open(auth_client: TestClient) -> None:
    response = auth_client.post(
        f"/boards/{BOARD_SLUG}/cards/{CARD_ID}/checklists",
        data={"title": "Steps"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].endswith(CARD_URL)


def test_add_checklist_item_keeps_card_open(auth_client: TestClient) -> None:
    """The reported bug: adding a checklist item closed the card."""
    cl_id = _create_checklist(auth_client)

    response = auth_client.post(
        f"/boards/{BOARD_SLUG}/checklists/{cl_id}/items",
        data={"text": "First step"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].endswith(CARD_URL)


def test_add_empty_checklist_item_keeps_card_open(auth_client: TestClient) -> None:
    """An empty item is a no-op but must still return to the open card."""
    cl_id = _create_checklist(auth_client)

    response = auth_client.post(
        f"/boards/{BOARD_SLUG}/checklists/{cl_id}/items",
        data={"text": ""},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].endswith(CARD_URL)


def test_toggle_and_delete_checklist_item_keep_card_open(
    auth_client: TestClient, app_state
) -> None:
    engine, _ = app_state
    cl_id = _create_checklist(auth_client)

    # Add an item to operate on.
    auth_client.post(
        f"/boards/{BOARD_SLUG}/checklists/{cl_id}/items", data={"text": "Toggle me"}
    )
    items_t = engine._openboard_metadata.tables["checklist_items"]
    with transaction(engine) as conn:
        row = conn.execute(
            items_t.select().where(items_t.c.checklist_id == cl_id)
        ).first()
        assert row is not None
        item_id = row._mapping["id"]

    # Toggling an item must keep the card open.
    toggle = auth_client.post(
        f"/boards/{BOARD_SLUG}/checklists/items/{item_id}/toggle",
        follow_redirects=False,
    )
    assert toggle.status_code == 303
    assert toggle.headers["location"].endswith(CARD_URL)

    # Deleting an item must keep the card open.
    delete = auth_client.post(
        f"/boards/{BOARD_SLUG}/checklists/items/{item_id}/delete",
        follow_redirects=False,
    )
    assert delete.status_code == 303
    assert delete.headers["location"].endswith(CARD_URL)


def test_delete_checklist_keeps_card_open(auth_client: TestClient) -> None:
    cl_id = _create_checklist(auth_client)

    response = auth_client.post(
        f"/boards/{BOARD_SLUG}/checklists/{cl_id}/delete", follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"].endswith(CARD_URL)
