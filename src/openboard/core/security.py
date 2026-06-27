from __future__ import annotations

import bcrypt
from sqlalchemy import and_, select
from sqlalchemy.engine import Connection

from openboard.core.context import RequestContext


class PermissionDenied(RuntimeError):
    pass


class AuthenticationError(RuntimeError):
    pass


def _table(connection: Connection, name: str):
    return connection.engine._openboard_metadata.tables[name]


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str | None) -> bool:
    if not password_hash:
        return False
    return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))


def authenticate(connection: Connection, email: str, password: str) -> dict:
    users = _table(connection, "sys_users")
    row = connection.execute(
        select(users).where(users.c.email == email).limit(1)
    ).first()
    if row is None or not row._mapping["is_active"]:
        raise AuthenticationError("Invalid credentials")
    if not verify_password(password, row._mapping["password_hash"]):
        raise AuthenticationError("Invalid credentials")
    return dict(row._mapping)


def load_user_context(connection: Connection, user_id: int) -> RequestContext:
    users = _table(connection, "sys_users")
    row = connection.execute(
        select(users).where(users.c.id == user_id).limit(1)
    ).first()
    if row is None or not row._mapping["is_active"]:
        raise AuthenticationError("User is not available")
    return RequestContext(
        user_id=int(row._mapping["id"]),
        user_name=row._mapping["name"],
        user_email=row._mapping["email"],
        is_admin=row._mapping["role"] == "admin",
        avatar_color=row._mapping["avatar_color"],
    )


def set_user_password(connection: Connection, email: str, password: str) -> None:
    users = _table(connection, "sys_users")
    row = connection.execute(
        select(users.c.id).where(users.c.email == email).limit(1)
    ).first()
    if row is None:
        raise ValueError(f"User not found: {email}")
    password_hash = hash_password(password)
    connection.execute(
        users.update().where(users.c.email == email).values(password_hash=password_hash)
    )


def require_board_access(
    connection: Connection,
    context: RequestContext,
    board_id: int,
    min_role: str = "viewer",
) -> str:
    """Return the user's role on the board, or raise PermissionDenied."""
    if context.is_admin:
        members = _table(connection, "sys_board_members")
        row = connection.execute(
            select(members.c.role).where(
                and_(members.c.board_id == board_id, members.c.user_id == context.user_id)
            )
        ).first()
        return row._mapping["role"] if row else "admin"

    members = _table(connection, "sys_board_members")
    row = connection.execute(
        select(members.c.role).where(
            and_(members.c.board_id == board_id, members.c.user_id == context.user_id)
        )
    ).first()

    if row is None:
        raise PermissionDenied("You are not a member of this board")

    role = row._mapping["role"]
    hierarchy = {"viewer": 0, "editor": 1, "owner": 2}
    if hierarchy.get(role, 0) < hierarchy.get(min_role, 0):
        raise PermissionDenied(f"Requires {min_role} access")

    return role
