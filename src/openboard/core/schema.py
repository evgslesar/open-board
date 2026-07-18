from __future__ import annotations

from datetime import UTC, date, datetime

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    Time,
)
from sqlalchemy.engine import Engine


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# System tables
# ---------------------------------------------------------------------------

def system_tables(metadata: MetaData) -> None:
    Table(
        "sys_users",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("email", String(255), nullable=False, unique=True),
        Column("name", String(255), nullable=False),
        Column("password_hash", String(255), nullable=True),
        Column("avatar_color", String(7), nullable=False, default="#F59E0B"),
        Column("bio", Text, nullable=True),
        Column("is_active", Boolean, default=True, nullable=False),
        Column("role", String(20), nullable=False, default="member"),  # admin / member
        Column("email_notifications", Boolean, default=False, nullable=False),
        Column("dark_mode", Boolean, default=False, nullable=False),
        Column("locale", String(8), nullable=False, default="en"),
        Column("created_at", DateTime, default=utcnow, nullable=False),
    )

    Table(
        "sys_boards",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("name", String(255), nullable=False),
        Column("slug", String(100), nullable=False, unique=True),
        Column("description", Text, nullable=True),
        Column("position", Integer, nullable=False, default=0),
        Column("background_color", String(7), nullable=True),
        Column("background_image", String(500), nullable=True),
        Column("voting_enabled", Boolean, default=True, nullable=False),
        Column("card_aging_enabled", Boolean, default=False, nullable=False),
        Column("archived", Boolean, default=False, nullable=False),
        Column("archived_at", DateTime, nullable=True),
        Column("created_by", Integer, nullable=True),
        Column("created_at", DateTime, default=utcnow, nullable=False),
        Column("updated_at", DateTime, default=utcnow, onupdate=utcnow, nullable=False),
    )

    Table(
        "sys_board_members",
        metadata,
        Column("board_id", ForeignKey("sys_boards.id"), primary_key=True),
        Column("user_id", ForeignKey("sys_users.id"), primary_key=True),
        Column("role", String(20), nullable=False, default="editor"),  # owner / editor / viewer
        Column("joined_at", DateTime, default=utcnow, nullable=False),
    )

    Table(
        "sys_audit_log",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("occurred_at", DateTime, default=utcnow, nullable=False),
        Column("user_id", Integer, nullable=True),
        Column("board_id", Integer, nullable=True),
        Column("object_type", String(120), nullable=False),
        Column("object_id", Integer, nullable=True),
        Column("operation", String(80), nullable=False),
        Column("before_json", Text, nullable=True),
        Column("after_json", Text, nullable=True),
        Index("ix_audit_board_time", "board_id", "occurred_at"),
        Index("ix_audit_user_time", "user_id", "occurred_at"),
    )

    Table(
        "sys_operation_log",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("occurred_at", DateTime, default=utcnow, nullable=False),
        Column("user_id", Integer, nullable=True),
        Column("operation", String(80), nullable=False),
        Column("object_type", String(120), nullable=True),
        Column("object_id", Integer, nullable=True),
        Column("details", Text, nullable=True),
    )

    Table(
        "sys_board_templates",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("name", String(255), nullable=False),
        Column("description", Text, nullable=True),
        Column("data_json", Text, nullable=False),
        Column("is_builtin", Boolean, default=False, nullable=False),
        Column("created_by", Integer, nullable=True),
        Column("created_at", DateTime, default=utcnow, nullable=False),
    )


# ---------------------------------------------------------------------------
# Application tables
# ---------------------------------------------------------------------------

def application_tables(metadata: MetaData) -> None:
    # --- Columns ---
    Table(
        "columns",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("board_id", ForeignKey("sys_boards.id"), nullable=False, index=True),
        Column("name", String(255), nullable=False),
        Column("position", Integer, nullable=False, default=0),
        Column("color", String(7), nullable=False, default="#6B7280"),
        Column("wip_limit", Integer, nullable=True),
        Column("wip_mode", String(10), nullable=False, default="soft"),  # soft / hard
        Column("archived", Boolean, default=False, nullable=False),
        Column("archived_at", DateTime, nullable=True),
        Column("created_at", DateTime, default=utcnow, nullable=False),
        Column("updated_at", DateTime, default=utcnow, onupdate=utcnow, nullable=False),
        Index("ix_columns_board_position", "board_id", "position"),
    )

    # --- Cards ---
    Table(
        "cards",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("board_id", ForeignKey("sys_boards.id"), nullable=False, index=True),
        Column("column_id", ForeignKey("columns.id"), nullable=False, index=True),
        Column("title", String(500), nullable=False),
        Column("description", Text, nullable=True),
        Column("position", Integer, nullable=False, default=0),
        Column("priority", Integer, nullable=False, default=0),  # 0-4
        Column("due_date", Date, nullable=True),
        Column("due_time", Time, nullable=True),
        Column("reminder_sent", Boolean, default=False, nullable=False),
        Column("completed", Boolean, default=False, nullable=False),
        Column("completed_at", DateTime, nullable=True),
        Column("completed_by", Integer, nullable=True),
        Column("assigned_to", Integer, nullable=True),
        Column("cover_attachment_id", Integer, nullable=True),
        Column("is_template", Boolean, default=False, nullable=False),
        Column("source_card_id", Integer, nullable=True),
        Column("archived", Boolean, default=False, nullable=False),
        Column("archived_at", DateTime, nullable=True),
        Column("created_by", Integer, nullable=True),
        Column("created_at", DateTime, default=utcnow, nullable=False),
        Column("updated_at", DateTime, default=utcnow, onupdate=utcnow, nullable=False),
        Index("ix_cards_column_position", "column_id", "position"),
        Index("ix_cards_board_assigned", "board_id", "assigned_to"),
        Index("ix_cards_board_due", "board_id", "due_date"),
    )

    # --- Labels ---
    Table(
        "labels",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("board_id", ForeignKey("sys_boards.id"), nullable=False, index=True),
        Column("name", String(100), nullable=False),
        Column("color", String(7), nullable=False, default="#3B82F6"),
        Column("position", Integer, nullable=False, default=0),
        Index("ix_labels_board", "board_id"),
    )

    Table(
        "card_labels",
        metadata,
        Column("card_id", ForeignKey("cards.id", ondelete="CASCADE"), primary_key=True),
        Column("label_id", ForeignKey("labels.id"), primary_key=True),
    )

    # --- Comments ---
    Table(
        "comments",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("card_id", ForeignKey("cards.id", ondelete="CASCADE"), nullable=False, index=True),
        Column("user_id", ForeignKey("sys_users.id"), nullable=False),
        Column("body", Text, nullable=False),
        Column("created_at", DateTime, default=utcnow, nullable=False),
        Column("updated_at", DateTime, default=utcnow, onupdate=utcnow, nullable=False),
        Index("ix_comments_card_created", "card_id", "created_at"),
    )

    # --- Attachments ---
    Table(
        "attachments",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("card_id", ForeignKey("cards.id", ondelete="CASCADE"), nullable=False, index=True),
        Column("filename", String(500), nullable=False),
        Column("stored_filename", String(500), nullable=False),
        Column("file_size", Integer, nullable=False),
        Column("mime_type", String(255), nullable=True),
        Column("is_image", Boolean, default=False, nullable=False),
        Column("width", Integer, nullable=True),
        Column("height", Integer, nullable=True),
        Column("uploaded_by", Integer, nullable=True),
        Column("created_at", DateTime, default=utcnow, nullable=False),
        Index("ix_attachments_card", "card_id"),
    )

    # --- Votes ---
    Table(
        "card_votes",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("card_id", ForeignKey("cards.id", ondelete="CASCADE"), nullable=False),
        Column("user_id", ForeignKey("sys_users.id"), nullable=False),
        Column("voted_at", DateTime, default=utcnow, nullable=False),
        Index("ix_votes_card", "card_id"),
    )

    # --- Checklists ---
    Table(
        "checklists",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("card_id", ForeignKey("cards.id", ondelete="CASCADE"), nullable=False, index=True),
        Column("title", String(255), nullable=False, default="Checklist"),
        Column("position", Integer, nullable=False, default=0),
        Column("created_at", DateTime, default=utcnow, nullable=False),
        Index("ix_checklists_card_position", "card_id", "position"),
    )

    Table(
        "checklist_items",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("checklist_id", ForeignKey("checklists.id", ondelete="CASCADE"), nullable=False, index=True),
        Column("text", String(500), nullable=False),
        Column("checked", Boolean, default=False, nullable=False),
        Column("position", Integer, nullable=False, default=0),
        Column("assigned_to", Integer, nullable=True),
        Column("completed_at", DateTime, nullable=True),
        Column("created_at", DateTime, default=utcnow, nullable=False),
        Index("ix_clitems_cl_position", "checklist_id", "position"),
    )

    # --- Notifications ---
    Table(
        "notifications",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("user_id", ForeignKey("sys_users.id"), nullable=False),
        Column("type", String(50), nullable=False),
        Column("actor_id", Integer, nullable=True),
        Column("board_id", Integer, nullable=True),
        Column("card_id", Integer, nullable=True),
        Column("comment_id", Integer, nullable=True),
        Column("text", Text, nullable=True),
        Column("read", Boolean, default=False, nullable=False),
        Column("read_at", DateTime, nullable=True),
        Column("created_at", DateTime, default=utcnow, nullable=False),
        Index("ix_notif_user_read", "user_id", "read", "created_at"),
    )

    # --- Watchers ---
    Table(
        "card_watchers",
        metadata,
        Column("card_id", ForeignKey("cards.id", ondelete="CASCADE"), primary_key=True),
        Column("user_id", ForeignKey("sys_users.id"), primary_key=True),
        Column("watched_at", DateTime, default=utcnow, nullable=False),
    )

    Table(
        "board_watchers",
        metadata,
        Column("board_id", ForeignKey("sys_boards.id"), primary_key=True),
        Column("user_id", ForeignKey("sys_users.id"), primary_key=True),
        Column("watched_at", DateTime, default=utcnow, nullable=False),
    )

    # --- Custom fields ---
    Table(
        "custom_fields",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("board_id", ForeignKey("sys_boards.id"), nullable=False, index=True),
        Column("name", String(255), nullable=False),
        Column("type", String(20), nullable=False),  # text/number/date/dropdown/checkbox
        Column("options_json", Text, nullable=True),
        Column("position", Integer, nullable=False, default=0),
        Column("created_at", DateTime, default=utcnow, nullable=False),
    )

    Table(
        "custom_field_values",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("card_id", ForeignKey("cards.id", ondelete="CASCADE"), nullable=False, index=True),
        Column("field_id", ForeignKey("custom_fields.id"), nullable=False),
        Column("value", Text, nullable=True),
        Index("ix_cfvalues_card_field", "card_id", "field_id"),
    )


def build_metadata() -> MetaData:
    metadata = MetaData()
    system_tables(metadata)
    application_tables(metadata)
    return metadata


def create_all(engine: Engine) -> MetaData:
    metadata = build_metadata()
    metadata.create_all(engine)
    engine._openboard_metadata = metadata
    return metadata
