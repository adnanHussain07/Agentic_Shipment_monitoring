"""Makes the database password, writes it to .env and sets it on an existing database."""

import re
import secrets
import sys
from pathlib import Path
from typing import Final

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from shipdesk_core.paths import repo_root

ENV: Final = repo_root() / ".env"
SERVER: Final = "postgresql://agent@127.0.0.1:5432/postgres"
OLD_PASSWORD: Final = "agent"  # noqa: S105
_PASSWORD: Final = re.compile(r"^POSTGRES_PASSWORD=(\S+)", re.MULTILINE)


def write_password(path: Path) -> str:
    """Keeps every other line. A database url with the old password goes, the app builds its own."""
    if not path.exists():
        path.write_text((repo_root() / ".env.example").read_text(encoding="utf-8"), "utf-8")
    text = path.read_text(encoding="utf-8")
    text = re.sub(r"^DATABASE_URL=\S*//agent:agent@.*\n?", "", text, flags=re.MULTILINE)
    found = _PASSWORD.search(text)
    password = found.group(1) if found else secrets.token_urlsafe(24)
    if not found:
        text = re.sub(r"^POSTGRES_PASSWORD=.*\n?", "", text, flags=re.MULTILINE)
        text = f"{text.rstrip()}\nPOSTGRES_PASSWORD={password}\n"
    path.write_text(text, encoding="utf-8", newline="\n")
    return password


def _connect(password: str) -> psycopg.Connection[tuple[object, ...]]:
    return psycopg.connect(
        make_conninfo(SERVER, password=password), autocommit=True, connect_timeout=5
    )


def change_password(new: str) -> str:
    try:
        with _connect(new):
            return "The database already has this password."
    except psycopg.OperationalError:
        pass
    try:
        with _connect(OLD_PASSWORD) as conn:
            conn.execute(sql.SQL("ALTER ROLE agent PASSWORD {}").format(sql.Literal(new)))
    except psycopg.OperationalError:
        return (
            "No database with the old password is running. A new one starts with the new password. "
            "If yours is older, start it and run this again."
        )
    return "The password of the running database was changed."


def main() -> int:
    password = write_password(ENV)
    # note: never the password itself, not even here
    print("POSTGRES_PASSWORD is in .env.")
    print(change_password(password))
    return 0


if __name__ == "__main__":
    sys.exit(main())
