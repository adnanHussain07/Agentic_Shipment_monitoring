"""Tests and proofs get their own database, so they can't touch the development data."""

import os
from typing import Final

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from shipdesk_core.settings import Settings

SERVER: Final = "postgresql://agent@127.0.0.1:5432/agentdb_test"


def test_database_url() -> str:
    """Create the database if it's missing. Refuses any name that doesn't end in _test."""
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        password = Settings().postgres_password
        if password is None:
            raise ValueError("no database password, run: uv run python -m scripts.setup_env")
        url = make_conninfo(SERVER, password=password.get_secret_value())
    name = str(conninfo_to_dict(url).get("dbname", ""))
    if not name.endswith("_test"):
        raise ValueError(f"TEST_DATABASE_URL must name a database ending in _test, not {name!r}")
    admin = make_conninfo(url, dbname="postgres")
    with psycopg.connect(admin, autocommit=True, connect_timeout=5) as conn:
        found = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
        if not found:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    return url
