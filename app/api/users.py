"""Add or remove a person who may use the API. Needs access to the database."""

import argparse
import sys
from collections.abc import Sequence

from shipdesk_core.settings import Settings

from app.api.auth import VALID_FOR, add_user
from app.graph.checkpointer import DatabaseUnavailable, open_persistence


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", help="make a token, or replace the one this person has")
    add.add_argument("--name", required=True, help="shown on every decision of this person")
    add.add_argument("--approver", action="store_true", help="may approve and reject")
    remove = commands.add_parser("remove", help="the token stops working at once")
    remove.add_argument("--name", required=True)
    args = parser.parse_args(argv)
    try:
        with open_persistence(Settings()) as persistence:
            if args.command == "add":
                token = add_user(persistence.store, args.name, can_approve=args.approver)
                print(f"Valid for {VALID_FOR.days} days, not shown again.", file=sys.stderr)
                # note: stdout holds the token only, so a script can read it
                print(token)
                return 0
            removed = persistence.store.drop_token(args.name)
    except (DatabaseUnavailable, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 1
    print("removed" if removed else "nobody has this name", file=sys.stderr)
    return 0 if removed else 1


if __name__ == "__main__":
    raise SystemExit(main())
