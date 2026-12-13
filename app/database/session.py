"""Database engine and session management using SQLAlchemy 2.0 async."""
import threading
from typing import AsyncGenerator
from sqlalchemy import create_engine, event
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.ext.compiler import compiles
from app.core.config import settings


def _configure_sqlite_pragmas(dbapi_connection, _connection_record):
    """Apply SQLite concurrency and integrity PRAGMAs on every new connection."""
    cursor = dbapi_connection.cursor()
    try:
        # NOTE: WAL is intentionally NOT used. vpn-api and vpn-bot share one bind-mounted
        # SQLite file but each container keeps its own -wal/-shm files, so WAL hides
        # writes of one container from the other.
        cursor.execute("PRAGMA journal_mode=DELETE")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA synchronous=FULL")
    finally:
        cursor.close()


# Ensure PostgreSQL UUID and JSONB compile cleanly on SQLite for local dev/testing
@compiles(UUID, "sqlite")
def compile_uuid_sqlite(type_, compiler, **kw):
    return "VARCHAR(36)"


@compiles(JSONB, "sqlite")
def compile_jsonb_sqlite(type_, compiler, **kw):
    return "TEXT"


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy declarative models."""
    pass


# Engine configuration supporting PostgreSQL and SQLite
engine_kwargs = {
    "echo": settings.DEBUG,
}
_is_sqlite_async = "sqlite" in str(settings.DATABASE_URL).lower()
if _is_sqlite_async:
    engine_kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
else:
    engine_kwargs.update({
        "pool_size": 20,
        "max_overflow": 10,
        "pool_pre_ping": True,
    })

engine = create_async_engine(
    settings.DATABASE_URL,
    **engine_kwargs
)
if _is_sqlite_async:
    event.listen(engine.sync_engine, "connect", _configure_sqlite_pragmas)

AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)

# Synchronous session support (for CLI, background sync, or Celery)
_sync_engine = None
_SyncSessionLocal = None
_sync_init_lock = threading.Lock()


def get_sync_session():
    global _sync_engine, _SyncSessionLocal
    if _SyncSessionLocal is None:
        with _sync_init_lock:
            if _SyncSessionLocal is None:
                sync_url = getattr(settings, "DATABASE_URL_SYNC", "")
                if not sync_url or "sqlite" in str(settings.DATABASE_URL).lower():
                    raw_url = str(settings.DATABASE_URL)
                    if "sqlite" in raw_url.lower():
                        sync_url = raw_url.replace("sqlite+aiosqlite:///", "sqlite:///")
                    else:
                        sync_url = raw_url.replace("+asyncpg", "")
                if "sqlite" in str(sync_url).lower():
                    _sync_engine = create_engine(
                        sync_url,
                        connect_args={"check_same_thread": False, "timeout": 30},
                    )
                    event.listen(_sync_engine, "connect", _configure_sqlite_pragmas)
                else:
                    _sync_engine = create_engine(sync_url, pool_pre_ping=True)
                try:
                    Base.metadata.create_all(bind=_sync_engine)
                    from sqlalchemy import text
                    with _sync_engine.begin() as conn:
                        for ddl in (
                            "ALTER TABLE bank_cards ADD COLUMN daily_limit_toman BIGINT NOT NULL DEFAULT 0",
                            "ALTER TABLE bank_cards ADD COLUMN daily_used_toman BIGINT NOT NULL DEFAULT 0",
                            "ALTER TABLE bank_cards ADD COLUMN daily_reset_date VARCHAR(16)",
                        ):
                            try:
                                conn.execute(text(ddl))
                            except Exception:
                                pass
                except Exception:
                    pass
                _SyncSessionLocal = sessionmaker(bind=_sync_engine, expire_on_commit=False)
    return _SyncSessionLocal()


sync_session_factory = get_sync_session
async_session_factory = AsyncSessionLocal


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """Dependency for providing an async database session."""
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
