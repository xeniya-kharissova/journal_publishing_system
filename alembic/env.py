"""Alembic migration environment supporting SQLite and PostgreSQL."""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import Connection, pool, text

from app.core.config import get_settings
from app.core.database import create_db_engine
from app.models import Base  # noqa: F401 - ensures all ORM models are registered

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _resolve_database_url() -> str:
    configured = config.get_main_option("sqlalchemy.url")
    if configured:
        return configured
    return get_settings().database_url


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    url = _resolve_database_url()
    is_sqlite = url.startswith("sqlite")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=is_sqlite,
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def _ensure_wide_alembic_version_table(connection: Connection) -> None:
    """Ensure alembic_version.version_num fits descriptive revision IDs (>32 chars) on PostgreSQL."""
    if connection.dialect.name != "postgresql":
        return
    connection.execute(
        text(
            "CREATE TABLE IF NOT EXISTS alembic_version ("
            "version_num VARCHAR(128) NOT NULL, "
            "CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num)"
            ")"
        )
    )
    connection.execute(
        text("ALTER TABLE alembic_version ALTER COLUMN version_num TYPE VARCHAR(128)")
    )


def _set_sqlite_foreign_keys(connection: Connection, *, enabled: bool) -> None:
    """Toggle SQLite PRAGMA foreign_keys outside any active transaction."""
    raw_connection = connection.connection
    cursor = raw_connection.cursor()
    try:
        cursor.execute(f"PRAGMA foreign_keys={'ON' if enabled else 'OFF'}")
    finally:
        cursor.close()


def _verify_sqlite_foreign_keys(connection: Connection) -> None:
    """Verify SQLite referential integrity after batch_alter_table rebuilds."""
    raw_connection = connection.connection
    cursor = raw_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_key_check")
        violations = cursor.fetchall()
    finally:
        cursor.close()
    if violations:
        raise RuntimeError(
            f"SQLite foreign key integrity check failed after migrations: {violations}"
        )


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    url = _resolve_database_url()
    is_sqlite = url.startswith("sqlite")
    connectable = create_db_engine(url)
    if not is_sqlite:
        # Use NullPool for short-lived migration runs against network databases.
        connectable.dispose()
        from sqlalchemy import create_engine

        connectable = create_engine(url, poolclass=pool.NullPool)

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=is_sqlite,
            compare_type=True,
        )

        if is_sqlite:
            # PRAGMA foreign_keys must be toggled outside a transaction so SQLite
            # op.batch_alter_table rebuilds can safely drop/recreate referenced tables.
            _set_sqlite_foreign_keys(connection, enabled=False)
            try:
                with context.begin_transaction():
                    context.run_migrations()
            finally:
                _set_sqlite_foreign_keys(connection, enabled=True)
            _verify_sqlite_foreign_keys(connection)
        else:
            with context.begin_transaction():
                _ensure_wide_alembic_version_table(connection)
                context.run_migrations()

    connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
