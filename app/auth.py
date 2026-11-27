"""Authentication (who are you?) and the role dependencies (what may you do?).

Every protected route depends on `current_user`. It is the single place that
turns "no valid login" into 401. Role checks that are pure role checks
(e.g. "must be an approver") live in `require_approver` / `require_creator`
and give 403. Checks that depend on a specific PO (ownership, self-approval,
status) live in app/workflow.py, next to the state machine.
"""
import hashlib
import secrets
from datetime import datetime, timedelta, timezone

import bcrypt
from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app import config
from app.db import get_db
from app.models import AuthSession, User

# bcrypt work factor 12 ~ 0.2-0.3 s per hash: slow for an attacker who steals
# the table, still fine for a human logging in.
BCRYPT_ROUNDS = 12

# Used when the username does not exist, so a wrong username and a wrong
# password take the same time and return the same message (no user enumeration).
_DUMMY_HASH = bcrypt.hashpw(b"not-a-real-password", bcrypt.gensalt(BCRYPT_ROUNDS))


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(BCRYPT_ROUNDS)).decode("ascii")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("ascii"))
    except ValueError:
        return False


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def authenticate(db: Session, username: str, password: str) -> User | None:
    user = db.scalar(select(User).where(User.username == username.strip().lower()))
    if user is None:
        bcrypt.checkpw(password.encode("utf-8"), _DUMMY_HASH)  # equalise timing
        return None
    if not verify_password(password, user.password_hash) or not user.is_active:
        return None
    return user


def start_session(db: Session, response: Response, user: User) -> None:
    # 256 bits of randomness; only the hash is stored, so a leaked DB dump
    # cannot be replayed as a cookie.
    token = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(hours=config.SESSION_TTL_HOURS)
    db.add(AuthSession(token_hash=_token_hash(token), user_id=user.id, expires_at=expires))
    db.commit()
    response.set_cookie(
        config.SESSION_COOKIE_NAME,
        token,
        max_age=config.SESSION_TTL_HOURS * 3600,
        httponly=True,  # JavaScript cannot read it, so XSS cannot steal it
        secure=config.COOKIE_SECURE,  # HTTPS only in production
        samesite="lax",  # not sent on cross-site POSTs: basic CSRF protection
        path="/",
    )


def end_session(db: Session, request: Request, response: Response) -> None:
    token = request.cookies.get(config.SESSION_COOKIE_NAME)
    if token:
        db.execute(delete(AuthSession).where(AuthSession.token_hash == _token_hash(token)))
        db.commit()
    response.delete_cookie(config.SESSION_COOKIE_NAME, path="/")


def _unauthorized() -> HTTPException:
    return HTTPException(status.HTTP_401_UNAUTHORIZED, "Please log in.")


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    """Rule 1: a request with no valid login is refused with 401.

    The user row (and so the roles) is re-read from the DB on every request;
    nothing about permissions is trusted from the client.
    """
    token = request.cookies.get(config.SESSION_COOKIE_NAME)
    if not token:
        raise _unauthorized()
    session = db.scalar(select(AuthSession).where(AuthSession.token_hash == _token_hash(token)))
    if session is None:
        raise _unauthorized()
    expires_at = session.expires_at
    if expires_at.tzinfo is None:  # SQLite returns naive datetimes
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= datetime.now(timezone.utc):
        db.delete(session)
        db.commit()
        raise _unauthorized()
    user = session.user
    if not user.is_active:
        raise _unauthorized()
    request.state.username = user.username  # picked up by the request logger
    return user


def require_creator(user: User = Depends(current_user)) -> User:
    if not user.is_creator:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Creators can do this.")
    return user


def require_approver(user: User = Depends(current_user)) -> User:
    """Rule 2: only Approvers can approve or reject (403 for anyone else)."""
    if not user.is_approver:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Approvers can approve or reject POs.")
    return user
