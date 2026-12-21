"""
Portable database layer supporting PostgreSQL (via DATABASE_URL) and SQLite (via DATABASE_PATH).

Uses SQLAlchemy Core so all queries run cleanly on both Neon/Supabase/Render PostgreSQL
in production and local SQLite files during development and pytest runs.
"""

from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Table,
    Text,
    UniqueConstraint,
    create_engine,
    event,
    inspect,
    text,
)
from sqlalchemy.sql import func

metadata = MetaData()

meetings_table = Table(
    "meetings",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("meeting_type", Text, nullable=False, server_default="Meeting"),
    Column("title", Text, nullable=False),
    Column("meeting_date", Text, nullable=False),
    Column("meeting_time", Text, nullable=False),
    Column("duration", Integer, nullable=False, server_default="60"),
    Column("agenda", Text, server_default=""),
    Column("platform", Text, nullable=False, server_default="Google Meet"),
    Column("meeting_link", Text, server_default=""),
    Column("status", Text, nullable=False, server_default="scheduled"),
    Column("created_at", DateTime, server_default=func.current_timestamp()),
    Index("ix_meetings_status_date", "status", "meeting_date", "meeting_time"),
)

participants_table = Table(
    "participants",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("name", Text, nullable=False),
    Column("whatsapp_number", Text, server_default=""),
    Column("email", Text, server_default=""),
    Column("telegram_chat_id", Text, server_default=""),
    Column("notify_email", Integer, nullable=False, server_default="0"),
    Column("notify_whatsapp", Integer, nullable=False, server_default="0"),
    Column("notify_telegram", Integer, nullable=False, server_default="0"),
    Column("created_at", DateTime, server_default=func.current_timestamp()),
)

meeting_participants_table = Table(
    "meeting_participants",
    metadata,
    Column(
        "meeting_id",
        Integer,
        ForeignKey("meetings.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "participant_id",
        Integer,
        ForeignKey("participants.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("email_status", Text, nullable=False, server_default=""),
    Column("email_error", Text, nullable=False, server_default=""),
    Column("telegram_status", Text, nullable=False, server_default=""),
    Column("telegram_error", Text, nullable=False, server_default=""),
)

admins_table = Table(
    "admins",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("email", Text, nullable=False, unique=True),
    Column("name", Text, nullable=False, server_default="Admin"),
    Column("password_hash", Text, nullable=False),
    Column("is_active", Integer, nullable=False, server_default="1"),
    Column("created_at", DateTime, server_default=func.current_timestamp()),
)

audit_logs_table = Table(
    "audit_logs",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column(
        "admin_id",
        Integer,
        ForeignKey("admins.id", ondelete="SET NULL"),
        nullable=True,
    ),
    Column("admin_email", Text, nullable=False, server_default=""),
    Column("action", Text, nullable=False),
    Column("target_type", Text, nullable=False, server_default=""),
    Column("target_id", Integer, nullable=True),
    Column("details", Text, nullable=False, server_default=""),
    Column("created_at", DateTime, server_default=func.current_timestamp()),
    Index("ix_audit_logs_created_at", "created_at"),
)

reminders_sent_table = Table(
    "reminders_sent",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column(
        "meeting_id",
        Integer,
        ForeignKey("meetings.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column(
        "participant_id",
        Integer,
        ForeignKey("participants.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("channel", Text, nullable=False),
    Column("window", Text, nullable=False),
    Column("sent_at", DateTime, server_default=func.current_timestamp()),
    UniqueConstraint(
        "meeting_id",
        "participant_id",
        "channel",
        "window",
        name="uq_reminders_sent_key",
    ),
)

_engine_cache: dict[str, object] = {}


def normalize_database_url(database_url: str | None, sqlite_path: str) -> str:
    """Resolve DATABASE_URL (Postgres) or fall back to a local SQLite file URL."""
    raw = (database_url or "").strip()
    if not raw:
        return f"sqlite:///{sqlite_path}"
    if raw.startswith("postgres://"):
        return "postgresql+psycopg://" + raw[len("postgres://") :]
    if raw.startswith("postgresql://"):
        return "postgresql+psycopg://" + raw[len("postgresql://") :]
    return raw


def get_engine(database_url: str | None, sqlite_path: str):
    """Return a cached SQLAlchemy Engine for the resolved database URL."""
    url = normalize_database_url(database_url, sqlite_path)
    engine = _engine_cache.get(url)
    if engine is not None:
        return engine

    if url.startswith("sqlite:///"):
        engine = create_engine(
            url,
            connect_args={"check_same_thread": False},
            future=True,
        )

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys = ON")
            cursor.close()
    else:
        engine = create_engine(
            url,
            pool_pre_ping=True,
            pool_recycle=300,
            future=True,
        )

    _engine_cache[url] = engine
    return engine


def init_schema(engine) -> None:
    """Create all tables and backfill any legacy columns on existing SQLite databases."""
    metadata.create_all(engine)

    # Backfill missing columns for pre-existing local SQLite databases.
    inspector = inspect(engine)
    legacy_migrations = {
        "meetings": {
            "meeting_type": "TEXT NOT NULL DEFAULT 'Meeting'",
            "duration": "INTEGER NOT NULL DEFAULT 60",
            "agenda": "TEXT DEFAULT ''",
            "platform": "TEXT NOT NULL DEFAULT 'Google Meet'",
            "meeting_link": "TEXT DEFAULT ''",
            "status": "TEXT NOT NULL DEFAULT 'scheduled'",
        },
        "participants": {
            "telegram_chat_id": "TEXT DEFAULT ''",
            "notify_telegram": "INTEGER NOT NULL DEFAULT 0",
        },
        "meeting_participants": {
            "email_status": "TEXT NOT NULL DEFAULT ''",
            "email_error": "TEXT NOT NULL DEFAULT ''",
            "telegram_status": "TEXT NOT NULL DEFAULT ''",
            "telegram_error": "TEXT NOT NULL DEFAULT ''",
        },
    }

    with engine.begin() as conn:
        for table_name, columns in legacy_migrations.items():
            existing = {col["name"] for col in inspector.get_columns(table_name)}
            for col_name, col_def in columns.items():
                if col_name not in existing:
                    # Static table/column names defined in legacy_migrations above.
                    conn.execute(
                        text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def}")
                    )
