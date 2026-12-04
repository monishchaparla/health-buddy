"""HTTP API. Run: uvicorn healthbuddy.api:app --reload --port 8000"""

from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from typing import Literal

import httpx
from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, Response, UploadFile
from pydantic import BaseModel, EmailStr, Field, model_validator

from healthbuddy import conditions as cond
from healthbuddy import auth, basket, coach, db, foods, gemini, limits, nutrition, off, parse, prices, suggest, tags
from healthbuddy.auth import current_user
from healthbuddy.db import get_conn


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # shortcut: Postgres schema runs on each cold start (CREATE ... IF NOT EXISTS, idempotent) because Vercel
    # hides the sensitive DATABASE_URL from local tools; move to a deploy step if cold starts get slow.
    if db.pg_url() or not os.environ.get("VERCEL"):
        db.init()
    yield


app = FastAPI(title="Health Buddy", lifespan=lifespan)

Lang = Literal["en", "te"]
Relation = Literal["self", "spouse", "child", "parent", "grandparent", "sibling", "other"]
Allergen = Literal["peanut", "tree_nut", "milk", "egg", "gluten", "soy", "fish", "shellfish", "sesame"]
Diet = Literal["any", "vegetarian", "eggetarian", "vegan", "jain"]
Condition = Literal["diabetes", "high_bp", "high_cholesterol", "anaemia", "pcos", "fatty_liver", "thyroid", "kidney"]
HEALTH_UNITS = {"steps": "count", "sleep": "min", "active_kcal": "kcal", "heart_rate": "bpm"}


# ---------- models ----------

class SignupIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    name: str = Field(min_length=1, max_length=60)
    lang: Lang = "en"
    consent: bool


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class MemberIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    relation: Relation = "other"
    sex: Literal["male", "female"] | None = None
    dob: date | None = None
    height_cm: float | None = Field(default=None, ge=40, le=250)
    weight_kg: float | None = Field(default=None, ge=2, le=300)
    activity: Literal["sedentary", "light", "moderate", "active"] = "sedentary"
    goal: Literal["maintain", "lose", "gain"] = "maintain"
    pregnant: bool = False
    parental_consent: bool = False
    allergies: list[Allergen] = Field(default_factory=list, max_length=9)
    diet: Diet = "any"
    conditions: list[Condition] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def check(self):
        if self.dob and self.dob > date.today():
            raise ValueError("Date of birth can't be in the future.")
        if self.pregnant and self.sex == "male":
            raise ValueError("Pregnancy can only be set for a female member.")
        return self


class LangIn(BaseModel):
    lang: Lang


class ParseTextIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)


class MealItemIn(BaseModel):
    food_id: str | None = Field(default=None, max_length=40)
    barcode: str | None = Field(default=None, max_length=14)
    quantity: float = Field(gt=0, le=50)
    unit: str = Field(default="", max_length=20)
    grams: float | None = Field(default=None, gt=0, le=3000)

    @model_validator(mode="after")
    def one_source(self):
        if bool(self.food_id) == bool(self.barcode):
            raise ValueError("Give either food_id or barcode.")
        return self


class MealIn(BaseModel):
    member_id: int
    eaten_on: date
    slot: Literal["breakfast", "lunch", "snack", "dinner"]
    source: Literal["text", "photo", "barcode", "search"]
    raw_text: str | None = Field(default=None, max_length=500)
    items: list[MealItemIn] = Field(min_length=1, max_length=20)


class HealthRecordIn(BaseModel):
    id: str = Field(min_length=1, max_length=128)
    type: Literal["steps", "sleep", "active_kcal", "heart_rate"]
    start: datetime
    end: datetime
    value: float = Field(ge=0, le=200_000)
    unit: str

    @model_validator(mode="after")
    def check(self):
        if self.unit != HEALTH_UNITS[self.type]:
            raise ValueError(f"{self.type} must use unit {HEALTH_UNITS[self.type]}")
        if self.start.tzinfo is None or self.end.tzinfo is None:
            raise ValueError("timestamps need a UTC offset")
        if self.end < self.start:
            raise ValueError("end is before start")
        return self


class SyncIn(BaseModel):
    member_id: int
    source: str = Field(default="health_connect", max_length=40)
    records: list[HealthRecordIn] = Field(max_length=1000)


class WeightIn(BaseModel):
    on: date
    weight_kg: float = Field(ge=2, le=300)

    @model_validator(mode="after")
    def check(self):
        if self.on > date.today():
            raise ValueError("The date can't be in the future.")
        return self


class WaterIn(BaseModel):
    on: date
    glasses: int = Field(ge=0, le=30)


class JoinIn(BaseModel):
    key: str = Field(min_length=6, max_length=20)


class BasketIn(BaseModel):
    member_ids: list[int] = Field(default_factory=list, max_length=12)
    extra_people: int = Field(default=0, ge=0, le=12)
    days: Literal[7, 30] = 7
    budget: int = Field(ge=100, le=200_000)
    pincode: str | None = Field(default=None, pattern=r"^[1-9][0-9]{5}$")

    @model_validator(mode="after")
    def someone(self):
        if not self.member_ids and not self.extra_people:
            raise ValueError("Choose family members or a number of people.")
        return self


class PricesIn(BaseModel):
    item: str = Field(min_length=2, max_length=80)
    pack: str = Field(default="", max_length=30)
    pincode: str | None = Field(default=None, pattern=r"^[1-9][0-9]{5}$")


class DeleteMeIn(BaseModel):
    password: str = Field(min_length=1, max_length=128)


# ---------- helpers ----------

def family_ids(conn: sqlite3.Connection, user: sqlite3.Row) -> list[int]:
    """This account plus every account linked to it (approved either way): their members are shared both ways."""
    rows = conn.execute("""SELECT CASE WHEN owner_id = ? THEN member_id ELSE owner_id END uid FROM family_links
                           WHERE status = 'active' AND (owner_id = ? OR member_id = ?)""",
                        (user["id"], user["id"], user["id"])).fetchall()
    return [user["id"], *sorted({r["uid"] for r in rows})]


def member_row(conn: sqlite3.Connection, user: sqlite3.Row, member_id: int, own: bool = False) -> dict:
    """A member this account may see and log for. own=True: only members this account created (edit, remove)."""
    row = conn.execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()
    allowed = [user["id"]] if own else family_ids(conn, user)
    if row is None or row["user_id"] not in allowed:
        raise HTTPException(404, "No such family member.")
    return dict(row)


def member_out(m: dict, on: date) -> dict:
    out = {k: m[k] for k in ("id", "name", "relation", "is_self", "sex", "dob", "height_cm", "weight_kg",
                             "activity", "goal", "pregnant")}
    out["is_self"], out["pregnant"] = bool(m["is_self"]), bool(m["pregnant"])
    out["is_minor"] = bool(m["dob"]) and nutrition.age_on(date.fromisoformat(m["dob"]), on) < 18
    out["targets"] = nutrition.targets(m, on)
    out["allergies"], out["diet"] = tags.parse_list(m.get("allergies")), m.get("diet") or "any"
    out["bmi"] = nutrition.bmi(m, on)
    out["conditions"] = cond.parse_list(m.get("conditions"))
    out["water_target"] = cond.water_glasses(m, out["is_minor"], out["conditions"])
    if "kidney" in out["conditions"]:
        out["targets"] = {**out["targets"], "protein_g": None, "notes": [*out["targets"]["notes"], "kidney_doctor"]}
    out["owner_id"] = m["user_id"]
    return out


def food_out(f: dict, member: dict | None = None) -> dict:
    """Food summary with allergen/diet tags, plus what clashes with this member's allergies and diet."""
    out = parse.summary(f)
    out["tags"] = tags.tag(f)
    if member is not None:
        out["conflicts"] = tags.conflicts(out["tags"], tags.parse_list(member.get("allergies")), member.get("diet") or "any")
    return out


def new_family_key() -> str:
    alphabet = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I/L: read aloud and typed on phones
    raw = "".join(secrets.choice(alphabet) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


def user_out(u: sqlite3.Row) -> dict:
    return {"id": u["id"], "email": u["email"], "name": u["name"], "lang": u["lang"]}


def day_totals(conn: sqlite3.Connection, member_id: int, on: str) -> dict:
    r = conn.execute(
        """SELECT COALESCE(SUM(kcal),0) kcal, COALESCE(SUM(protein),0) protein, COALESCE(SUM(carbs),0) carbs,
                  COALESCE(SUM(fat),0) fat, COALESCE(SUM(fibre),0) fibre
           FROM meals m JOIN meal_items i ON i.meal_id = m.id WHERE m.member_id = ? AND m.eaten_on = ?""",
        (member_id, on)).fetchone()
    return {k: round(r[k], 1) for k in nutrition.KEYS}


def day_health(conn: sqlite3.Connection, member_id: int, on: str) -> dict:
    rows = conn.execute(
        """SELECT type, SUM(value) total, AVG(value) avg, MIN(value) lo, MAX(value) hi, MAX(CASE WHEN source = 'seed' THEN 1 ELSE 0 END) sample
           FROM health_records WHERE member_id = ?
             AND substr(CASE WHEN type = 'sleep' THEN end_time ELSE start_time END, 1, 10) = ?
           GROUP BY type""", (member_id, on)).fetchall()
    h = {r["type"]: r for r in rows}
    return {
        "steps": round(h["steps"]["total"]) if "steps" in h else None,
        "sleep_min": round(h["sleep"]["total"]) if "sleep" in h else None,
        "active_kcal": round(h["active_kcal"]["total"]) if "active_kcal" in h else None,
        "heart_rate": {"avg": round(h["heart_rate"]["avg"]), "min": round(h["heart_rate"]["lo"]),
                       "max": round(h["heart_rate"]["hi"])} if "heart_rate" in h else None,
        "sample": any(r["sample"] for r in rows),
    }


def food_for(conn: sqlite3.Connection, item: MealItemIn) -> dict:
    if item.barcode:
        if not off.valid(item.barcode):
            raise HTTPException(422, "Barcode must be 8 to 14 digits.")
        try:
            return off.lookup(conn, item.barcode)
        except off.NotFound as exc:
            raise HTTPException(404, str(exc)) from exc
    f = foods.get(item.food_id)
    if f is None:
        raise HTTPException(422, f"Unknown food {item.food_id}.")
    return f


# ---------- auth ----------

@app.get("/health")
def health(conn: sqlite3.Connection = Depends(get_conn)):
    t = time.perf_counter()
    conn.execute("SELECT 1").fetchone()
    return {"ok": True, "ai": gemini.enabled(), "db_ms": round((time.perf_counter() - t) * 1000),
            "region": os.environ.get("VERCEL_REGION", "local")}


@app.post("/auth/signup", status_code=201)
def signup(body: SignupIn, request: Request, response: Response, conn: sqlite3.Connection = Depends(get_conn)):
    limits.take(conn, "signup_ip", auth.client_ip(request), "Too many new accounts from this network. Try again in an hour.")
    if not body.consent:
        raise HTTPException(422, "Agree to the health data notice to create an account.")
    email = body.email.lower()
    if conn.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
        raise HTTPException(409, "An account with this email already exists. Sign in instead.")
    now = datetime.now(timezone.utc).isoformat()
    try:
        uid = conn.execute("INSERT INTO users (email, pw_hash, name, lang, consent_at, family_key) VALUES (?, ?, ?, ?, ?, ?) RETURNING id",
                           (email, auth.hash_password(body.password), body.name.strip(), body.lang, now, new_family_key())).fetchone()["id"]
    except db.IntegrityError as exc:  # two sign-ups for the same email at once
        raise HTTPException(409, "An account with this email already exists. Sign in instead.") from exc
    conn.execute("INSERT INTO members (user_id, name, relation, is_self) VALUES (?, ?, 'self', 1)",
                 (uid, body.name.strip()))
    auth.set_cookie(response, auth.create_session(conn, uid))
    return user_out(conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone())


def _check_login(conn: sqlite3.Connection, body: LoginIn, request: Request) -> sqlite3.Row:
    email = body.email.lower()
    ip = auth.client_ip(request)
    if auth.throttled(conn, email, ip):
        raise HTTPException(429, "Too many failed attempts. Wait 15 minutes and try again.")
    user = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
    if not auth.verify_password(user["pw_hash"] if user else None, body.password):
        auth.record_failure(conn, email, ip)
        conn.commit()  # keep the failure count: the error response skips the request's normal commit
        raise HTTPException(401, "Email or password is wrong.")
    auth.clear_failures(conn, email, ip)
    return user


@app.post("/auth/login")
def login(body: LoginIn, request: Request, response: Response, conn: sqlite3.Connection = Depends(get_conn)):
    user = _check_login(conn, body, request)
    auth.set_cookie(response, auth.create_session(conn, user["id"]))
    return user_out(user)


@app.post("/auth/token")
def app_token(body: LoginIn, request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    """Bearer token for the Android companion, which can't share the browser's cookie."""
    user = _check_login(conn, body, request)
    return {"token": auth.create_session(conn, user["id"], kind="app"), "user": user_out(user)}


@app.post("/auth/logout")
def logout(request: Request, response: Response, conn: sqlite3.Connection = Depends(get_conn)):
    auth.end_session(conn, auth.token_from(request))
    response.delete_cookie(auth.COOKIE, path="/")
    return {"ok": True}


@app.get("/auth/me")
def me(user=Depends(current_user)):
    return user_out(user)


@app.put("/auth/lang")
def set_lang(body: LangIn, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    conn.execute("UPDATE users SET lang = ? WHERE id = ?", (body.lang, user["id"]))
    return {"lang": body.lang}


# ---------- family ----------

@app.get("/members")
def list_members(user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    ids = family_ids(conn, user)
    rows = conn.execute(f"""SELECT m.*, u.name owner_name FROM members m JOIN users u ON u.id = m.user_id
                            WHERE m.user_id IN ({','.join('?' * len(ids))})
                            ORDER BY m.user_id <> ?, m.is_self DESC, m.id""", (*ids, user["id"])).fetchall()
    return [{**member_out(dict(r), date.today()), "owner_name": r["owner_name"], "shared": r["user_id"] != user["id"]}
            for r in rows]


def _member_values(body: MemberIn, existing: dict | None) -> dict:
    minor = body.dob is not None and nutrition.age_on(body.dob, date.today()) < 18
    consent_at = existing.get("parental_consent_at") if existing else None
    if minor:
        if not body.parental_consent and not consent_at:
            raise HTTPException(422, "Confirm you are this child's parent or guardian and consent to storing their data.")
        consent_at = consent_at or datetime.now(timezone.utc).isoformat()
    if minor and body.pregnant:
        raise HTTPException(422, "Pregnancy can't be set on a child's profile.")
    return {"name": body.name.strip(), "relation": body.relation, "sex": body.sex,
            "dob": body.dob.isoformat() if body.dob else None, "height_cm": body.height_cm, "weight_kg": body.weight_kg,
            "activity": body.activity, "goal": "maintain" if minor else body.goal, "pregnant": int(body.pregnant),
            "parental_consent_at": consent_at, "allergies": ",".join(sorted(set(body.allergies))) or None, "diet": body.diet,
            "conditions": ",".join(sorted(set(body.conditions))) or None}


@app.post("/members", status_code=201)
def add_member(body: MemberIn, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    if body.relation == "self":
        raise HTTPException(422, "Your own profile already exists. Edit it instead.")
    if conn.execute("SELECT COUNT(*) n FROM members WHERE user_id = ?", (user["id"],)).fetchone()["n"] >= 12:
        raise HTTPException(422, "A family can have up to 12 members.")
    v = _member_values(body, None)
    mid = conn.execute(f"INSERT INTO members (user_id, {', '.join(v)}) VALUES (?, {', '.join('?' * len(v))}) RETURNING id",
                       (user["id"], *v.values())).fetchone()["id"]
    if body.weight_kg:
        _record_weight(conn, mid, date.today(), body.weight_kg)
    return member_out(member_row(conn, user, mid), date.today())


@app.put("/members/{member_id}")
def update_member(member_id: int, body: MemberIn, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    existing = member_row(conn, user, member_id, own=True)
    v = _member_values(body, existing)
    if existing["is_self"]:
        v["relation"] = "self"
    elif body.relation == "self":
        raise HTTPException(422, "Only your own profile can be 'self'.")
    conn.execute(f"UPDATE members SET {', '.join(f'{k} = ?' for k in v)} WHERE id = ?", (*v.values(), member_id))
    if body.weight_kg and body.weight_kg != existing["weight_kg"]:
        _record_weight(conn, member_id, date.today(), body.weight_kg)
    return member_out(member_row(conn, user, member_id), date.today())


@app.delete("/members/{member_id}")
def delete_member(member_id: int, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    m = member_row(conn, user, member_id, own=True)
    if m["is_self"]:
        raise HTTPException(422, "You can't remove your own profile. Delete your account instead.")
    conn.execute("DELETE FROM members WHERE id = ?", (member_id,))
    return {"ok": True}


# ---------- food and meal logging ----------

@app.get("/foods/search")
def search_foods(q: str = "", member_id: int | None = None, user=Depends(current_user),
                 conn: sqlite3.Connection = Depends(get_conn)):
    m = member_row(conn, user, member_id) if member_id else None
    return [food_out(f, m) for f in foods.search(q[:60], limit=20)]


@app.get("/foods/item/{food_id}")
def food_item(food_id: str, member_id: int | None = None, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    f = foods.get(food_id[:40])
    if f is None:
        raise HTTPException(404, "No such food.")
    return food_out(f, member_row(conn, user, member_id) if member_id else None)


@app.get("/foods/barcode/{code}")
def barcode(code: str, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    if not off.valid(code):
        raise HTTPException(422, "Barcode must be 8 to 14 digits.")
    limits.take(conn, "product", str(user["id"]), "Too many product lookups. Try again in a while.")
    try:
        return food_out(off.lookup(conn, code))
    except off.NotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Couldn't reach Open Food Facts. Check the connection or search for the food instead.") from exc


@app.post("/meals/parse-text")
def parse_text(body: ParseTextIn, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    if limits.over(conn, "ai_text", str(user["id"])):
        return {"engine": "rules", "model": None, "notice": "ai_limit", "items": parse.parse_rules(body.text)}
    out = parse.parse_text(body.text)
    if out["engine"] == "gemini":
        limits.hit(conn, "ai_text", str(user["id"]))
    return out


@app.post("/meals/parse-photo")
def parse_photo(photo: UploadFile = File(...), user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    if photo.content_type not in ("image/jpeg", "image/png", "image/webp", "image/heic"):
        raise HTTPException(415, "Use a JPEG, PNG, WebP or HEIC photo.")
    data = photo.file.read(8 * 1024 * 1024 + 1)
    if len(data) > 8 * 1024 * 1024:
        raise HTTPException(413, "Photo is larger than 8 MB.")
    limits.take(conn, "ai_photo", str(user["id"]), "You've read a lot of photos this hour. Type the meal or try again later.")
    try:
        items, model = parse.parse_photo_ai(data, photo.content_type)
    except gemini.RateLimited as exc:
        raise HTTPException(503, "Photo reading is busy right now. Try again in a minute, or type the meal.") from exc
    except gemini.AIUnavailable as exc:
        raise HTTPException(503, "Photo reading isn't available. Type the meal or search for it instead.") from exc
    return {"engine": "gemini", "model": model, "items": items}


@app.post("/meals", status_code=201)
def save_meal(body: MealIn, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    member_row(conn, user, body.member_id)
    rows = []
    for it in body.items:  # nutrients are recomputed here from the database; client numbers are never trusted
        f = food_for(conn, it)
        grams = it.grams or nutrition.grams_for(f, it.quantity, it.unit)
        rows.append((f, it, grams, nutrition.nutrients(f["per100"], grams)))
    meal_id = conn.execute("INSERT INTO meals (member_id, eaten_on, slot, source, raw_text, logged_by) VALUES (?, ?, ?, ?, ?, ?) RETURNING id",
                           (body.member_id, body.eaten_on.isoformat(), body.slot, body.source, body.raw_text, user["id"])).fetchone()["id"]
    for f, it, grams, n in rows:
        conn.execute(
            """INSERT INTO meal_items (meal_id, food_id, name, quantity, unit, grams, kcal, protein, carbs, fat, fibre,
                                       source, approx_of, note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (meal_id, f["id"], f["name"], it.quantity, it.unit or f["unit"], grams, *(n[k] for k in nutrition.KEYS),
             f["source"], f.get("approx_of"), f.get("note")))
    return {"id": meal_id, "totals": nutrition.add([r[3] for r in rows])}


@app.delete("/meals/{meal_id}")
def delete_meal(meal_id: int, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    ids = family_ids(conn, user)
    row = conn.execute(f"SELECT m.id FROM meals m JOIN members b ON b.id = m.member_id WHERE m.id = ? AND b.user_id IN ({','.join('?' * len(ids))})",
                       (meal_id, *ids)).fetchone()
    if row is None:
        raise HTTPException(404, "No such meal.")
    conn.execute("DELETE FROM meals WHERE id = ?", (meal_id,))
    return {"ok": True}


# ---------- dashboard ----------

@app.get("/members/{member_id}/day")
def member_day(member_id: int, on: date | None = None, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    on = on or date.today()
    m = member_row(conn, user, member_id)
    meals = []
    allergies, diet = tags.parse_list(m.get("allergies")), m.get("diet") or "any"
    rows = conn.execute("""SELECT ml.*, u.name logged_by_name FROM meals ml LEFT JOIN users u ON u.id = ml.logged_by
                           WHERE ml.member_id = ? AND ml.eaten_on = ? ORDER BY ml.id""", (member_id, on.isoformat())).fetchall()
    for meal in rows:
        items = [dict(i) for i in conn.execute("SELECT * FROM meal_items WHERE meal_id = ? ORDER BY id", (meal["id"],))]
        for i in items:
            f = foods.get(i["food_id"])
            i["conflicts"] = tags.conflicts(tags.tag(f), allergies, diet) if f else []
        meals.append({"id": meal["id"], "slot": meal["slot"], "source": meal["source"], "raw_text": meal["raw_text"],
                      "items": items, "totals": nutrition.add(items),
                      "logged_by": meal["logged_by_name"] if meal["logged_by"] not in (None, user["id"]) else None})
    water = conn.execute("SELECT glasses FROM water WHERE member_id = ? AND on_date = ?", (member_id, on.isoformat())).fetchone()
    return {"date": on.isoformat(), "member": member_out(m, on), "totals": day_totals(conn, member_id, on.isoformat()),
            "meals": meals, "health": day_health(conn, member_id, on.isoformat()), "water": water["glasses"] if water else 0}


@app.get("/members/{member_id}/week")
def member_week(member_id: int, end: date | None = None, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    """Calories per day for the 7 days ending on `end`, for the week strip."""
    end = end or date.today()
    m = member_row(conn, user, member_id)
    start = end - timedelta(days=6)
    rows = conn.execute("""SELECT ml.eaten_on d, SUM(i.kcal) kcal FROM meals ml JOIN meal_items i ON i.meal_id = ml.id
                           WHERE ml.member_id = ? AND ml.eaten_on BETWEEN ? AND ? GROUP BY ml.eaten_on""",
                        (member_id, start.isoformat(), end.isoformat())).fetchall()
    by_day = {r["d"]: round(r["kcal"]) for r in rows}
    days = [(start + timedelta(days=i)).isoformat() for i in range(7)]
    return {"target": nutrition.targets(m, end)["kcal"], "days": [{"date": d, "kcal": by_day.get(d, 0)} for d in days]}


@app.get("/family/overview")
def family_overview(on: date | None = None, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    on = on or date.today()
    out = []
    ids = family_ids(conn, user)
    for r in conn.execute(f"SELECT * FROM members WHERE user_id IN ({','.join('?' * len(ids))}) ORDER BY user_id <> ?, is_self DESC, id",
                          (*ids, user["id"])):
        m = dict(r)
        out.append({"member": member_out(m, on), "totals": day_totals(conn, m["id"], on.isoformat()),
                    "health": day_health(conn, m["id"], on.isoformat())})
    return {"date": on.isoformat(), "members": out}


@app.get("/members/{member_id}/coach")
def member_coach(member_id: int, on: date | None = None, refresh: bool = False, user=Depends(current_user),
                 conn: sqlite3.Connection = Depends(get_conn)):
    key = str(user["id"])
    out = coach.coach(conn, member_row(conn, user, member_id), on or date.today(), user["lang"], refresh,
                      allow_ai=not limits.over(conn, "ai_coach", key))
    if out.pop("ai_called", False):
        limits.hit(conn, "ai_coach", key)
    return out


# ---------- Health Connect sync (Android companion) ----------

def upsert_health(conn: sqlite3.Connection, user_id: int, body: SyncIn) -> dict:
    inserted = updated = unchanged = 0
    for r in body.records:
        row = (r.type, r.start.isoformat(), r.end.isoformat(), r.value, r.unit)
        old = conn.execute("SELECT member_id, type, start_time, end_time, value, unit FROM health_records WHERE user_id = ? AND record_id = ?",
                           (user_id, r.id)).fetchone()
        if old is None:
            conn.execute("""INSERT INTO health_records (user_id, member_id, record_id, type, start_time, end_time, value, unit, source)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""", (user_id, body.member_id, r.id, *row, body.source))
            inserted += 1
        elif tuple(old[k] for k in old.keys()) == (body.member_id, *row):
            unchanged += 1
        else:
            conn.execute("""UPDATE health_records SET member_id = ?, type = ?, start_time = ?, end_time = ?, value = ?, unit = ?,
                            source = ?, updated_at = ? WHERE user_id = ? AND record_id = ?""",
                         (body.member_id, *row, body.source, datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), user_id, r.id))
            updated += 1
    return {"inserted": inserted, "updated": updated, "unchanged": unchanged}


@app.post("/sync/health-connect")
def sync_health(body: SyncIn, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    member_row(conn, user, body.member_id, own=True)
    return upsert_health(conn, user["id"], body)


# ---------- weight, BMI and what to eat next ----------

def _record_weight(conn: sqlite3.Connection, member_id: int, on: date, kg: float) -> None:
    conn.execute("""INSERT INTO weights (member_id, on_date, weight_kg) VALUES (?, ?, ?)
                    ON CONFLICT (member_id, on_date) DO UPDATE SET weight_kg = excluded.weight_kg""",
                 (member_id, on.isoformat(), kg))


@app.get("/members/{member_id}/weights")
def list_weights(member_id: int, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    member_row(conn, user, member_id)
    rows = conn.execute("SELECT on_date, weight_kg FROM weights WHERE member_id = ? ORDER BY on_date DESC LIMIT 120",
                        (member_id,)).fetchall()
    return [{"on": r["on_date"], "weight_kg": r["weight_kg"]} for r in reversed(rows)]


@app.post("/members/{member_id}/weights", status_code=201)
def add_weight(member_id: int, body: WeightIn, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    member_row(conn, user, member_id)
    _record_weight(conn, member_id, body.on, body.weight_kg)
    latest = conn.execute("SELECT weight_kg FROM weights WHERE member_id = ? ORDER BY on_date DESC LIMIT 1", (member_id,)).fetchone()
    conn.execute("UPDATE members SET weight_kg = ? WHERE id = ?", (latest["weight_kg"], member_id))  # targets use the latest
    return member_out(member_row(conn, user, member_id), date.today())


@app.delete("/members/{member_id}/weights/{on}")
def delete_weight(member_id: int, on: date, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    member_row(conn, user, member_id)
    conn.execute("DELETE FROM weights WHERE member_id = ? AND on_date = ?", (member_id, on.isoformat()))
    return {"ok": True}


@app.put("/members/{member_id}/water")
def set_water(member_id: int, body: WaterIn, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    member_row(conn, user, member_id)
    conn.execute("""INSERT INTO water (member_id, on_date, glasses) VALUES (?, ?, ?)
                    ON CONFLICT (member_id, on_date) DO UPDATE SET glasses = excluded.glasses""",
                 (member_id, body.on.isoformat(), body.glasses))
    return {"glasses": body.glasses}


@app.get("/members/{member_id}/treats")
def treats(member_id: int, craving: Literal["sweet", "savoury", "drink"] = "sweet", on: date | None = None,
           user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    on = on or date.today()
    m = member_row(conn, user, member_id)
    return suggest.treats(m, nutrition.targets(m, on), day_totals(conn, member_id, on.isoformat()), craving)


@app.get("/members/{member_id}/suggest")
def what_next(member_id: int, on: date | None = None, hour: int = Query(default=12, ge=0, le=23),
              user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    on = on or date.today()
    m = member_row(conn, user, member_id)
    eaten = {r["slot"] for r in conn.execute("SELECT DISTINCT slot FROM meals WHERE member_id = ? AND eaten_on = ?",
                                             (member_id, on.isoformat()))}
    return suggest.suggest(m, nutrition.targets(m, on), day_totals(conn, member_id, on.isoformat()),
                           suggest.next_slot(eaten, hour))


# ---------- linking family accounts with a family key ----------

def _key_of(conn: sqlite3.Connection, user: sqlite3.Row) -> str:
    if user["family_key"]:
        return user["family_key"]
    key = new_family_key()
    conn.execute("UPDATE users SET family_key = ? WHERE id = ?", (key, user["id"]))
    return key


@app.get("/family/links")
def family_links(user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    rows = conn.execute("""SELECT l.id, l.status, l.created_at, l.owner_id, l.member_id,
                                  o.name owner_name, m.name member_name
                           FROM family_links l JOIN users o ON o.id = l.owner_id JOIN users m ON m.id = l.member_id
                           WHERE l.owner_id = ? OR l.member_id = ? ORDER BY l.id""", (user["id"], user["id"])).fetchall()
    out = {"key": _key_of(conn, user), "incoming": [], "outgoing": [], "linked": []}
    for r in rows:
        mine = r["owner_id"] == user["id"]
        other = r["member_name"] if mine else r["owner_name"]
        entry = {"id": r["id"], "name": other, "since": r["created_at"]}
        if r["status"] == "active":
            out["linked"].append(entry)
        else:
            out["incoming" if mine else "outgoing"].append(entry)
    return out


@app.post("/family/key/rotate")
def rotate_key(user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    key = new_family_key()
    conn.execute("UPDATE users SET family_key = ? WHERE id = ?", (key, user["id"]))
    conn.execute("DELETE FROM family_links WHERE owner_id = ? AND status = 'pending'", (user["id"],))
    return {"key": key}


@app.post("/family/join", status_code=201)
def join_family(body: JoinIn, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    limits.take(conn, "family_join", str(user["id"]), "Too many family keys tried. Try again in an hour.")
    key = re.sub(r"[^A-Z0-9]", "", body.key.upper())
    key = f"{key[:4]}-{key[4:]}"
    owner = conn.execute("SELECT id, name FROM users WHERE family_key = ?", (key,)).fetchone()
    if owner is None:
        conn.commit()  # keep the attempt counted
        raise HTTPException(404, "No family has this key. Check it with the person who shared it.")
    if owner["id"] == user["id"]:
        raise HTTPException(422, "That's your own family key. Share it with someone else to link.")
    existing = conn.execute("""SELECT status FROM family_links WHERE (owner_id = ? AND member_id = ?)
                               OR (owner_id = ? AND member_id = ?)""", (owner["id"], user["id"], user["id"], owner["id"])).fetchone()
    if existing:
        raise HTTPException(409, "You're already linked with this family, or a request is waiting." if existing["status"] == "active"
                            else "A request to link with this family is already waiting for approval.")
    conn.execute("INSERT INTO family_links (owner_id, member_id) VALUES (?, ?)", (owner["id"], user["id"]))
    return {"status": "pending", "name": owner["name"]}


@app.post("/family/links/{link_id}/approve")
def approve_link(link_id: int, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    row = conn.execute("SELECT * FROM family_links WHERE id = ? AND owner_id = ? AND status = 'pending'",
                       (link_id, user["id"])).fetchone()
    if row is None:
        raise HTTPException(404, "No such request.")
    conn.execute("UPDATE family_links SET status = 'active' WHERE id = ?", (link_id,))
    return {"ok": True}


@app.delete("/family/links/{link_id}")
def remove_link(link_id: int, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    """Either side can unlink, decline or cancel at any time."""
    n = conn.execute("DELETE FROM family_links WHERE id = ? AND (owner_id = ? OR member_id = ?) RETURNING id",
                     (link_id, user["id"], user["id"])).fetchall()
    if not n:
        raise HTTPException(404, "No such link.")
    return {"ok": True}


# ---------- packaged food: analyse a product ----------

@app.get("/products/search")
def product_search(q: str, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    q = q.strip()[:80]
    if len(q) < 2:
        return []
    limits.take(conn, "product", str(user["id"]), "Too many product lookups. Try again in a while.")
    try:
        return off.search(q)
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Couldn't reach Open Food Facts. Try again, or scan the barcode.") from exc


@app.get("/products/{code}")
def product(code: str, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    """Rating, ingredients, additives and allergens of a packaged food, and who in the family it suits."""
    if not off.valid(code):
        raise HTTPException(422, "Barcode must be 8 to 14 digits.")
    limits.take(conn, "product", str(user["id"]), "Too many product lookups. Try again in a while.")
    try:
        food = off.lookup(conn, code)
    except off.NotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Couldn't reach Open Food Facts. Try again in a moment.") from exc
    out = food_out(food)
    out["product"] = food.get("product")
    ids = family_ids(conn, user)
    members = conn.execute(f"SELECT * FROM members WHERE user_id IN ({','.join('?' * len(ids))}) ORDER BY user_id <> ?, is_self DESC, id",
                           (*ids, user["id"])).fetchall()
    traces = set((food.get("product") or {}).get("traces") or [])
    levels = ((food.get("product") or {}).get("rating") or {}).get("levels") or {}
    out["family"] = [{"id": m["id"], "name": m["name"],
                      "warnings": cond.product_warnings(levels, cond.parse_list(m["conditions"])),
                      "conflicts": tags.conflicts(out["tags"], tags.parse_list(m["allergies"]), m["diet"] or "any"),
                      "may_contain": sorted(traces & set(tags.parse_list(m["allergies"]))),
                      "unknown_diet": out["tags"]["kind"] == "unknown" and (m["diet"] or "any") != "any"}
                     for m in members]
    return out


# ---------- groceries for a budget ----------

@app.post("/basket/plan")
def basket_plan(body: BasketIn, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    limits.take(conn, "basket", str(user["id"]), "Too many plans this hour. Try again in a while.")
    members = [member_out(member_row(conn, user, mid), date.today()) for mid in dict.fromkeys(body.member_ids)]
    out = basket.plan(members, body.extra_people, body.days, body.budget)
    out["area"] = prices.pincode_area(conn, body.pincode) if body.pincode else None
    return out


@app.get("/pincode/{pincode}")
def pincode(pincode: str, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    area = prices.pincode_area(conn, pincode)
    if area is None:
        raise HTTPException(404, "We couldn't find this pincode. Check the 6 digits.")
    return area


@app.post("/prices")
def where_to_buy(body: PricesIn, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    """Store links always; live prices from a web search when AI is on and the hourly limit allows."""
    area = prices.pincode_area(conn, body.pincode) if body.pincode else None
    query = f"{body.item} {body.pack}".strip()
    out = {"item": body.item, "area": area, "stores": prices.store_links(query),
           "nearby": prices.maps_link(body.item, body.pincode), "live": None, "notice": None}
    if not gemini.enabled():
        out["notice"] = "ai_unavailable"
    elif limits.over(conn, "ai_price", str(user["id"])):
        out["notice"] = "ai_limit"
    else:
        try:
            out["live"] = prices.live_offers(conn, body.item, body.pack, area)
            if not out["live"]["cached"]:
                limits.hit(conn, "ai_price", str(user["id"]))
        except gemini.RateLimited:
            out["notice"] = "ai_rate_limited"
        except gemini.AIUnavailable:
            out["notice"] = "ai_unavailable"
    return out


# ---------- privacy (DPDP Act 2023) ----------

@app.get("/me/export")
def export(user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    uid = user["id"]
    rows = lambda sql: [dict(r) for r in conn.execute(sql, (uid,))]  # noqa: E731
    data = {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "account": {k: user[k] for k in ("email", "name", "lang", "consent_at", "created_at")},
        "members": rows("SELECT * FROM members WHERE user_id = ?"),
        "meals": rows("SELECT m.* FROM meals m JOIN members b ON b.id = m.member_id WHERE b.user_id = ?"),
        "meal_items": rows("""SELECT i.* FROM meal_items i JOIN meals m ON m.id = i.meal_id
                              JOIN members b ON b.id = m.member_id WHERE b.user_id = ?"""),
        "health_records": rows("SELECT * FROM health_records WHERE user_id = ?"),
        "weights": rows("SELECT w.* FROM weights w JOIN members b ON b.id = w.member_id WHERE b.user_id = ?"),
        "family_links": [dict(r) for r in conn.execute(
            "SELECT owner_id, member_id, status, created_at FROM family_links WHERE owner_id = ? OR member_id = ?", (uid, uid))],
    }
    return Response(json.dumps(data, ensure_ascii=False, indent=2), media_type="application/json",
                    headers={"Content-Disposition": 'attachment; filename="health-buddy-export.json"'})


@app.delete("/me")
def delete_me(body: DeleteMeIn, response: Response, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_conn)):
    if not auth.verify_password(user["pw_hash"], body.password):
        raise HTTPException(401, "Password is wrong. Your account was not deleted.")
    conn.execute("DELETE FROM users WHERE id = ?", (user["id"],))  # cascades to sessions, members, meals, health records
    response.delete_cookie(auth.COOKIE, path="/")
    return {"ok": True}
