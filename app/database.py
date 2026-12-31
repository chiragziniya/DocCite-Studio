"""Engine and session factory for the application (relational) database."""

from pathlib import Path
from typing import Any

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, event, make_url
from sqlalchemy.orm import Session, sessionmaker

PROJECT_ROOT = Path(__file__).resolve().parent.parent

SessionFactory = sessionmaker[Session]


def create_db_engine(url: str) -> Engine:
    parsed = make_url(url)
    if parsed.get_backend_name() != "sqlite":
        return create_engine(parsed, pool_pre_ping=True, hide_parameters=True)

    if parsed.database and parsed.database != ":memory:":
        Path(parsed.database).parent.mkdir(parents=True, exist_ok=True)
    # Errors would otherwise carry document text into the log through the statement parameters.
    engine = create_engine(parsed, connect_args={"check_same_thread": False}, hide_parameters=True)

    @event.listens_for(engine, "connect")
    def _configure_sqlite(connection: Any, _record: object) -> None:
        cursor = connection.cursor()
        # SQLite leaves foreign keys off by default and the setting is per connection.
        cursor.execute("PRAGMA foreign_keys=ON")
        # The indexing thread and request threads write concurrently: WAL keeps readers
        # unblocked, and writers wait instead of failing with "database is locked".
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=10000")
        cursor.close()

    return engine


def create_session_factory(engine: Engine) -> SessionFactory:
    # Objects stay readable after commit, so services can return them to routes.
    return sessionmaker(engine, expire_on_commit=False)


def alembic_config() -> Config:
    config = Config(PROJECT_ROOT / "alembic.ini")
    # ConfigParser treats "%" as interpolation syntax.
    config.set_main_option("script_location", str(PROJECT_ROOT / "migrations").replace("%", "%%"))
    return config


def ensure_schema_is_current(engine: Engine) -> None:
    """Refuse to run against an unmigrated database instead of altering it silently."""
    expected = ScriptDirectory.from_config(alembic_config()).get_current_head()
    with engine.connect() as connection:
        current = MigrationContext.configure(connection).get_current_revision()
    if current != expected:
        raise RuntimeError(
            f"The database schema is at revision {current or 'none'}, expected {expected}. "
            "Back up your data and run: uv run alembic upgrade head"
        )
