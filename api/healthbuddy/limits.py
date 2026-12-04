"""Rate limits stored in the database, so they hold across serverless instances (in-process counters don't)."""

from __future__ import annotations

import time

from fastapi import HTTPException

# name -> (max events, window seconds)
RULES = {
    "login_fail_ip": (5, 15 * 60),      # failed sign-ins for one email from one IP
    "login_fail_email": (20, 15 * 60),  # failed sign-ins for one email from IPs that never signed in to it
    "login_fail_hard": (100, 15 * 60),  # failed sign-ins for one email from anywhere
    "login_ok": (1, 90 * 86400),        # marks an IP that signed in to an email before (not a limit)
    "signup_ip": (10, 60 * 60),
    "ai_text": (60, 60 * 60),           # Gemini meal reads per account
    "ai_photo": (20, 60 * 60),
    "ai_coach": (12, 60 * 60),
    "family_join": (10, 60 * 60),       # family-key guesses per account
    "product": (120, 60 * 60),
    "ai_price": (15, 60 * 60),          # live price searches (Gemini + Google Search) per account
    "basket": (60, 60 * 60),          # Open Food Facts lookups and searches per account
}


def count(conn, key: str, window: int) -> int:
    return conn.execute("SELECT COUNT(*) n FROM rate_events WHERE key = ? AND at > ?", (key, time.time() - window)).fetchone()["n"]


def over(conn, rule: str, key: str) -> bool:
    limit, window = RULES[rule]
    return count(conn, f"{rule}:{key}", window) >= limit


def hit(conn, rule: str, key: str) -> None:
    now = time.time()
    conn.execute("INSERT INTO rate_events (key, at) VALUES (?, ?)", (f"{rule}:{key}", now))
    if int(now) % 50 == 0:  # occasional cleanup instead of a cron job
        conn.execute("DELETE FROM rate_events WHERE at < ? AND key NOT LIKE 'login_ok:%'", (now - 24 * 3600,))


def clear(conn, rule: str, key: str) -> None:
    conn.execute("DELETE FROM rate_events WHERE key = ?", (f"{rule}:{key}",))


def take(conn, rule: str, key: str, message: str) -> None:
    """Count one event, or refuse with 429 when the limit is reached."""
    if over(conn, rule, key):
        raise HTTPException(429, message)
    hit(conn, rule, key)
