"""Passwords (argon2id), opaque session tokens stored as SHA-256, HTTP-only cookie or bearer token."""

from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from fastapi import Depends, HTTPException, Request, Response

from healthbuddy import limits
from healthbuddy.db import get_conn

COOKIE = "healthbuddy_session"
SESSION_DAYS = 30
_ph = PasswordHasher()
_DUMMY_HASH = _ph.hash("timing-equaliser")
# Failed sign-ins are counted in the database (limits.py) so the limits hold across serverless instances.
# Keying on (email, IP) means an attacker elsewhere can't lock a real user out of their own account. The client IP
# comes from X-Forwarded-For, which a client can rotate, so a looser per-email cap backs it up; IPs that signed in
# to the account before skip that cap, and a hard ceiling applies to everyone.
KNOWN_IP_DAYS = 90


def client_ip(request: Request) -> str:
    """On Vercel the platform's edge sets X-Forwarded-For itself (a client value is overwritten), so it is trusted
    there; elsewhere run uvicorn with --forwarded-allow-ips set to the one trusted proxy."""
    if os.environ.get("VERCEL"):
        fwd = request.headers.get("x-vercel-forwarded-for") or request.headers.get("x-forwarded-for") or ""
        if fwd.split(",")[0].strip():
            return fwd.split(",")[0].strip()
    return request.client.host if request.client else "-"


def hash_password(pw: str) -> str:
    return _ph.hash(pw)


def verify_password(pw_hash: str | None, pw: str) -> bool:
    try:
        return _ph.verify(pw_hash or _DUMMY_HASH, pw) and pw_hash is not None
    except (VerifyMismatchError, InvalidHashError):
        return False


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def throttled(conn, email: str, ip: str) -> bool:
    if limits.over(conn, "login_fail_ip", f"{email}|{ip}") or limits.over(conn, "login_fail_hard", email):
        return True
    known = limits.count(conn, f"login_ok:{email}|{ip}", KNOWN_IP_DAYS * 86400) > 0
    return not known and limits.over(conn, "login_fail_email", email)


def record_failure(conn, email: str, ip: str) -> None:
    limits.hit(conn, "login_fail_ip", f"{email}|{ip}")
    limits.hit(conn, "login_fail_hard", email)
    limits.hit(conn, "login_fail_email", email)


def clear_failures(conn, email: str, ip: str) -> None:
    """Called on a successful login: forget this IP's failures and remember it as one the owner uses."""
    limits.clear(conn, "login_fail_ip", f"{email}|{ip}")
    limits.clear(conn, "login_ok", f"{email}|{ip}")
    limits.hit(conn, "login_ok", f"{email}|{ip}")


def create_session(conn: sqlite3.Connection, user_id: int, kind: str = "web") -> str:
    token = secrets.token_urlsafe(32)
    expires = (datetime.now(timezone.utc) + timedelta(days=SESSION_DAYS)).isoformat()
    conn.execute("INSERT INTO sessions (token_hash, user_id, kind, expires_at) VALUES (?, ?, ?, ?)",
                 (_digest(token), user_id, kind, expires))
    return token


def set_cookie(response: Response, token: str) -> None:
    response.set_cookie(COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True, samesite="lax",
                        secure=os.environ.get("HEALTHBUDDY_COOKIE_INSECURE", "0") != "1", path="/")  # http dev only: HEALTHBUDDY_COOKIE_INSECURE=1


def end_session(conn: sqlite3.Connection, token: str | None) -> None:
    if token:
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_digest(token),))


def token_from(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.cookies.get(COOKIE)


def current_user(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> sqlite3.Row:
    token = token_from(request)
    if not token:
        raise HTTPException(401, "Sign in to continue.")
    row = conn.execute(
        "SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token_hash = ? AND s.expires_at > ?",
        (_digest(token), datetime.now(timezone.utc).isoformat()),
    ).fetchone()
    if row is None:
        raise HTTPException(401, "Your session expired. Sign in again.")
    return row
