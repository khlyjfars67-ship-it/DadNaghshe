import os
import json
import sqlite3
import secrets
import hashlib
import hmac
import time
from datetime import datetime, timezone
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.errors import UniqueViolation
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from pathlib import Path

from game import security
from game.api import create_router

BASE = Path(__file__).resolve().parent
SQLITE_PATH = Path(os.environ.get("DB_PATH", str(BASE / "dad_naghshe.sqlite3")))
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL در Environment تنظیم نشده است.")
SESSION_DAYS = int(os.environ.get("SESSION_DAYS", "30"))
PBKDF2_ROUNDS = 310_000
ONLINE_SECONDS = 120
SERVER_COUNT = 4
SERVER_DAYS = 30
REGISTER_PER_HOUR = int(os.environ.get("REGISTER_PER_HOUR", "10"))
app = FastAPI(title="Dad Naghshe API", docs_url=None, redoc_url=None, openapi_url=None)
security.install(app)
app.add_middleware(GZipMiddleware, minimum_size=2000)
TICK_SECONDS = max(5, int(os.environ.get("TICK_SECONDS", "600")))
# The older war_system.py is intentionally NOT loaded: it let clients set their own army size.
# Its database tables are left untouched.


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def db():
    return psycopg.connect(DATABASE_URL, row_factory=dict_row, connect_timeout=12)


def init_db():
    with db() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS accounts (
                id BIGSERIAL PRIMARY KEY,
                username TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                password_salt TEXT NOT NULL,
                created_at TEXT NOT NULL,
                last_seen DOUBLE PRECISION NOT NULL DEFAULT 0,
                server_id INTEGER NOT NULL DEFAULT 1
            )
        """)
        con.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_accounts_username_lower ON accounts (LOWER(username))")
        con.execute("ALTER TABLE accounts ADD COLUMN IF NOT EXISTS last_seen DOUBLE PRECISION NOT NULL DEFAULT 0")
        con.execute("ALTER TABLE accounts ADD COLUMN IF NOT EXISTS server_id INTEGER NOT NULL DEFAULT 1")
        con.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                account_id BIGINT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                expires_at DOUBLE PRECISION NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        con.execute("CREATE INDEX IF NOT EXISTS idx_sessions_account ON sessions(account_id)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_accounts_seen ON accounts(last_seen)")
        con.execute("""
            CREATE TABLE IF NOT EXISTS game_servers (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                cycle_started DOUBLE PRECISION NOT NULL,
                next_reset DOUBLE PRECISION NOT NULL,
                reset_count INTEGER NOT NULL DEFAULT 0
            )
        """)
        # Preserve a previous one-world PostgreSQL save table, if one exists.
        cols = con.execute("""SELECT column_name FROM information_schema.columns
                              WHERE table_schema=current_schema() AND table_name='account_saves'""").fetchall()
        if cols and "server_id" not in {r["column_name"] for r in cols}:
            con.execute("ALTER TABLE account_saves RENAME TO account_saves_legacy")
        con.execute("""
            CREATE TABLE IF NOT EXISTS account_saves (
                account_id BIGINT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                server_id INTEGER NOT NULL REFERENCES game_servers(id) ON DELETE CASCADE,
                state_json TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                revision INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY(account_id, server_id)
            )
        """)
        now = time.time()
        for sid in range(1, SERVER_COUNT + 1):
            con.execute("""INSERT INTO game_servers(id,name,cycle_started,next_reset)
                          VALUES(%s,%s,%s,%s) ON CONFLICT(id) DO NOTHING""",
                        (sid, f"Server {sid}", now, now + SERVER_DAYS * 86400))
        legacy_exists = con.execute("""SELECT 1 FROM information_schema.tables
                                      WHERE table_schema=current_schema() AND table_name='account_saves_legacy'""").fetchone()
        if legacy_exists:
            legacy_cols = {r["column_name"] for r in con.execute("""SELECT column_name FROM information_schema.columns
                           WHERE table_schema=current_schema() AND table_name='account_saves_legacy'""").fetchall()}
            if {"account_id", "state_json", "updated_at"}.issubset(legacy_cols):
                revision_expr = "revision" if "revision" in legacy_cols else "1"
                con.execute(f"""INSERT INTO account_saves(account_id,server_id,state_json,updated_at,revision)
                               SELECT account_id,1,state_json,updated_at,{revision_expr} FROM account_saves_legacy
                               ON CONFLICT(account_id,server_id) DO NOTHING""")
        con.execute("UPDATE accounts SET server_id=1 WHERE server_id IS NULL OR server_id NOT BETWEEN 1 AND 4")


init_db()

# If the old Render SQLite file is still present, copy its accounts and saves
# into Neon exactly once. If it is absent, the old data cannot be recovered by code.
LEGACY_SQLITE_MIGRATED = False
LEGACY_SQLITE_FOUND = SQLITE_PATH.is_file()

def migrate_legacy_sqlite():
    global LEGACY_SQLITE_MIGRATED
    if not LEGACY_SQLITE_FOUND:
        return
    try:
        old = sqlite3.connect(f"file:{SQLITE_PATH}?mode=ro", uri=True)
        old.row_factory = sqlite3.Row
        tables = {r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "accounts" not in tables:
            old.close()
            return
        old_accounts = old.execute("SELECT * FROM accounts ORDER BY id").fetchall()
        old_sessions = old.execute("SELECT * FROM sessions").fetchall() if "sessions" in tables else []
        old_saves = old.execute("SELECT * FROM account_saves").fetchall() if "account_saves" in tables else []
        with db() as con:
            existing = con.execute("SELECT COUNT(*) AS n FROM accounts").fetchone()["n"]
            if existing:
                old.close()
                return
            account_cols = {r["name"] for r in old.execute("PRAGMA table_info(accounts)")}
            for row in old_accounts:
                con.execute("""INSERT INTO accounts(id,username,password_hash,password_salt,created_at,last_seen,server_id)
                               VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                            (row["id"], row["username"], row["password_hash"], row["password_salt"],
                             row["created_at"], row["last_seen"] if "last_seen" in account_cols else 0,
                             row["server_id"] if "server_id" in account_cols and row["server_id"] else 1))
            for row in old_saves:
                save_cols = set(row.keys())
                sid = row["server_id"] if "server_id" in save_cols else 1
                if not 1 <= int(sid or 1) <= SERVER_COUNT:
                    sid = 1
                con.execute("""INSERT INTO account_saves(account_id,server_id,state_json,updated_at,revision)
                               VALUES(%s,%s,%s,%s,%s) ON CONFLICT(account_id,server_id) DO NOTHING""",
                            (row["account_id"], int(sid or 1), row["state_json"], row["updated_at"],
                             row["revision"] if "revision" in save_cols else 1))
            for row in old_sessions:
                con.execute("""INSERT INTO sessions(token_hash,account_id,expires_at,created_at)
                               VALUES(%s,%s,%s,%s) ON CONFLICT(token_hash) DO NOTHING""",
                            (row["token_hash"], row["account_id"], row["expires_at"], row["created_at"]))
            con.execute("SELECT setval(pg_get_serial_sequence('accounts','id'), GREATEST(COALESCE((SELECT MAX(id) FROM accounts),1),1), true)")
            LEGACY_SQLITE_MIGRATED = True
        old.close()
    except Exception:
        # Do not stop the service or delete the source SQLite file on migration failure.
        return

migrate_legacy_sqlite()


creator = None  # created below, after the helper functions exist


class AccountInput(BaseModel):
    username: str
    password: str


def password_digest(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), PBKDF2_ROUNDS).hex()


def make_session(con, account_id: int) -> str:
    token = secrets.token_urlsafe(40)
    con.execute("INSERT INTO sessions(token_hash,account_id,expires_at,created_at) VALUES(%s,%s,%s,%s)",
                (hashlib.sha256(token.encode()).hexdigest(), account_id, time.time() + SESSION_DAYS * 86400, utc_now()))
    con.execute("UPDATE accounts SET last_seen=%s WHERE id=%s", (time.time(), account_id))
    return token


def account_from_token(authorization: str | None):
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "وارد حساب کاربری شوید.")
    token_hash = hashlib.sha256(authorization.split(" ", 1)[1].strip().encode()).hexdigest()
    with db() as con:
        row = con.execute("""SELECT a.id,a.username,a.server_id,s.expires_at FROM sessions s
                             JOIN accounts a ON a.id=s.account_id WHERE s.token_hash=%s""", (token_hash,)).fetchone()
        if not row or row["expires_at"] < time.time():
            con.execute("DELETE FROM sessions WHERE token_hash=%s", (token_hash,))
        else:
            con.execute("UPDATE accounts SET last_seen=%s WHERE id=%s", (time.time(), row["id"]))
    # Raise outside the transaction so that deleting the expired session is committed.
    if not row or row["expires_at"] < time.time():
        raise HTTPException(401, "نشست شما منقضی شده است؛ دوباره وارد شوید.")
    return {"id": row["id"], "username": row["username"], "server_id": int(row["server_id"] or 1)}


def validate_server_id(value: Any) -> int:
    try:
        sid = int(value)
    except (TypeError, ValueError):
        raise HTTPException(400, "شماره سرور معتبر نیست.")
    if not 1 <= sid <= SERVER_COUNT:
        raise HTTPException(400, "سرور انتخاب‌شده وجود ندارد.")
    return sid


def reset_expired_servers(con):
    now = time.time()
    rows = con.execute("SELECT id FROM game_servers WHERE next_reset<=%s", (now,)).fetchall()
    if not rows:
        return
    rows = con.execute("SELECT id,next_reset,reset_count FROM game_servers ORDER BY id FOR UPDATE").fetchall()
    for row in rows:
        if now >= row["next_reset"]:
            elapsed = int((now - row["next_reset"]) // (SERVER_DAYS * 86400)) + 1
            new_start = row["next_reset"] + (elapsed - 1) * SERVER_DAYS * 86400
            new_next = row["next_reset"] + elapsed * SERVER_DAYS * 86400
            # Only the selected world's saves are cleared. Accounts and sessions are untouched.
            con.execute("DELETE FROM account_saves WHERE server_id=%s", (row["id"],))
            con.execute("UPDATE game_servers SET cycle_started=%s,next_reset=%s,reset_count=reset_count+%s WHERE id=%s",
                        (new_start, new_next, elapsed, row["id"]))


def server_payload(row):
    seconds = max(0, int(row["next_reset"] - time.time()))
    return {"id": row["id"], "name": row["name"], "days_remaining": (seconds + 86399) // 86400,
            "next_reset": datetime.fromtimestamp(row["next_reset"], timezone.utc).isoformat(),
            "reset_count": row["reset_count"]}


@app.get("/api/health")
def health():
    with db() as con:
        con.execute("SELECT 1")
    return {"ok": True}


@app.get("/api/servers")
def list_servers():
    with db() as con:
        reset_expired_servers(con)
        rows = con.execute("SELECT * FROM game_servers ORDER BY id").fetchall()
    return {"ok": True, "servers": [server_payload(r) for r in rows]}


@app.post("/api/account/register")
def register(data: AccountInput, request: Request):
    ip = security.client_ip(request)
    security.limited("register:" + ip, REGISTER_PER_HOUR, 3600)
    username = data.username.strip()
    if not (3 <= len(username) <= 24) or not all(c.isalnum() or c == "_" for c in username):
        raise HTTPException(400, "نام کاربری باید ۳ تا ۲۴ حرف، عدد یا زیرخط باشد.")
    if not 8 <= len(data.password) <= 128:
        raise HTTPException(400, "رمز عبور باید ۸ تا ۱۲۸ نویسه باشد.")
    salt = secrets.token_hex(16)
    digest = password_digest(data.password, salt)
    try:
        with db() as con:
            row = con.execute("""INSERT INTO accounts(username,password_hash,password_salt,created_at,last_seen,server_id)
                                 VALUES(%s,%s,%s,%s,%s,1) RETURNING id""",
                              (username, digest, salt, utc_now(), time.time())).fetchone()
            token = make_session(con, row["id"])
        return {"ok": True, "token": token, "username": username, "server_id": 1}
    except UniqueViolation:
        raise HTTPException(409, "این نام کاربری قبلاً ثبت شده است.")


@app.post("/api/account/login")
def login(data: AccountInput, request: Request):
    who = data.username.strip().lower()[:64]
    ip = security.client_ip(request)
    # Only failures count. The tight limit is per address, so a stranger cannot lock out a player.
    limits = ((f"login:{ip}:{who}", 8), (f"login-ip:{ip}", 30), (f"login-user:{who}", 100))
    for key, limit in limits:
        security.limited(key, limit, 300, record=False)
    if len(data.password) > 128:
        raise HTTPException(401, "نام کاربری یا رمز عبور اشتباه است.")
    with db() as con:
        row = con.execute("SELECT id,username,password_hash,password_salt,server_id FROM accounts WHERE LOWER(username)=LOWER(%s)",
                          (data.username.strip(),)).fetchone()
        # Hash even for unknown names so timing does not reveal which accounts exist.
        digest = password_digest(data.password, row["password_salt"] if row else "00" * 16)
        if not row or not hmac.compare_digest(digest, row["password_hash"]):
            for key, _ in limits:
                security.record(key)
            raise HTTPException(401, "نام کاربری یا رمز عبور اشتباه است.")
        con.execute("DELETE FROM sessions WHERE expires_at<%s", (time.time(),))
        token = make_session(con, row["id"])
    return {"ok": True, "token": token, "username": row["username"], "server_id": int(row["server_id"] or 1)}


@app.get("/api/account/me")
def me(authorization: str | None = Header(default=None)):
    return {"ok": True, **account_from_token(authorization)}


@app.post("/api/account/server")
def choose_account_server(data: dict, authorization: str | None = Header(default=None)):
    account = account_from_token(authorization)
    sid = validate_server_id(data.get("server_id"))
    with db() as con:
        reset_expired_servers(con)
        con.execute("UPDATE accounts SET server_id=%s WHERE id=%s", (sid, account["id"]))
        row = con.execute("SELECT * FROM game_servers WHERE id=%s", (sid,)).fetchone()
    return {"ok": True, "server_id": sid, "server": server_payload(row)}


@app.post("/api/account/heartbeat")
def heartbeat(authorization: str | None = Header(default=None)):
    account = account_from_token(authorization)
    with db() as con:
        con.execute("UPDATE accounts SET last_seen=%s WHERE id=%s", (time.time(), account["id"]))
    return {"ok": True, "last_seen": utc_now()}


@app.post("/api/account/logout")
def logout(authorization: str | None = Header(default=None)):
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization.split(" ", 1)[1].strip()
        with db() as con:
            con.execute("DELETE FROM sessions WHERE token_hash=%s", (hashlib.sha256(token.encode()).hexdigest(),))
    return {"ok": True}


creator = security.Creator(db, account_from_token)


class Unlock(BaseModel):
    key: str
    code: str = ""


@app.post("/api/admin/unlock")
def admin_unlock(data: Unlock, request: Request, authorization: str | None = Header(default=None)):
    return {"ok": True, "admin_token": creator.unlock(request, authorization, data.key[:200], data.code.strip()[:8])}


@app.get("/api/admin/players")
def admin_players(server_id: int = 1, authorization: str | None = Header(default=None),
                  x_admin_token: str | None = Header(default=None)):
    creator.require(authorization, x_admin_token)
    sid = validate_server_id(server_id)
    now = time.time()
    with db() as con:
        reset_expired_servers(con)
        rows = con.execute("SELECT username,last_seen FROM accounts WHERE server_id=%s", (sid,)).fetchall()
        sr = con.execute("SELECT * FROM game_servers WHERE id=%s", (sid,)).fetchone()
    players = []
    for row in rows:
        seen = float(row["last_seen"] or 0)
        players.append({"username": row["username"], "online": bool(seen and now - seen <= ONLINE_SECONDS),
                        "last_seen": datetime.fromtimestamp(seen, timezone.utc).isoformat() if seen else None})
    players.sort(key=lambda p: (not p["online"], p["username"].lower()))
    return {"ok": True, "server": server_payload(sr), "total_players": len(players),
            "online_players": sum(p["online"] for p in players),
            "offline_players": sum(not p["online"] for p in players), "players": players}


@app.get("/")
def home():
    return FileResponse(BASE / "index.html", headers={"Cache-Control": "no-cache"})


app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")

game_router = create_router(db, account_from_token, validate_server_id, reset_expired_servers,
                            creator, server_payload, TICK_SECONDS)
app.include_router(game_router)
if os.environ.get("BACKGROUND_TICK", "1") == "1":
    game_router.start_clock()
from game.market import router as market_router
app.include_router(market_router)
