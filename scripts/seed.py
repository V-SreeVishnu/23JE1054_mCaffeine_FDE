"""Create (or reset the password of) the four test users from the brief.

The password comes from the SEED_PASSWORD env var so it never sits in git.
Usage:  SEED_PASSWORD=... python -m scripts.seed
"""
import os
import sys

from sqlalchemy import select

from app.auth import hash_password
from app.db import SessionLocal
from app.init_db import init_db
from app.models import User

USERS = [
    # username,   full name,            creator, approver
    ("creator1", "Creator One", True, False),
    ("creator2", "Creator Two", True, False),
    ("approver1", "Approver One (Finance)", False, True),
    ("lead1", "Lead One (Creator + Approver)", True, True),
]


def main() -> None:
    password = os.getenv("SEED_PASSWORD")
    if not password or len(password) < 8:
        sys.exit("Set SEED_PASSWORD (8+ characters) before seeding.")
    init_db()
    db = SessionLocal()
    try:
        for username, name, c, a in USERS:
            u = db.scalar(select(User).where(User.username == username))
            if u is None:
                u = User(username=username)
                db.add(u)
            u.full_name, u.is_creator, u.is_approver, u.is_active = name, c, a, True
            u.password_hash = hash_password(password)
        db.commit()
        print("seeded:", ", ".join(u[0] for u in USERS))
    finally:
        db.close()


if __name__ == "__main__":
    main()
