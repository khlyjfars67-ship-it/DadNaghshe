import os
import json
import sqlite3
import secrets
import hashlib
import hmac
import time
from pathlib import Path
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

BASE = Path(__file__).resolve().parent
# On Render, attach a Persistent Disk mounted at /var/data.
# Set DB_PATH=/var/data/dad_naghshe.sqlite3 in the Render environment.
DB_PATH = Path(os.environ.get("DB_PATH", str(BASE / "dad_naghshe.sqlite3")))
DB_PATH.parent.mkdir(parents=True, exist_ok=True)

SESSION_DAYS = int(os.environ.get("SESSION_DAYS", "30"))
PBKDF2_ROUNDS = 310_000
ONLINE_SECONDS = 120
CREATOR_USERNAME = os.environ.get("CREATOR_USERNAME", "").strip()
CREATOR_ADMIN_KEY = os.environ.get("CREATOR_ADMIN_KEY", "")

app = FastAPI(title="Dad Naghshe API")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def db():
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=FULL")
    return con


def init_db():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE COLLATE NOCASE,
            password_hash TEXT NOT NULL,
            password_salt TEXT NOT NULL,
            created_at TEXT NOT NULL,
            last_seen REAL NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS account_saves (
            account_id INTEGER PRIMARY KEY,
            state_json TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            revision INTEGER NOT NULL DEFAULT 1,
            FOREIGN KEY(account_id) REFERENCES accounts(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS sessions (
            token_hash TEXT PRIMARY KEY,
            account_id INTEGER NOT NULL,
            expires_at REAL NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(account_id) REFERENCES accounts(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_sessions_account ON sessions(account_id);
        CREATE INDEX IF NOT EXISTS idx_accounts_seen ON accounts(last_seen);
        """)
        # Safe migration for databases created by the earlier app.py.
        cols = {r["name"] for r in con.execute("PRAGMA table_info(accounts)")}
        if "last_seen" not in cols:
            con.execute("ALTER TABLE accounts ADD COLUMN last_seen REAL NOT NULL DEFAULT 0")


init_db()


class AccountInput(BaseModel):
    username: str
    password: str


def password_digest(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt),
        PBKDF2_ROUNDS
    ).hex()


def make_session(con, account_id: int) -> str:
    token = secrets.token_urlsafe(40)
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    expires = time.time() + SESSION_DAYS * 86400
    con.execute(
        "INSERT INTO sessions(token_hash, account_id, expires_at, created_at) VALUES(?,?,?,?)",
        (token_hash, account_id, expires, utc_now())
    )
    con.execute("UPDATE accounts SET last_seen=? WHERE id=?", (time.time(), account_id))
    return token


def account_from_token(authorization: str | None):
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "وارد حساب کاربری شوید.")
    token = authorization.split(" ", 1)[1].strip()
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    with db() as con:
        row = con.execute("""
            SELECT a.id, a.username, s.expires_at
            FROM sessions s JOIN accounts a ON a.id=s.account_id
            WHERE s.token_hash=?
        """, (token_hash,)).fetchone()
        if not row or row["expires_at"] < time.time():
            con.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))
            raise HTTPException(401, "نشست شما منقضی شده است؛ دوباره وارد شوید.")
        con.execute("UPDATE accounts SET last_seen=? WHERE id=?", (time.time(), row["id"]))
        return {"id": row["id"], "username": row["username"]}


def read_state(con, account_id: int):
    row = con.execute(
        "SELECT state_json, updated_at, revision FROM account_saves WHERE account_id=?",
        (account_id,)
    ).fetchone()
    if not row:
        return {}, None, 0
    try:
        state = json.loads(row["state_json"])
    except Exception:
        state = {}
    return state, row["updated_at"], row["revision"]


def extract_country(value: Any) -> str:
    """Best-effort country label extraction without assuming one game-state schema."""
    if isinstance(value, dict):
        for key in ("selectedCountry", "country", "cname", "countryName", "nation"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()[:80]
        for child in value.values():
            found = extract_country(child)
            if found:
                return found
    elif isinstance(value, list):
        for child in value:
            found = extract_country(child)
            if found:
                return found
    return "نامشخص"


@app.get("/api/health")
def health():
    with db() as con:
        count = con.execute("SELECT COUNT(*) AS n FROM accounts").fetchone()["n"]
    return {"ok": True, "accounts": count, "database": "connected"}


@app.post("/api/account/register")
def register(data: AccountInput):
    username = data.username.strip()
    if not (3 <= len(username) <= 24) or not all(
        c.isalnum() or c == "_" for c in username
    ):
        raise HTTPException(400, "نام کاربری باید ۳ تا ۲۴ حرف، عدد یا زیرخط باشد.")
    if len(data.password) < 6:
        raise HTTPException(400, "رمز عبور باید حداقل ۶ کاراکتر باشد.")
    salt = secrets.token_hex(16)
    digest = password_digest(data.password, salt)
    try:
        with db() as con:
            cur = con.execute(
                "INSERT INTO accounts(username,password_hash,password_salt,created_at,last_seen) VALUES(?,?,?,?,?)",
                (username, digest, salt, utc_now(), time.time())
            )
            account_id = cur.lastrowid
            initial_state = {}
            con.execute(
                "INSERT INTO account_saves(account_id,state_json,updated_at,revision) VALUES(?,?,?,1)",
                (account_id, json.dumps(initial_state, ensure_ascii=False), utc_now())
            )
            token = make_session(con, account_id)
        return {"ok": True, "token": token, "username": username, "state": initial_state}
    except sqlite3.IntegrityError:
        raise HTTPException(409, "این نام کاربری قبلاً ثبت شده است.")


@app.post("/api/account/login")
def login(data: AccountInput):
    with db() as con:
        row = con.execute(
            "SELECT id,username,password_hash,password_salt FROM accounts WHERE username=? COLLATE NOCASE",
            (data.username.strip(),)
        ).fetchone()
        if not row:
            raise HTTPException(401, "نام کاربری یا رمز عبور اشتباه است.")
        candidate = password_digest(data.password, row["password_salt"])
        if not hmac.compare_digest(candidate, row["password_hash"]):
            raise HTTPException(401, "نام کاربری یا رمز عبور اشتباه است.")
        token = make_session(con, row["id"])
        state, updated_at, revision = read_state(con, row["id"])
    return {
        "ok": True, "token": token, "username": row["username"],
        "state": state, "updated_at": updated_at, "revision": revision
    }


@app.get("/api/account/me")
def me(authorization: str | None = Header(default=None)):
    account = account_from_token(authorization)
    return {"ok": True, **account}


@app.get("/api/account/state")
def get_state(authorization: str | None = Header(default=None)):
    account = account_from_token(authorization)
    with db() as con:
        state, updated_at, revision = read_state(con, account["id"])
    return {"ok": True, "state": state, "updated_at": updated_at, "revision": revision}


@app.put("/api/account/state")
async def put_state(request: Request, authorization: str | None = Header(default=None)):
    account = account_from_token(authorization)
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(400, "داده ارسالی معتبر نیست.")
    # Accept both {"state": {...}} and a direct JSON game-state object.
    state = body.get("state") if isinstance(body, dict) and "state" in body else body
    if not isinstance(state, (dict, list)):
        raise HTTPException(400, "ساختار ذخیره بازی معتبر نیست.")
    encoded = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > 5_000_000:
        raise HTTPException(413, "حجم اطلاعات ذخیره‌شده بیش از حد مجاز است.")
    now = utc_now()
    with db() as con:
        existing = con.execute(
            "SELECT revision FROM account_saves WHERE account_id=?", (account["id"],)
        ).fetchone()
        if existing:
            revision = existing["revision"] + 1
            con.execute(
                "UPDATE account_saves SET state_json=?,updated_at=?,revision=? WHERE account_id=?",
                (encoded, now, revision, account["id"])
            )
        else:
            revision = 1
            con.execute(
                "INSERT INTO account_saves(account_id,state_json,updated_at,revision) VALUES(?,?,?,?)",
                (account["id"], encoded, now, revision)
            )
    return {"ok": True, "saved": True, "updated_at": now, "revision": revision}


@app.post("/api/account/heartbeat")
def heartbeat(authorization: str | None = Header(default=None)):
    account = account_from_token(authorization)
    with db() as con:
        con.execute("UPDATE accounts SET last_seen=? WHERE id=?", (time.time(), account["id"]))
    return {"ok": True, "last_seen": utc_now()}


@app.post("/api/account/logout")
def logout(authorization: str | None = Header(default=None)):
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization.split(" ", 1)[1].strip()
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        with db() as con:
            con.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))
    return {"ok": True}


def require_creator(x_creator_key: str | None):
    if not CREATOR_ADMIN_KEY or not CREATOR_USERNAME:
        raise HTTPException(
            503,
            "تنظیمات امن سازنده در Render کامل نشده است؛ CREATOR_USERNAME و CREATOR_ADMIN_KEY را تنظیم کنید."
        )
    if not x_creator_key or not hmac.compare_digest(x_creator_key, CREATOR_ADMIN_KEY):
        raise HTTPException(403, "دسترسی سازنده تأیید نشد.")


@app.get("/api/admin/players")
def admin_players(x_creator_key: str | None = Header(default=None)):
    require_creator(x_creator_key)
    now = time.time()
    with db() as con:
        rows = con.execute("""
            SELECT a.id,a.username,a.created_at,a.last_seen,s.state_json,s.updated_at
            FROM accounts a
            LEFT JOIN account_saves s ON s.account_id=a.id
        """).fetchall()
    players = []
    for row in rows:
        try:
            state = json.loads(row["state_json"]) if row["state_json"] else {}
        except Exception:
            state = {}
        seen = float(row["last_seen"] or 0)
        players.append({
            "username": row["username"],
            "country": extract_country(state),
            "online": bool(seen and now - seen <= ONLINE_SECONDS),
            "last_seen": datetime.fromtimestamp(seen, timezone.utc).isoformat() if seen else None,
            "save_updated_at": row["updated_at"],
        })
    players.sort(key=lambda p: (not p["online"], p["username"].lower()))
    return {
        "ok": True,
        "total_players": len(players),
        "online_players": sum(1 for p in players if p["online"]),
        "offline_players": sum(1 for p in players if not p["online"]),
        "players": players,
    }


@app.get("/")
def home():
    index_file = BASE / "index.html"
    if index_file.exists():
        return FileResponse(index_file)
    return JSONResponse({"message": "Dad Naghshe API is running. index.html was not found."})


@app.get("/{path:path}")
def static_fallback(path: str):
    candidate = (BASE / path).resolve()
    if BASE.resolve() in candidate.parents and candidate.is_file():
        return FileResponse(candidate)
    raise HTTPException(404, "یافت نشد.")
