"""Offline key management. Treat stdout of issue as a secret."""

import argparse
import json
import sys
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from exp_platform.config import database
from exp_platform.db.keys import inventory, issue, revoke


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("issue").add_argument("scope", choices=("admin", "ingest"))
    actions.add_parser("list")
    actions.add_parser("revoke").add_argument("id", type=UUID)
    args = parser.parse_args()
    try:
        engine = database()
        try:
            result: object
            if args.action == "issue":
                id_, token = issue(engine, args.scope)
                result = {"id": str(id_), "scope": args.scope, "token": token}
            elif args.action == "list":
                result = inventory(engine)
            else:
                if not revoke(engine, args.id):
                    print("Key absent or already revoked.", file=sys.stderr)
                    return 1
                result = {"id": str(args.id), "revoked": True}
        finally:
            engine.dispose()
    except (KeyError, ValueError, SQLAlchemyError):
        print(
            "Key operation failed. Check database configuration and access.",
            file=sys.stderr,
        )
        return 1
    print(json.dumps(result), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
