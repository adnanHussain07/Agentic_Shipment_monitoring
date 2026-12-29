"""Cases and the outbox. One set of statements for Postgres and the SQLite dev fallback."""

import datetime as dt
import re
import sqlite3
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, suppress
from typing import Any, Final, Literal, Protocol

from psycopg import Connection, OperationalError
from psycopg.rows import DictRow
from psycopg_pool import ConnectionPool
from shipdesk_core.schemas import Contract, ExceptionEvent, ShipmentId, TriageResult

from app.graph.state import Execution, HumanDecision, PriorVerdict

OutboxKind = Literal["customer_message", "reroute_stub"]
Pool = ConnectionPool[Any]
Params = Mapping[str, object]

# note: any fixed number works, it only has to be the same in every process
SETUP_LOCK: Final = 5_214_004

_TABLES: Final = (
    """CREATE TABLE IF NOT EXISTS cases (
        thread_id TEXT PRIMARY KEY,
        event_id TEXT NOT NULL,
        shipment_id TEXT NOT NULL,
        carrier TEXT NOT NULL,
        event_code TEXT NOT NULL,
        occurred_at {timestamp} NOT NULL,
        event {json} NOT NULL,
        result {json} NOT NULL,
        exception_type TEXT NOT NULL,
        is_false_positive BOOLEAN NOT NULL,
        recommended_action TEXT NOT NULL,
        tainted BOOLEAN NOT NULL,
        remember BOOLEAN NOT NULL,
        human_decision TEXT,
        decided_by TEXT,
        decided_at {timestamp},
        execution {json},
        closed_at {timestamp} NOT NULL
    )""",
    """CREATE INDEX IF NOT EXISTS cases_shipment ON cases (shipment_id, occurred_at)""",
    """CREATE INDEX IF NOT EXISTS cases_event_code ON cases (event_code, occurred_at)""",
    """CREATE TABLE IF NOT EXISTS outbox (
        thread_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        shipment_id TEXT NOT NULL,
        message TEXT NOT NULL,
        queued_at {timestamp} NOT NULL,
        PRIMARY KEY (thread_id, kind)
    )""",
    """CREATE TABLE IF NOT EXISTS pending_cases (
        event_id TEXT PRIMARY KEY,
        shipment_id TEXT NOT NULL,
        carrier TEXT NOT NULL,
        event_code TEXT NOT NULL,
        occurred_at {timestamp} NOT NULL,
        event {json} NOT NULL,
        status TEXT NOT NULL,
        received_at {timestamp} NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS runs (
        thread_id TEXT PRIMARY KEY,
        shipment_id TEXT NOT NULL,
        started_at {timestamp} NOT NULL
    )""",
    """CREATE INDEX IF NOT EXISTS runs_shipment ON runs (shipment_id, started_at)""",
    """CREATE TABLE IF NOT EXISTS used_tokens (
        token_id TEXT PRIMARY KEY,
        expires_at {timestamp} NOT NULL
    )""",
)

_FIRST_USE: Final = """INSERT INTO used_tokens (token_id, expires_at)
    VALUES (:token_id, :expires_at) ON CONFLICT (token_id) DO NOTHING RETURNING token_id"""

_FORGET_USES: Final = "DELETE FROM used_tokens WHERE expires_at < :now"

_ADD_RUN: Final = """INSERT INTO runs (thread_id, shipment_id, started_at)
    VALUES (:thread_id, :shipment_id, :started_at) ON CONFLICT (thread_id) DO NOTHING"""

_RUNS_SINCE: Final = """SELECT COUNT(*) AS runs FROM runs
    WHERE shipment_id = :shipment_id AND started_at > :since"""

_ADD_PENDING: Final = """INSERT INTO pending_cases (
        event_id, shipment_id, carrier, event_code, occurred_at, event, status, received_at
    ) VALUES (
        :event_id, :shipment_id, :carrier, :event_code, :occurred_at, :event, 'pending',
        :received_at
    ) ON CONFLICT (event_id) DO NOTHING RETURNING event_id"""

_PENDING: Final = """SELECT event FROM pending_cases WHERE event_id = :event_id"""

# note: running the last node twice writes the same row, never a second one
_SAVE_CASE: Final = """INSERT INTO cases (
        thread_id, event_id, shipment_id, carrier, event_code, occurred_at, event, result,
        exception_type, is_false_positive, recommended_action, tainted, remember,
        human_decision, decided_by, decided_at, execution, closed_at
    ) VALUES (
        :thread_id, :event_id, :shipment_id, :carrier, :event_code, :occurred_at, :event, :result,
        :exception_type, :is_false_positive, :recommended_action, :tainted, :remember,
        :human_decision, :decided_by, :decided_at, :execution, :closed_at
    ) ON CONFLICT (thread_id) DO NOTHING"""

_PRIOR_VERDICTS: Final = """SELECT shipment_id, carrier, event_code, occurred_at, exception_type,
        is_false_positive, recommended_action, human_decision
    FROM cases
    WHERE remember AND event_id <> :event_id AND occurred_at < :occurred_at
        AND (shipment_id = :shipment_id OR event_code = :event_code)
    ORDER BY (shipment_id = :shipment_id) DESC, (carrier = :carrier) DESC, occurred_at DESC
    LIMIT :limit"""

_ADD_TO_OUTBOX: Final = """INSERT INTO outbox (thread_id, kind, shipment_id, message, queued_at)
    VALUES (:thread_id, :kind, :shipment_id, :message, :queued_at)
    ON CONFLICT (thread_id, kind) DO NOTHING"""

_OUTBOX: Final = """SELECT thread_id, kind, shipment_id, message, queued_at FROM outbox
    WHERE thread_id = :thread_id ORDER BY kind"""


class ThreadBusy(RuntimeError):
    """Someone else is deciding on or continuing this run right now."""


class OutboxItem(Contract):
    thread_id: str
    kind: OutboxKind
    shipment_id: ShipmentId
    message: str
    queued_at: dt.datetime


class ClosedCase(Contract):
    thread_id: str
    event: ExceptionEvent
    result: TriageResult
    tainted: bool
    decision: HumanDecision | None
    execution: Execution | None


class Database(Protocol):
    def run(self, statement: str, params: Params) -> list[dict[str, Any]]: ...
    def setup(self) -> None: ...
    def thread_lock(self, thread_id: str) -> AbstractContextManager[None]: ...


class PostgresDatabase:
    def __init__(self, pool: Pool, connect: Callable[[], Connection[Any]]) -> None:
        self._pool = pool
        self._connect = connect

    def run(self, statement: str, params: Params) -> list[dict[str, Any]]:
        # note: psycopg wants %(name)s, sqlite wants :name
        query = re.sub(r":(\w+)", r"%(\1)s", statement).encode()
        with self._pool.connection() as conn:
            cursor = conn.execute(query, params)
            rows: list[DictRow] = cursor.fetchall() if cursor.description else []
            return rows

    def setup(self) -> None:
        with self._pool.connection() as conn:
            for table in _TABLES:
                conn.execute(table.format(timestamp="TIMESTAMPTZ", json="JSONB").encode())

    @contextmanager
    def thread_lock(self, thread_id: str) -> Iterator[None]:
        """Postgres drops the lock when the process dies, so a crash can't block a run."""
        key = {"key": thread_id}
        # note: a lock lasts as long as the model call, from the pool it would starve the queries
        with self._connect() as conn:
            row = conn.execute(
                "SELECT pg_try_advisory_lock(hashtextextended(%(key)s, 0)) AS locked", key
            ).fetchone()
            if not row or not row["locked"]:
                raise ThreadBusy(f"thread {thread_id} is in use by another process")
            try:
                yield
            finally:
                # note: if the connection is gone, so is the lock
                with suppress(OperationalError):
                    conn.execute("SELECT pg_advisory_unlock(hashtextextended(%(key)s, 0))", key)


class SqliteDatabase:
    """For development and unit tests. The lock only works inside one process."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._conn.row_factory = sqlite3.Row
        self._write = threading.Lock()
        self._busy: set[str] = set()

    @staticmethod
    def _plain(value: object) -> object:
        # note: sqlite compares timestamps as text, so they all have to be utc in one format
        if isinstance(value, dt.datetime):
            return value.astimezone(dt.UTC).isoformat(timespec="microseconds")
        return value

    def run(self, statement: str, params: Params) -> list[dict[str, Any]]:
        with self._write, self._conn:
            values = {k: self._plain(v) for k, v in params.items()}
            return [dict(row) for row in self._conn.execute(statement, values).fetchall()]

    def setup(self) -> None:
        for table in _TABLES:
            self.run(table.format(timestamp="TEXT", json="TEXT"), {})

    @contextmanager
    def thread_lock(self, thread_id: str) -> Iterator[None]:
        with self._write:
            if thread_id in self._busy:
                raise ThreadBusy(f"thread {thread_id} is in use")
            self._busy.add(thread_id)
        try:
            yield
        finally:
            self._busy.discard(thread_id)


class CaseStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    def setup(self) -> None:
        self._db.setup()

    def thread_lock(self, thread_id: str) -> AbstractContextManager[None]:
        return self._db.thread_lock(thread_id)

    def use_token(self, token_id: str, expires_at: int) -> bool:
        """True for the first use only. The database decides, so two servers can't both say yes."""
        expires = dt.datetime.fromtimestamp(expires_at, dt.UTC)
        used = self._db.run(_FIRST_USE, {"token_id": token_id, "expires_at": expires})
        # note: an expired token is refused before it gets here. a day of room for a wrong clock
        self._db.run(_FORGET_USES, {"now": dt.datetime.now(dt.UTC) - dt.timedelta(days=1)})
        return bool(used)

    def add_run(self, thread_id: str, shipment_id: str, started_at: dt.datetime) -> None:
        self._db.run(
            _ADD_RUN,
            {"thread_id": thread_id, "shipment_id": shipment_id, "started_at": started_at},
        )

    def runs_since(self, shipment_id: str, since: dt.datetime) -> int:
        [row] = self._db.run(_RUNS_SINCE, {"shipment_id": shipment_id, "since": since})
        return int(row["runs"])

    def close_case(self, case: ClosedCase) -> None:
        event, result, decision = case.event, case.result, case.decision
        # note: no verdict to learn from without an answer, and never one from a suspicious run
        undecided = result.recommended_action == "needs_human_review"
        self._db.run(
            _SAVE_CASE,
            {
                "thread_id": case.thread_id,
                "event_id": event.event_id,
                "shipment_id": event.shipment_id,
                "carrier": event.carrier,
                "event_code": event.event_code,
                "occurred_at": event.occurred_at,
                "event": event.model_dump_json(),
                "result": result.model_dump_json(),
                "exception_type": result.exception_type,
                "is_false_positive": result.is_false_positive,
                "recommended_action": result.recommended_action,
                "tainted": case.tainted,
                "remember": not (undecided or result.injection_suspected),
                "human_decision": decision.decision if decision else None,
                "decided_by": decision.by if decision else None,
                "decided_at": decision.decided_at if decision else None,
                "execution": case.execution.model_dump_json() if case.execution else None,
                "closed_at": dt.datetime.now(dt.UTC),
            },
        )

    def prior_verdicts(self, event: ExceptionEvent, limit: int) -> list[PriorVerdict]:
        """Only verdicts from before this event, going by the event clock."""
        rows = self._db.run(
            _PRIOR_VERDICTS,
            {
                "event_id": event.event_id,
                "occurred_at": event.occurred_at,
                "shipment_id": event.shipment_id,
                "event_code": event.event_code,
                "carrier": event.carrier,
                "limit": limit,
            },
        )
        return [PriorVerdict.model_validate(row) for row in rows]

    def add_pending(self, event: ExceptionEvent) -> Literal["stored", "repeated", "conflict"]:
        """The first version of an event wins. A changed one is reported, never dropped silently."""
        added = self._db.run(
            _ADD_PENDING,
            {
                "event_id": event.event_id,
                "shipment_id": event.shipment_id,
                "carrier": event.carrier,
                "event_code": event.event_code,
                "occurred_at": event.occurred_at,
                "event": event.model_dump_json(),
                "received_at": dt.datetime.now(dt.UTC),
            },
        )
        if added:
            return "stored"
        [row] = self._db.run(_PENDING, {"event_id": event.event_id})
        # note: postgres returns the json as a dict, sqlite as text
        raw = row["event"]
        known = (
            ExceptionEvent.model_validate_json(raw)
            if isinstance(raw, str)
            else ExceptionEvent.model_validate(raw)
        )
        return "repeated" if known == event else "conflict"

    def add_to_outbox(self, item: OutboxItem) -> None:
        """One item per run and kind, so repeating the executor can't send twice."""
        self._db.run(_ADD_TO_OUTBOX, item.model_dump())

    def outbox(self, thread_id: str) -> Sequence[OutboxItem]:
        rows = self._db.run(_OUTBOX, {"thread_id": thread_id})
        return [OutboxItem.model_validate(row) for row in rows]
