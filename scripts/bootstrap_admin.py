import sys

from sqlalchemy.exc import SQLAlchemyError

from exp_platform.config import database
from exp_platform.db.keys import AlreadyBootstrapped, bootstrap


def main() -> int:
    try:
        engine = database()
        try:
            token = bootstrap(engine)
        finally:
            engine.dispose()
    except AlreadyBootstrapped:
        print("An admin key has already been issued.", file=sys.stderr)
        return 1
    except (KeyError, ValueError, SQLAlchemyError):
        print(
            "Bootstrap failed. Check database configuration and access.",
            file=sys.stderr,
        )
        return 1
    print(token, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
