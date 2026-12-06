from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Connection, Engine, event, text
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, SQLModel, create_engine
from sqlalchemy.pool import StaticPool

from app.core.config import settings

if settings.database_url.startswith("sqlite"):
    # `check_same_thread=False` + `StaticPool` is only safe here because
    # `sqlite://` is in-memory: every connection must share the same
    # underlying database, so there can only ever be one. For a real
    # (file or network) database this would force every request thread
    # onto a single shared connection instead of SQLAlchemy's normal
    # per-thread pool checkout.
    engine = create_engine(
        settings.database_url,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        echo=settings.sql_echo,
    )

    @event.listens_for(engine, "connect")
    def _fk_pragma(dbapi_connection, _connection_record):
        # SQLite doesn't enforce foreign keys unless told to per-connection;
        # Postgres enforces them unconditionally, so this pragma is sqlite-only.
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()
else:
    engine = create_engine(
        settings.database_url,
        pool_pre_ping=True,
        # Neon's pooler (and serverless freezes) drop idle connections; recycle before then
        # rather than paying a failed pre-ping and a reconnect.
        pool_recycle=300,
        # Production connects through Neon's transaction-mode pooler, where consecutive
        # statements can land on different server connections: never use server-side
        # prepared statements.
        connect_args={"prepare_threshold": None},
        echo=settings.sql_echo,
    )


# Arbitrary constant for pg_advisory_xact_lock; distinct from the import runner's key.
_STARTUP_LOCK_KEY = 0x44545354  # "DTST"
# How long a starting instance waits for another one's schema work before giving up.
STARTUP_LOCK_TIMEOUT = "15s"
# Postgres ends the session (releasing the lock) if the transaction goes quiet this long,
# e.g. because the serverless function was frozen or killed mid-startup.
STARTUP_IDLE_TIMEOUT = "60s"


class StartupLockBusy(Exception):
    """Another instance held the startup lock for longer than `STARTUP_LOCK_TIMEOUT`."""


@contextmanager
def startup_transaction() -> Iterator[Session]:
    """One transaction for the startup schema work (`create_all`, default rows), serialized
    across instances so two of them can't collide creating the same enum type or table.

    The lock is `pg_advisory_xact_lock`, taken inside that same transaction, so it is released
    by the commit or rollback, or when Postgres ends the session. A session-level
    `pg_advisory_lock` must not be used here: production connects through Neon's
    transaction-mode pooler, which can run the lock, the work and the unlock on different
    server connections, and a lock left on a pooled connection hung every cold start (until
    Vercel's 300 s timeout) on 2026-11-30. `lock_timeout` makes a waiter give up
    (`StartupLockBusy`) instead of hanging, and `idle_in_transaction_session_timeout` ends a
    transaction whose instance stopped mid-way. Commits on success; a no-op lock on SQLite."""
    with engine.connect() as conn:
        with conn.begin():
            if conn.dialect.name == "postgresql":
                conn.execute(text(f"SET LOCAL lock_timeout = '{STARTUP_LOCK_TIMEOUT}'"))
                conn.execute(
                    text(f"SET LOCAL idle_in_transaction_session_timeout = '{STARTUP_IDLE_TIMEOUT}'")
                )
                try:
                    conn.execute(
                        text("SELECT pg_advisory_xact_lock(:key)"), {"key": _STARTUP_LOCK_KEY}
                    )
                except OperationalError as exc:
                    if getattr(exc.orig, "sqlstate", None) == "55P03":  # lock_not_available
                        raise StartupLockBusy from exc
                    raise
            # The session joins the open transaction: its own commit() doesn't end it, so
            # everything commits (or rolls back) together when this block exits.
            with Session(bind=conn) as session:
                yield session
                session.flush()


def init_db(bind: Engine | Connection | None = None) -> None:
    SQLModel.metadata.create_all(bind if bind is not None else engine)


def get_session() -> Iterator[Session]:
    with Session(engine) as session:
        yield session
