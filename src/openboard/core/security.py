from __future__ import annotations

import bcrypt
from sqlalchemy import and_, func, select
from sqlalchemy.engine import Connection

from openboard.core.context import RequestContext

# Avatar palette — assigned round-robin to new users.
AVATAR_COLORS = [
    "#F59E0B", "#3B82F6", "#10B981", "#8B5CF6",
    "#EC4899", "#EF4444", "#14B8A6", "#F97316",
]


class PermissionDenied(RuntimeError):
    pass


class AuthenticationError(RuntimeError):
    pass


def _table(connection: Connection, name: str):
    return connection.engine._openboard_metadata.tables[name]


# bcrypt only uses the first 72 bytes of the password; bcrypt>=5 raises
# ValueError for longer input instead of silently truncating.
_BCRYPT_MAX_BYTES = 72


def _password_bytes(password: str) -> bytes:
    return password.encode("utf-8")[:_BCRYPT_MAX_BYTES]


def hash_password(password: str) -> str:
    return bcrypt.hashpw(_password_bytes(password), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str | None) -> bool:
    if not password_hash:
        return False
    try:
        return bcrypt.checkpw(_password_bytes(password), password_hash.encode("utf-8"))
    except ValueError:
        # Malformed hash in the database.
        return False


def normalize_email(email: str) -> str:
    return email.strip().lower()


def authenticate(connection: Connection, email: str, password: str) -> dict:
    users = _table(connection, "sys_users")
    row = connection.execute(
        select(users).where(func.lower(users.c.email) == normalize_email(email)).limit(1)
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
    mapping = row._mapping
    raw_locale = mapping["locale"] if "locale" in mapping.keys() else None
    return RequestContext(
        user_id=int(mapping["id"]),
        user_name=mapping["name"],
        user_email=mapping["email"],
        is_admin=mapping["role"] == "admin",
        avatar_color=mapping["avatar_color"],
        locale=raw_locale or "en",
    )


def set_user_password(connection: Connection, email: str, password: str) -> None:
    users = _table(connection, "sys_users")
    row = connection.execute(
        select(users.c.id).where(func.lower(users.c.email) == normalize_email(email)).limit(1)
    ).first()
    if row is None:
        raise ValueError(f"User not found: {email}")
    password_hash = hash_password(password)
    connection.execute(
        users.update().where(users.c.id == row._mapping["id"]).values(password_hash=password_hash)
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


def next_avatar_color(connection: Connection) -> str:
    """Return the next avatar color in the round-robin palette."""
    users = _table(connection, "sys_users")
    count = connection.execute(select(func.count()).select_from(users)).scalar() or 0
    return AVATAR_COLORS[count % len(AVATAR_COLORS)]


def email_exists(connection: Connection, email: str, exclude_id: int | None = None) -> bool:
    """Check if an email is already taken (optionally excluding a user)."""
    users = _table(connection, "sys_users")
    q = select(users.c.id).where(func.lower(users.c.email) == normalize_email(email))
    if exclude_id is not None:
        q = q.where(users.c.id != exclude_id)
    return connection.execute(q.limit(1)).first() is not None


def active_admin_count(connection: Connection) -> int:
    """Count active admins — used to guard against demoting/deactivating the last one."""
    users = _table(connection, "sys_users")
    return connection.execute(
        select(func.count()).select_from(users).where(
            and_(users.c.role == "admin", users.c.is_active == True)  # noqa: E712
        )
    ).scalar() or 0


def assert_not_last_admin(connection: Connection, user_id: int) -> None:
    """Raise PermissionDenied if `user_id` is the last active admin.

    Called before demoting or deactivating a user to ensure at least one
    active admin always remains.
    """
    users = _table(connection, "sys_users")
    row = connection.execute(
        select(users.c.role, users.c.is_active).where(users.c.id == user_id).limit(1)
    ).first()
    if row is None:
        return
    role, is_active = row._mapping["role"], row._mapping["is_active"]
    if role == "admin" and is_active and active_admin_count(connection) <= 1:
        raise PermissionDenied("Cannot remove the last active admin")
