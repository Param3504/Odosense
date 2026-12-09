import secrets
import sys

from app.auth import hash_token
from app.db import SessionLocal, init_db
from app.models import Owner


def create_owner(name: str) -> str:
    init_db()
    token = secrets.token_urlsafe(32)
    with SessionLocal() as session:
        session.add(Owner(name=name, token_hash=hash_token(token)))
        session.commit()
    return token


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[1] != "create-owner":
        sys.stderr.write('usage: python -m app.cli create-owner "Name"\n')
        return 2
    sys.stdout.write(create_owner(argv[2]) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
