from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...core.config import get_settings
from ...core.db import get_session
from ...models import AuthSession, User
from ...schemas.api import ChangePasswordIn, LoginIn, MeOut, UserCreate, UserOut, UserPatch
from ...security import auth

router = APIRouter(tags=["auth"])
DB = Annotated[Session, Depends(get_session)]


@router.post("/auth/login", response_model=MeOut)
def login(body: LoginIn, request: Request, response: Response, s: DB) -> MeOut:
    ip = auth.client_ip(request)
    keys = [f"ip:{ip}", f"user:{body.username.lower()}"]
    if any(auth.rate_limited(s, k) for k in keys):
        s.commit()
        raise HTTPException(429, "too many failed attempts; try again later")
    user = auth.authenticate(s, body.username, body.password)
    for k in keys:
        auth.record_attempt(s, k, user is not None)
    if user is None:
        auth.audit(s, body.username[:64], "auth.login_failed", ip=ip)
        s.commit()  # persist the failed attempt before returning the error
        raise HTTPException(401, "invalid credentials")
    token, csrf = auth.create_session(s, user, ip)
    auth.audit(s, user.username, "auth.login", ip=ip)
    st = get_settings()
    response.set_cookie(auth.COOKIE, token, httponly=True, samesite="strict", secure=st.cookie_secure, max_age=st.session_hours * 3600, path="/")
    return MeOut(user=UserOut.model_validate(user), csrf_token=csrf)


@router.post("/auth/logout", status_code=204)
def logout(request: Request, response: Response, s: DB, p: auth.Viewer) -> None:
    sess = s.get(AuthSession, p.session.id)
    if sess:
        s.delete(sess)
    auth.audit(s, p.name, "auth.logout", ip=auth.client_ip(request))
    response.delete_cookie(auth.COOKIE, path="/")


@router.get("/auth/me", response_model=MeOut)
def me(p: Annotated[auth.Principal, Depends(auth.current_principal)]) -> MeOut:
    return MeOut(user=UserOut.model_validate(p.user), csrf_token=p.session.csrf_token)


@router.post("/auth/change-password", status_code=204)
def change_password(body: ChangePasswordIn, request: Request, s: DB, p: Annotated[auth.Principal, Depends(auth.current_principal)]) -> None:
    if not auth.verify_password(p.user.password_hash, body.current_password):
        raise HTTPException(403, "current password is incorrect")
    auth.check_password_policy(body.new_password)
    user = s.get(User, p.user.id)
    assert user
    user.password_hash = auth.hash_password(body.new_password)
    user.must_change_password = False
    # revoke all other sessions
    for sess in s.scalars(select(AuthSession).where(AuthSession.user_id == p.user.id, AuthSession.id != p.session.id)):
        s.delete(sess)
    auth.audit(s, p.name, "auth.change_password", ip=auth.client_ip(request))


@router.get("/users", response_model=list[UserOut])
def list_users(s: DB, p: auth.Admin) -> list[User]:
    return list(s.scalars(select(User).order_by(User.username)))


@router.post("/users", response_model=UserOut, status_code=201)
def create_user(body: UserCreate, request: Request, s: DB, p: auth.Admin) -> User:
    if s.scalars(select(User).where(User.username == body.username)).first():
        raise HTTPException(409, "username exists")
    u = User(username=body.username, password_hash=auth.hash_password(body.password), role=body.role, must_change_password=True)
    s.add(u)
    auth.audit(s, p.name, "user.create", body.username, {"role": body.role}, auth.client_ip(request))
    s.flush()
    return u


@router.patch("/users/{user_id}", response_model=UserOut)
def patch_user(user_id: str, body: UserPatch, request: Request, s: DB, p: auth.Admin) -> User:
    u = s.get(User, user_id)
    if u is None:
        raise HTTPException(404, "user not found")
    if u.id == p.user.id and (body.active is False or (body.role and body.role != "admin")):
        raise HTTPException(409, "you cannot demote or disable yourself")
    if body.role:
        u.role = body.role
    if body.active is not None:
        u.active = body.active
        if not body.active:
            for sess in s.scalars(select(AuthSession).where(AuthSession.user_id == u.id)):
                s.delete(sess)
    if body.password:
        u.password_hash, u.must_change_password = auth.hash_password(body.password), True
    auth.audit(s, p.name, "user.update", u.username, body.model_dump(exclude={"password"}, exclude_none=True), auth.client_ip(request))
    return u
