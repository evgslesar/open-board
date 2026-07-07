from __future__ import annotations

import typer
import uvicorn

from openboard.bootstrap import init_engine
from openboard.core.security import hash_password
from openboard.db import transaction

app = typer.Typer(help="Open Board - Kanban task tracker")


@app.command("init-db")
def init_db() -> None:
    init_engine()
    typer.echo("Database initialized")


@app.command("seed-demo")
def seed_demo() -> None:
    engine, _ = init_engine()
    with transaction(engine) as conn:
        _seed_users(conn)
        _seed_boards(conn)
    typer.echo("Demo data seeded")
    typer.echo("Login: admin@example.local  Password: admin")


@app.command("set-password")
def set_password(email: str, password: str) -> None:
    from openboard.core.security import set_user_password
    engine, _ = init_engine()
    with transaction(engine) as conn:
        set_user_password(conn, email, password)
    typer.echo(f"Password updated for {email}")


@app.command("compile-translations")
def compile_translations() -> None:
    """Compile gettext .po files into .mo catalogs."""
    from openboard.i18n import compile_translation_catalogs, locales_dir

    count = compile_translation_catalogs()
    if count == 0:
        typer.echo(f"No catalogs compiled (check {locales_dir()})")
    else:
        typer.echo(f"Compiled {count} translation catalog(s)")


@app.command("run")
def run(host: str = "127.0.0.1", port: int = 8001) -> None:
    uvicorn.run(
        "openboard.web.app:create_app",
        host=host,
        port=port,
        factory=True,
        reload=False,
    )


def _seed_users(conn) -> None:
    from sqlalchemy import select
    users = conn.engine._openboard_metadata.tables["sys_users"]
    existing = conn.execute(select(users.c.id).where(users.c.email == "admin@example.local")).first()
    if existing:
        return
    conn.execute(users.insert().values(
        email="admin@example.local", name="Admin", password_hash=hash_password("admin"),
        role="admin", avatar_color="#F59E0B",
    ))
    conn.execute(users.insert().values(
        email="manager@example.local", name="Manager", password_hash=hash_password("manager"),
        role="member", avatar_color="#3B82F6",
    ))


def _seed_boards(conn) -> None:
    from sqlalchemy import select
    from openboard.core.naming import unique_slug

    metadata = conn.engine._openboard_metadata
    boards = metadata.tables["sys_boards"]
    members = metadata.tables["sys_board_members"]
    columns = metadata.tables["columns"]
    cards = metadata.tables["cards"]
    labels = metadata.tables["labels"]
    users = metadata.tables["sys_users"]

    existing = conn.execute(select(boards.c.id).limit(1)).first()
    if existing:
        return

    admin_row = conn.execute(select(users.c.id).where(users.c.email == "admin@example.local")).first()
    mgr_row = conn.execute(select(users.c.id).where(users.c.email == "manager@example.local")).first()
    admin_id = admin_row._mapping["id"] if admin_row else 1
    manager_id = mgr_row._mapping["id"] if mgr_row else 2

    slug = unique_slug(conn, "Product Development")
    result = conn.execute(boards.insert().values(
        name="Product Development", slug=slug,
        description="Demo board for Open Board",
        position=0, created_by=admin_id,
        background_color="#1E3A8A",
    ))
    board_id = result.inserted_primary_key[0]

    conn.execute(members.insert().values(board_id=board_id, user_id=admin_id, role="owner"))
    conn.execute(members.insert().values(board_id=board_id, user_id=manager_id, role="editor"))

    # Labels
    label_data = [
        ("Bug", "#EF4444"), ("Feature", "#10B981"), ("Urgent", "#F59E0B"),
        ("Docs", "#3B82F6"), ("Idea", "#8B5CF6"),
    ]
    label_ids = []
    for pos, (name, color) in enumerate(label_data):
        r = conn.execute(labels.insert().values(
            board_id=board_id, name=name, color=color, position=pos,
        ))
        label_ids.append(r.inserted_primary_key[0])

    # Columns
    col_data = [
        ("Backlog", "#6B7280", None),
        ("In Progress", "#3B82F6", 5),
        ("Review", "#F59E0B", 3),
        ("Done", "#10B981", None),
    ]
    col_ids = []
    for pos, (name, color, wip) in enumerate(col_data):
        r = conn.execute(columns.insert().values(
            board_id=board_id, name=name, position=pos, color=color, wip_limit=wip,
        ))
        col_ids.append(r.inserted_primary_key[0])

    # Cards
    from openboard.core.schema import utcnow
    from datetime import date, timedelta

    today = date.today()
    card_data = [
        # (col_idx, title, priority, due_offset, assignee, labels, description)
        (0, "Research: competitor analysis", 2, 7, manager_id, [label_ids[4]], "Analyze top 3 competitors and their pricing"),
        (0, "Design: new landing page", 1, None, None, [label_ids[1]], None),
        (0, "Bug: login redirect on Safari", 3, 2, admin_id, [label_ids[0]], "Users on Safari get redirected to /login after successful auth"),
        (0, "Write API documentation", 0, None, manager_id, [label_ids[3]], None),
        (1, "Implement: user notifications", 4, 3, admin_id, [label_ids[1], label_ids[2]], "Real-time notification system with WebSocket"),
        (1, "Feature: card templates", 2, 14, None, [label_ids[1]], "Allow saving cards as templates"),
        (1, "Optimize: database queries", 3, 5, admin_id, [], "Add indexes and optimize slow queries on board view"),
        (2, "Review: dark mode PR", 2, 1, manager_id, [label_ids[3], label_ids[4]], None),
        (3, "Setup: CI/CD pipeline", 0, None, admin_id, [], None),
        (3, "Fix: timezone in due dates", 1, -1, admin_id, [label_ids[0]], "Cards showing wrong due date in UTC+8"),
    ]

    card_label_t = metadata.tables["card_labels"]
    for pos, (col_idx, title, priority, due_off, assignee, card_labels, desc) in enumerate(card_data):
        due = today + timedelta(days=due_off) if due_off else None
        r = conn.execute(cards.insert().values(
            board_id=board_id, column_id=col_ids[col_idx],
            title=title, position=pos, priority=priority,
            due_date=due, assigned_to=assignee,
            description=desc, created_by=admin_id,
        ))
        card_id = r.inserted_primary_key[0]
        for lid in card_labels:
            conn.execute(card_label_t.insert().values(card_id=card_id, label_id=lid))

    comments = metadata.tables["comments"]
    conn.execute(comments.insert().values(
        card_id=1, user_id=admin_id,
        body="@Manager can you take a look at the competitor analysis?",
    ))


if __name__ == "__main__":
    app()