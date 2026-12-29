"""Opens the database once and hands out the checkpointer and the case store together."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg import Connection
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout
from shipdesk_core.settings import Settings

from app.graph.state import CHECKPOINT_TYPES
from app.storage import SETUP_LOCK, CaseStore, PostgresDatabase, SqliteDatabase

CONNECT_SECONDS: Final = 3.0
POOL_WAIT_SECONDS: Final = 30.0
POOL_SIZE: Final = 5
OLD_PASSWORD: Final = "agent"  # noqa: S105


_SET_UP: Final = "Run: uv run python -m scripts.setup_env"


class DatabaseUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class Persistence:
    checkpointer: BaseCheckpointSaver[str]
    store: CaseStore


def serializer() -> JsonPlusSerializer:
    """An explicit list, or a row someone planted in the table could load any class."""
    return JsonPlusSerializer(
        allowed_msgpack_modules=[(t.__module__, t.__name__) for t in CHECKPOINT_TYPES]
    )


def database_url(settings: Settings) -> str:
    """The old password is in the git history, so nothing may run with it any more."""
    url = settings.database_url.get_secret_value()
    if not url:
        raise DatabaseUnavailable(f"There is no database password yet. {_SET_UP}")
    if conninfo_to_dict(url).get("password") == OLD_PASSWORD:
        raise DatabaseUnavailable(f"The database still has the old default password. {_SET_UP}")
    return url


@contextmanager
def _postgres(settings: Settings, pool_wait: float) -> Iterator[Persistence]:
    # note: PostgresSaver needs autocommit and dict rows, or its tables are never committed
    url = database_url(settings)
    pool: ConnectionPool[Connection[dict[str, Any]]] = ConnectionPool(
        url,
        min_size=1,
        max_size=POOL_SIZE,
        timeout=pool_wait,
        open=False,
        kwargs={
            "autocommit": True,
            "prepare_threshold": 0,
            "row_factory": dict_row,
            "connect_timeout": int(CONNECT_SECONDS),
        },
    )

    def connect() -> Connection[dict[str, Any]]:
        return Connection.connect(
            url, autocommit=True, row_factory=dict_row, connect_timeout=int(CONNECT_SECONDS)
        )

    try:
        pool.open(wait=True, timeout=CONNECT_SECONDS)
    except PoolTimeout as exc:
        pool.close()
        raise DatabaseUnavailable(
            "Postgres is not reachable. Start it with: docker compose up -d postgres"
        ) from exc
    with pool:
        saver = PostgresSaver(pool, serde=serializer())
        store = CaseStore(PostgresDatabase(pool, connect))
        with pool.connection() as conn:
            # note: two processes creating the same tables at once would fail
            conn.execute("SELECT pg_advisory_lock(%s)", (SETUP_LOCK,))
            try:
                saver.setup()
                store.setup()
            finally:
                conn.execute("SELECT pg_advisory_unlock(%s)", (SETUP_LOCK,))
        yield Persistence(saver, store)


@contextmanager
def _sqlite(path: Path) -> Iterator[Persistence]:
    # note: a dev dependency, so the container doesn't ship it
    from langgraph.checkpoint.sqlite import SqliteSaver

    path.parent.mkdir(parents=True, exist_ok=True)
    with (
        closing(sqlite3.connect(path, check_same_thread=False)) as checkpoints,
        closing(sqlite3.connect(path, check_same_thread=False)) as cases,
    ):
        store = CaseStore(SqliteDatabase(cases))
        store.setup()
        yield Persistence(SqliteSaver(checkpoints, serde=serializer()), store)


@contextmanager
def _memory() -> Iterator[Persistence]:
    with closing(sqlite3.connect(":memory:", check_same_thread=False)) as cases:
        store = CaseStore(SqliteDatabase(cases))
        store.setup()
        yield Persistence(InMemorySaver(serde=serializer()), store)


@contextmanager
def open_persistence(
    settings: Settings, *, pool_wait: float = POOL_WAIT_SECONDS
) -> Iterator[Persistence]:
    """A caller with a client waiting passes a shorter pool_wait. A run can wait longer."""
    if settings.checkpointer_backend == "postgres":
        opened = _postgres(settings, pool_wait)
    elif settings.checkpointer_backend == "sqlite":
        opened = _sqlite(settings.sqlite_path)
    else:
        opened = _memory()
    with opened as persistence:
        yield persistence
