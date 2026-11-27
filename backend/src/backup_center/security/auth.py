"""Authentication, sessions, CSRF, RBAC, login rate limiting and audit helpers."""

from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta
from typing import Annotated

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..core.config import get_settings
from ..core.db import session_scope
from ..core.logging import correlation_id
from ..models import AuditLog, AuthSession, LoginAttempt, User
from ..models.base import utcnow

COOKIE = "bc_session"
ROLES = {"viewer": 1, "operator": 2, "admin": 3}
_ph = PasswordHasher()  # argon2id defaults (RFC 9106 low-memory profile)
_DUMMY = _ph.hash("not-a-real-password")


def hash_password(pw: str) -> str:
    return _ph.hash(pw)


def verify_password(hash_: str, pw: str) -> bool:
    try:
        return _ph.verify(hash_, pw)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def check_password_policy(pw: str) -> None:
    if len(pw) < 12:
        raise HTTPException(422, "password must be at least 12 characters")


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "-"


def rate_limited(s: Session, key: str) -> bool:
    st = get_settings()
    since = utcnow() - timedelta(seconds=st.login_window_seconds)
    n = s.scalar(select(func.count()).select_from(LoginAttempt).where(LoginAttempt.key == key, LoginAttempt.at > since, LoginAttempt.success.is_(False))) or 0
    return n >= st.login_max_attempts


def record_attempt(s: Session, key: str, ok: bool) -> None:
    s.add(LoginAttempt(key=key, success=ok))


def authenticate(s: Session, username: str, password: str) -> User | None:
    u = s.scalars(select(User).where(User.username == username, User.active.is_(True))).first()
    if u is None:
        verify_password(_DUMMY, password)  # equalise timing
        return None
    return u if verify_password(u.password_hash, password) else None


def create_session(s: Session, user: User, ip: str) -> tuple[str, str]:
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(24)
    st = get_settings()
    s.add(AuthSession(id=hashlib.sha256(token.encode()).hexdigest(), user_id=user.id, csrf_token=csrf, ip=ip, expires_at=utcnow() + timedelta(hours=st.session_hours)))
    user.last_login_at = utcnow()
    return token, csrf


class Principal:
    def __init__(self, user: User, session: AuthSession):
        self.user, self.session = user, session

    @property
    def name(self) -> str:
        return self.user.username

    @property
    def role(self) -> str:
        return self.user.role


def current_principal(request: Request) -> Principal:
    """Uses its own short-lived session so long-lived streaming responses never hold a database transaction.
    The returned objects are detached: handlers must re-load them (by id) before mutating."""
    token = request.cookies.get(COOKIE)
    if not token:
        raise HTTPException(401, "not authenticated")
    with session_scope() as s:
        sess = s.get(AuthSession, hashlib.sha256(token.encode()).hexdigest())
        if sess is None or sess.expires_at < utcnow():
            raise HTTPException(401, "session expired")
        user = s.get(User, sess.user_id)
        if user is None or not user.active:
            raise HTTPException(401, "account disabled")
        s.expunge(sess)
        s.expunge(user)
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        hdr = request.headers.get("x-csrf-token", "")
        if not hdr or not secrets.compare_digest(hdr, sess.csrf_token):
            raise HTTPException(403, "CSRF token missing or invalid")
    if user.must_change_password and not request.url.path.endswith(("/auth/change-password", "/auth/me", "/auth/logout")):
        raise HTTPException(403, "password change required")
    return Principal(user, sess)


def require(role: str):  # noqa: ANN201
    need = ROLES[role]

    def dep(p: Annotated[Principal, Depends(current_principal)]) -> Principal:
        if ROLES[p.role] < need:
            raise HTTPException(403, f"requires role {role}")
        return p

    return dep


Viewer = Annotated[Principal, Depends(require("viewer"))]
Operator = Annotated[Principal, Depends(require("operator"))]
Admin = Annotated[Principal, Depends(require("admin"))]


def audit(s: Session, actor: str, action: str, target: str | None = None, detail: dict | None = None, ip: str | None = None) -> None:
    s.add(AuditLog(actor=actor, action=action, target=target, ip=ip, detail=detail, correlation_id=correlation_id.get()))
