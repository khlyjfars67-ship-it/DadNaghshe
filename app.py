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
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel
from pathlib import Path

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
CREATOR_USERNAME = os.environ.get("CREATOR_USERNAME", "").strip()
CREATOR_ADMIN_KEY = os.environ.get("CREATOR_ADMIN_KEY", "")
app = FastAPI(title="Dad Naghshe API")
from war_system import router as war_router
app.include_router(war_router)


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


class AccountInput(BaseModel):
    username: str
    password: str
    state: Any = None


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
            raise HTTPException(401, "نشست شما منقضی شده است؛ دوباره وارد شوید.")
        con.execute("UPDATE accounts SET last_seen=%s WHERE id=%s", (time.time(), row["id"]))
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


def read_state(con, account_id: int, server_id: int):
    row = con.execute("SELECT state_json,updated_at,revision FROM account_saves WHERE account_id=%s AND server_id=%s",
                      (account_id, server_id)).fetchone()
    if not row:
        return {}, None, 0, False
    try:
        state = json.loads(row["state_json"])
    except Exception:
        state = {}
    return state, row["updated_at"], row["revision"], True


def extract_country(value: Any) -> str:
    if isinstance(value, dict):
        for key in ("selectedCountry", "country", "cname", "countryName", "nation", "selected"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()[:80]
        for child in value.values():
            found = extract_country(child)
            if found != "نامشخص":
                return found
    elif isinstance(value, list):
        for child in value:
            found = extract_country(child)
            if found != "نامشخص":
                return found
    return "نامشخص"


@app.get("/api/health")
def health():
    with db() as con:
        reset_expired_servers(con)
        count = con.execute("SELECT COUNT(*) AS n FROM accounts").fetchone()["n"]
    return {"ok": True, "accounts": count, "database": "postgresql", "servers": SERVER_COUNT,
            "legacy_sqlite_found": LEGACY_SQLITE_FOUND, "legacy_sqlite_migrated": LEGACY_SQLITE_MIGRATED}


@app.get("/api/servers")
def list_servers():
    with db() as con:
        reset_expired_servers(con)
        rows = con.execute("SELECT * FROM game_servers ORDER BY id").fetchall()
    return {"ok": True, "servers": [server_payload(r) for r in rows]}


@app.post("/api/account/register")
def register(data: AccountInput):
    username = data.username.strip()
    if not (3 <= len(username) <= 24) or not all(c.isalnum() or c == "_" for c in username):
        raise HTTPException(400, "نام کاربری باید ۳ تا ۲۴ حرف، عدد یا زیرخط باشد.")
    if len(data.password) < 8:
        raise HTTPException(400, "رمز عبور باید حداقل ۸ نویسه باشد.")
    salt = secrets.token_hex(16)
    digest = password_digest(data.password, salt)
    initial_state = data.state if isinstance(data.state, (dict, list)) else {}
    encoded = json.dumps(initial_state, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > 5_000_000:
        raise HTTPException(413, "حجم اطلاعات ذخیره‌شده بیش از حد مجاز است.")
    try:
        with db() as con:
            row = con.execute("""INSERT INTO accounts(username,password_hash,password_salt,created_at,last_seen,server_id)
                                 VALUES(%s,%s,%s,%s,%s,1) RETURNING id""",
                              (username, digest, salt, utc_now(), time.time())).fetchone()
            aid = row["id"]
            con.execute("INSERT INTO account_saves(account_id,server_id,state_json,updated_at,revision) VALUES(%s,1,%s,%s,1)",
                        (aid, encoded, utc_now()))
            token = make_session(con, aid)
        return {"ok": True, "token": token, "username": username, "state": initial_state, "server_id": 1, "exists": True}
    except UniqueViolation:
        raise HTTPException(409, "این نام کاربری قبلاً ثبت شده است.")


@app.post("/api/account/login")
def login(data: AccountInput):
    with db() as con:
        row = con.execute("SELECT id,username,password_hash,password_salt,server_id FROM accounts WHERE LOWER(username)=LOWER(%s)",
                          (data.username.strip(),)).fetchone()
        if not row or not hmac.compare_digest(password_digest(data.password, row["password_salt"]), row["password_hash"]):
            raise HTTPException(401, "نام کاربری یا رمز عبور اشتباه است.")
        token = make_session(con, row["id"])
        sid = int(row["server_id"] or 1)
        reset_expired_servers(con)
        state, updated, revision, exists = read_state(con, row["id"], sid)
    return {"ok": True, "token": token, "username": row["username"], "state": state,
            "exists": exists, "updated_at": updated, "revision": revision, "server_id": sid}


@app.get("/api/account/me")
def me(authorization: str | None = Header(default=None)):
    return {"ok": True, **account_from_token(authorization)}


@app.get("/api/account/state")
def get_state(server_id: int | None = None, authorization: str | None = Header(default=None)):
    account = account_from_token(authorization)
    sid = validate_server_id(server_id or account["server_id"])
    with db() as con:
        reset_expired_servers(con)
        state, updated, revision, exists = read_state(con, account["id"], sid)
    return {"ok": True, "state": state, "exists": exists, "updated_at": updated, "revision": revision, "server_id": sid}


@app.put("/api/account/state")
async def put_state(request: Request, server_id: int | None = None, authorization: str | None = Header(default=None)):
    account = account_from_token(authorization)
    sid = validate_server_id(server_id or account["server_id"])
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(400, "داده ارسالی معتبر نیست.")
    state = body.get("state") if isinstance(body, dict) and "state" in body else body
    if not isinstance(state, (dict, list)):
        raise HTTPException(400, "ساختار ذخیره بازی معتبر نیست.")
    encoded = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > 5_000_000:
        raise HTTPException(413, "حجم اطلاعات ذخیره‌شده بیش از حد مجاز است.")
    now = utc_now()
    with db() as con:
        reset_expired_servers(con)
        row = con.execute("SELECT revision FROM account_saves WHERE account_id=%s AND server_id=%s FOR UPDATE",
                          (account["id"], sid)).fetchone()
        revision = (row["revision"] + 1) if row else 1
        con.execute("""INSERT INTO account_saves(account_id,server_id,state_json,updated_at,revision)
                       VALUES(%s,%s,%s,%s,%s)
                       ON CONFLICT(account_id,server_id) DO UPDATE SET state_json=EXCLUDED.state_json,
                       updated_at=EXCLUDED.updated_at,revision=EXCLUDED.revision""",
                    (account["id"], sid, encoded, now, revision))
    return {"ok": True, "saved": True, "server_id": sid, "updated_at": now, "revision": revision}


@app.post("/api/account/server")
def choose_account_server(data: dict, authorization: str | None = Header(default=None)):
    account = account_from_token(authorization)
    sid = validate_server_id(data.get("server_id"))
    with db() as con:
        reset_expired_servers(con)
        con.execute("UPDATE accounts SET server_id=%s WHERE id=%s", (sid, account["id"]))
        state, updated, revision, exists = read_state(con, account["id"], sid)
        row = con.execute("SELECT * FROM game_servers WHERE id=%s", (sid,)).fetchone()
    return {"ok": True, "server_id": sid, "server": server_payload(row), "state": state,
            "exists": exists, "updated_at": updated, "revision": revision}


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


def require_creator(key: str | None):
    if not CREATOR_ADMIN_KEY or not CREATOR_USERNAME:
        raise HTTPException(503, "تنظیمات امن سازنده در Render کامل نشده است.")
    if not key or not hmac.compare_digest(key, CREATOR_ADMIN_KEY):
        raise HTTPException(403, "دسترسی سازنده تأیید نشد.")


@app.get("/api/admin/players")
def admin_players(server_id: int = 1, x_creator_key: str | None = Header(default=None)):
    require_creator(x_creator_key)
    sid = validate_server_id(server_id)
    now = time.time()
    with db() as con:
        reset_expired_servers(con)
        rows = con.execute("""SELECT a.username,a.created_at,a.last_seen,s.state_json,s.updated_at
                              FROM accounts a LEFT JOIN account_saves s
                              ON s.account_id=a.id AND s.server_id=%s WHERE a.server_id=%s""", (sid, sid)).fetchall()
        sr = con.execute("SELECT * FROM game_servers WHERE id=%s", (sid,)).fetchone()
    players = []
    for row in rows:
        try:
            state = json.loads(row["state_json"]) if row["state_json"] else {}
        except Exception:
            state = {}
        seen = float(row["last_seen"] or 0)
        players.append({"username": row["username"], "country": extract_country(state),
                        "online": bool(seen and now - seen <= ONLINE_SECONDS),
                        "last_seen": datetime.fromtimestamp(seen, timezone.utc).isoformat() if seen else None,
                        "save_updated_at": row["updated_at"]})
    players.sort(key=lambda p: (not p["online"], p["username"].lower()))
    return {"ok": True, "server": server_payload(sr), "total_players": len(players),
            "online_players": sum(p["online"] for p in players),
            "offline_players": sum(not p["online"] for p in players), "players": players}


SERVER_SELECTOR_JS = r"""
(function(){
 const KEY='dadNaghsheActiveServer_v1'; let active=Number(localStorage.getItem(KEY)||1);
 const tokenKey='dadNaghsheAccountToken_v1'; const faNum=n=>new Intl.NumberFormat('fa-IR').format(n);
 const auth=()=>({'Content-Type':'application/json','Authorization':'Bearer '+(localStorage.getItem(tokenKey)||'')});
 // Route the existing game's state GET/PUT calls to the selected server without changing index.html.
 const originalFetch=window.fetch.bind(window);
 window.fetch=function(input,init){
   try{let u=new URL(typeof input==='string'?input:input.url,location.href);
     if(u.pathname==='/api/account/state' && localStorage.getItem(tokenKey)){
       u.searchParams.set('server_id',String(active)); input=u.toString();
     }
   }catch(e){}
   return originalFetch(input,init);
 };
 function makeUI(){let root=document.getElementById('serverPickerOverlay');if(root)return root;
   root=document.createElement('div');root.id='serverPickerOverlay';root.style.cssText='position:fixed;inset:0;z-index:100001;background:#050b12ee;display:none;align-items:center;justify-content:center;padding:18px;direction:rtl';
   root.innerHTML='<div style="width:min(440px,100%);background:#17283a;border:2px solid #e7b94f;border-radius:16px;padding:20px;color:#f4f1e8;font-family:Tahoma;text-align:center"><h2 style="color:#ffdc7b;margin-top:0">انتخاب سرور بازی</h2><p style="color:#c8d4df;font-size:13px;line-height:1.9">هر سرور دنیای جداگانه دارد. هر ۳۰ روز فقط دنیای همان سرور ریست می‌شود؛ حساب کاربری باقی می‌ماند.</p><div id="serverPickerButtons">در حال دریافت...</div><div id="serverPickerMessage" style="font-size:12px;color:#ffd76a;margin-top:8px"></div></div>';
   document.body.appendChild(root);return root;
 }
 async function selectServer(id,box){const msg=box.querySelector('#serverPickerMessage');msg.textContent='در حال اتصال...';
   try{const r=await originalFetch('/api/account/server',{method:'POST',headers:auth(),body:JSON.stringify({server_id:id})});const d=await r.json();if(!r.ok)throw Error(d.detail||'اتصال ناموفق بود');
     active=Number(id);localStorage.setItem(KEY,String(active));
     if(d.exists&&d.state){localStorage.setItem('dadNaghsheGameSave_v1',JSON.stringify(d.state));if(typeof window.loadGame==='function')window.loadGame();if(typeof window.choose==='function')window.choose(window.selected||'ایران');if(typeof window.update==='function')window.update();if(typeof window.renderCustomMarket==='function')window.renderCustomMarket();if(typeof window.renderUnitTabs==='function')window.renderUnitTabs();}
     else{localStorage.removeItem('dadNaghsheGameSave_v1');if(typeof window.resetGame==='function')window.resetGame();else location.reload();}
     box.style.display='none';let status=document.getElementById('accountStatus');if(status)status.textContent='حساب بازیکن | سرور '+faNum(active)+' | ذخیره مستقل فعال ✓';
   }catch(e){msg.textContent=e.message;}
 }
 async function showPicker(){if(!localStorage.getItem(tokenKey))return;const box=makeUI(),buttons=box.querySelector('#serverPickerButtons'),msg=box.querySelector('#serverPickerMessage');box.style.display='flex';buttons.textContent='در حال دریافت سرورها...';
   try{const me=await originalFetch('/api/account/me',{headers:auth(),cache:'no-store'});if(!me.ok)throw Error('نشست حساب معتبر نیست؛ دوباره وارد شو');const who=await me.json();active=Number(who.server_id||1);localStorage.setItem(KEY,String(active));
     const r=await originalFetch('/api/servers',{cache:'no-store'});if(!r.ok)throw Error('دریافت سرورها ناموفق بود');const data=await r.json();buttons.innerHTML='';
     data.servers.forEach(s=>{const b=document.createElement('button');b.type='button';b.textContent='سرور '+faNum(s.id)+' — '+faNum(s.days_remaining)+' روز تا ریست';b.style.cssText='display:block;width:100%;margin:8px 0;padding:13px;border:1px solid #d6b45e;border-radius:10px;background:'+(Number(s.id)===active?'#745723':'#304b63')+';color:white;font:bold 16px Tahoma;cursor:pointer';b.onclick=()=>selectServer(s.id,box);buttons.appendChild(b)});
   }catch(e){buttons.textContent='خطا در دریافت سرورها';msg.textContent=e.message;}
 }
 window.openServerPicker=showPicker;
 const oldSubmit=window.accountSubmit;
 if(typeof oldSubmit==='function')window.accountSubmit=async function(mode){await oldSubmit(mode);if(localStorage.getItem(tokenKey))await showPicker();};
 // Existing signed-in players can change servers from this fixed button.
 const switcher=document.createElement('button');switcher.type='button';switcher.textContent='تغییر سرور';switcher.style.cssText='position:fixed;bottom:14px;right:14px;z-index:9999;background:#8b6425;color:#fff;border:1px solid #f0ca6a;border-radius:10px;padding:10px 14px;font:bold 13px Tahoma;box-shadow:0 3px 12px #0008';switcher.onclick=showPicker;document.body.appendChild(switcher);
 setTimeout(showPicker,1200);
})();
"""


@app.get("/")
def home():
    path = BASE / "index.html"
    if not path.exists():
        raise HTTPException(404, "index.html پیدا نشد.")
    html = path.read_text(encoding="utf-8")
    injection = "<script>" + SERVER_SELECTOR_JS + "</script>"
    html = html.replace("</body>", injection + "</body>", 1) if "</body>" in html else html + injection
    return HTMLResponse(html)
