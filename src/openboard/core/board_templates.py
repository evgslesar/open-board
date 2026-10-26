from __future__ import annotations

import json

from sqlalchemy import func, select
from sqlalchemy.engine import Connection

from openboard.core.board_io import export_board_json, import_board_json

BUILTIN_TEMPLATES: list[dict] = [
    {
        "name": "Kanban Basic",
        "description": "Simple three-column workflow: Backlog → In Progress → Done",
        "data": {
            "version": 1,
            "board": {
                "name": "Kanban Basic",
                "description": "A minimal kanban board",
                "background_color": "#1E3A8A",
                "voting_enabled": False,
                "card_aging_enabled": False,
            },
            "columns": [
                {"name": "Backlog", "position": 0, "color": "#6B7280", "wip_limit": None},
                {"name": "In Progress", "position": 1, "color": "#3B82F6", "wip_limit": 5},
                {"name": "Done", "position": 2, "color": "#10B981", "wip_limit": None},
            ],
            "labels": [
                {"name": "Feature", "color": "#10B981", "position": 0},
                {"name": "Bug", "color": "#EF4444", "position": 1},
            ],
            "cards": [
                {
                    "column_index": 0,
                    "title": "Add your first task",
                    "position": 0,
                    "priority": 0,
                    "labels": ["Feature"],
                },
            ],
        },
    },
    {
        "name": "Sprint Planning",
        "description": "Four columns for agile sprint workflow with review stage",
        "data": {
            "version": 1,
            "board": {
                "name": "Sprint Planning",
                "description": "Plan and track a sprint",
                "background_color": "#1E40AF",
                "voting_enabled": True,
                "card_aging_enabled": True,
            },
            "columns": [
                {"name": "Sprint Backlog", "position": 0, "color": "#6B7280", "wip_limit": None},
                {"name": "In Progress", "position": 1, "color": "#3B82F6", "wip_limit": 4},
                {"name": "Review", "position": 2, "color": "#F59E0B", "wip_limit": 3},
                {"name": "Done", "position": 3, "color": "#10B981", "wip_limit": None},
            ],
            "labels": [
                {"name": "Story", "color": "#10B981", "position": 0},
                {"name": "Spike", "color": "#8B5CF6", "position": 1},
                {"name": "Blocked", "color": "#EF4444", "position": 2},
            ],
            "cards": [
                {
                    "column_index": 0,
                    "title": "Define sprint goal",
                    "position": 0,
                    "priority": 3,
                    "labels": ["Story"],
                },
                {
                    "column_index": 0,
                    "title": "Break down user stories",
                    "position": 1,
                    "priority": 2,
                    "labels": ["Story"],
                },
            ],
        },
    },
    {
        "name": "Bug Tracker",
        "description": "Track bugs from report through QA to resolution",
        "data": {
            "version": 1,
            "board": {
                "name": "Bug Tracker",
                "description": "Track and triage software bugs",
                "background_color": "#7F1D1D",
                "voting_enabled": False,
                "card_aging_enabled": True,
            },
            "columns": [
                {"name": "Reported", "position": 0, "color": "#EF4444", "wip_limit": None},
                {"name": "Triaged", "position": 1, "color": "#F59E0B", "wip_limit": None},
                {"name": "In Progress", "position": 2, "color": "#3B82F6", "wip_limit": 5},
                {"name": "QA", "position": 3, "color": "#8B5CF6", "wip_limit": 3},
                {"name": "Resolved", "position": 4, "color": "#10B981", "wip_limit": None},
            ],
            "labels": [
                {"name": "Critical", "color": "#DC2626", "position": 0},
                {"name": "Regression", "color": "#F97316", "position": 1},
                {"name": "UI", "color": "#3B82F6", "position": 2},
            ],
            "cards": [
                {
                    "column_index": 0,
                    "title": "Example: login fails on Safari",
                    "position": 0,
                    "priority": 4,
                    "labels": ["Critical", "Regression"],
                },
            ],
        },
    },
    {
        "name": "Content Calendar",
        "description": "Plan and publish content across channels",
        "data": {
            "version": 1,
            "board": {
                "name": "Content Calendar",
                "description": "Editorial pipeline for content team",
                "background_color": "#065F46",
                "voting_enabled": False,
                "card_aging_enabled": False,
            },
            "columns": [
                {"name": "Ideas", "position": 0, "color": "#8B5CF6", "wip_limit": None},
                {"name": "Planned", "position": 1, "color": "#3B82F6", "wip_limit": None},
                {"name": "In Production", "position": 2, "color": "#F59E0B", "wip_limit": 4},
                {"name": "Published", "position": 3, "color": "#10B981", "wip_limit": None},
            ],
            "labels": [
                {"name": "Blog", "color": "#3B82F6", "position": 0},
                {"name": "Social", "color": "#EC4899", "position": 1},
                {"name": "Video", "color": "#F59E0B", "position": 2},
            ],
            "cards": [
                {
                    "column_index": 0,
                    "title": "Q3 product launch announcement",
                    "position": 0,
                    "priority": 2,
                    "labels": ["Blog"],
                },
                {
                    "column_index": 1,
                    "title": "Weekly tips thread",
                    "position": 0,
                    "priority": 1,
                    "labels": ["Social"],
                },
            ],
        },
    },
]


def _table(connection: Connection, name: str):
    return connection.engine._openboard_metadata.tables[name]


def _strip_private_card_data(data: dict) -> dict:
    """Remove per-card data that must not leak into shared templates.

    Templates are visible to every user, while the source board may be
    private: comments (with author emails), assignees and attachment
    metadata are dropped, and progress (completed flags) is reset.
    """
    for card in data.get("cards") or []:
        card.pop("comments", None)
        card.pop("attachments", None)
        card.pop("assignee_email", None)
        card["completed"] = False
        for checklist in card.get("checklists") or []:
            for item in checklist.get("items") or []:
                item["checked"] = False
    return data


def ensure_builtin_templates(conn: Connection) -> None:
    """Seed built-in board templates if none exist yet."""
    templates_t = _table(conn, "sys_board_templates")
    count = conn.execute(
        select(func.count()).select_from(templates_t).where(templates_t.c.is_builtin == True)  # noqa: E712
    ).scalar() or 0
    if count:
        return
    for tpl in BUILTIN_TEMPLATES:
        conn.execute(templates_t.insert().values(
            name=tpl["name"],
            description=tpl["description"],
            data_json=json.dumps(tpl["data"], ensure_ascii=False),
            is_builtin=True,
        ))


def list_templates(conn: Connection) -> list[dict]:
    templates_t = _table(conn, "sys_board_templates")
    rows = conn.execute(
        select(templates_t).order_by(templates_t.c.is_builtin.desc(), templates_t.c.name)
    ).all()
    return [dict(r._mapping) for r in rows]


def get_template(conn: Connection, template_id: int) -> dict | None:
    templates_t = _table(conn, "sys_board_templates")
    row = conn.execute(
        select(templates_t).where(templates_t.c.id == template_id).limit(1)
    ).first()
    return dict(row._mapping) if row else None


def save_board_as_template(
    conn: Connection,
    board_id: int,
    name: str,
    description: str | None,
    created_by: int,
) -> int:
    data = _strip_private_card_data(export_board_json(conn, board_id))
    templates_t = _table(conn, "sys_board_templates")
    result = conn.execute(templates_t.insert().values(
        name=name,
        description=description,
        data_json=json.dumps(data, ensure_ascii=False),
        is_builtin=False,
        created_by=created_by,
    ))
    return result.inserted_primary_key[0]


def create_board_from_template(
    conn: Connection,
    user_id: int,
    template_id: int,
    *,
    name: str | None = None,
) -> tuple[int, str]:
    tpl = get_template(conn, template_id)
    if tpl is None:
        raise ValueError("Template not found")
    data = json.loads(tpl["data_json"])
    board_name = name or tpl["name"]
    return import_board_json(conn, user_id, data, name=board_name)
