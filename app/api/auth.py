"""Who is calling. The name always comes from the token, never from the request."""

import datetime as dt
import hashlib
import secrets
from typing import Final

from app.storage import ApiUser, CaseStore

VALID_FOR: Final = dt.timedelta(days=90)


def _hash(token: str) -> str:
    # note: a plain hash is enough, the token is random and far too long to guess
    return hashlib.sha256(token.encode()).hexdigest()


def add_user(
    store: CaseStore, name: str, *, can_approve: bool, valid_for: dt.timedelta = VALID_FOR
) -> str:
    """Returns the token, the only time anyone sees it. A second call replaces the first token."""
    if not name.strip() or len(name) > 80 or not name.isprintable():
        raise ValueError("a name has 1 to 80 printable characters")
    token = f"desk_{secrets.token_urlsafe(32)}"
    store.save_token(
        name.strip(),
        _hash(token),
        can_approve=can_approve,
        expires_at=dt.datetime.now(dt.UTC) + valid_for,
    )
    return token


def find_user(store: CaseStore, token: str) -> ApiUser | None:
    return store.user_of(_hash(token))
