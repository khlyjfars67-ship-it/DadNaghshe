import os, json, sqlite3, secrets, hashlib, hmac, re, time
from pathlib import Path
from datetime import datetime, timezone
from fastapi import FastAPI, Header, HTTPException, Depends
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

BASE = Path(__file__).resolve().parent
DB = Path(os.getenv('DB_PATH', BASE / 'dad_naghshe.sqlite3'))
SESSION_DAYS = int(os.getenv('SESSION_DAYS', '30'))
PBKDF2_ROUNDS = 310_000
app = FastAPI(title='Dad Naghshe Account Server')

class AccountBody(BaseModel):
    username: str = Field(min_length=3, max_length=24)
    password: str = Field(min_length=8, max_length=128)
    state: dict | None = None

class StateBody(BaseModel):
    state: dict

def db():
    con = sqlite3.connect(DB, timeout=20)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA journal_mode=WAL')
    con.execute('PRAGMA foreign_keys=ON')
    con.execute('''CREATE TABLE IF NOT EXISTS accounts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL UNIQUE COLLATE NOCASE,
        password_hash TEXT NOT NULL,
        password_salt TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )''')
    con.execute('''CREATE TABLE IF NOT EXISTS account_saves (
        account_id INTEGER PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
        state_json TEXT NOT NULL,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        revision INTEGER NOT NULL DEFAULT 1
    )''')
    con.execute('''CREATE TABLE IF NOT EXISTS sessions (
        token_hash TEXT PRIMARY KEY,
        account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        expires_at INTEGER NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )''')
    con.commit()
    return con

def hash_password(password: str, salt: bytes) -> str:
    return hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, PBKDF2_ROUNDS).hex()

def new_session(con, account_id: int):
    token = secrets.token_urlsafe(48)
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    expires = int(time.time()) + SESSION_DAYS * 86400
    con.execute('INSERT INTO sessions(token_hash,account_id,expires_at) VALUES(?,?,?)', (token_hash, account_id, expires))
    return token

def current_account(authorization: str = Header(default='')):
    if not authorization.startswith('Bearer '):
        raise HTTPException(status_code=401, detail='ابتدا وارد حساب خودت شو')
    token = authorization[7:].strip()
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    con = db()
    row = con.execute('''SELECT a.id,a.username FROM sessions s JOIN accounts a ON a.id=s.account_id
                         WHERE s.token_hash=? AND s.expires_at>?''', (token_hash, int(time.time()))).fetchone()
    con.close()
    if not row:
        raise HTTPException(status_code=401, detail='نشست حساب منقضی یا نامعتبر است؛ دوباره وارد شو')
    return {'id': row['id'], 'username': row['username']}

@app.get('/api/health')
def health():
    con = db(); count = con.execute('SELECT COUNT(*) FROM accounts').fetchone()[0]; con.close()
    return {'ok': True, 'storage': 'sqlite', 'accounts': count}

@app.post('/api/account/register')
def register(body: AccountBody):
    username = body.username.strip()
    if not re.fullmatch(r'[A-Za-z0-9_]{3,24}', username):
        raise HTTPException(status_code=400, detail='نام کاربری باید ۳ تا ۲۴ حرف انگلیسی، عدد یا _ باشد')
    salt = secrets.token_bytes(16)
    password_hash = hash_password(body.password, salt)
    state = body.state or {}
    payload = json.dumps(state, ensure_ascii=False, separators=(',', ':'))
    if len(payload.encode('utf-8')) > 5_000_000:
        raise HTTPException(status_code=413, detail='حجم اطلاعات بازی بیش از حد مجاز است')
    con = db()
    try:
        cur = con.execute('INSERT INTO accounts(username,password_hash,password_salt) VALUES(?,?,?)', (username, password_hash, salt.hex()))
        account_id = cur.lastrowid
        con.execute('INSERT INTO account_saves(account_id,state_json) VALUES(?,?)', (account_id, payload))
        token = new_session(con, account_id)
        con.commit()
        return {'ok': True, 'token': token, 'username': username, 'state': state}
    except sqlite3.IntegrityError:
        con.rollback()
        raise HTTPException(status_code=409, detail='این نام کاربری قبلاً ثبت شده است؛ وارد حساب شو')
    finally:
        con.close()

@app.post('/api/account/login')
def login(body: AccountBody):
    con = db()
    row = con.execute('SELECT id,username,password_hash,password_salt FROM accounts WHERE username=? COLLATE NOCASE', (body.username.strip(),)).fetchone()
    if not row or not hmac.compare_digest(row['password_hash'], hash_password(body.password, bytes.fromhex(row['password_salt']))):
        con.close()
        raise HTTPException(status_code=401, detail='نام کاربری یا رمز عبور اشتباه است')
    token = new_session(con, row['id'])
    save = con.execute('SELECT state_json FROM account_saves WHERE account_id=?', (row['id'],)).fetchone()
    if not save:
        payload = json.dumps(body.state or {}, ensure_ascii=False, separators=(',', ':'))
        con.execute('INSERT INTO account_saves(account_id,state_json) VALUES(?,?)', (row['id'], payload))
        state = body.state or {}
    else:
        state = json.loads(save['state_json'])
    con.commit(); con.close()
    return {'ok': True, 'token': token, 'username': row['username'], 'state': state}

@app.get('/api/account/me')
def me(account=Depends(current_account)):
    return {'ok': True, 'username': account['username']}

@app.get('/api/account/state')
def get_state(account=Depends(current_account)):
    con = db()
    row = con.execute('SELECT state_json,updated_at,revision FROM account_saves WHERE account_id=?', (account['id'],)).fetchone()
    con.close()
    if not row:
        return {'exists': False, 'state': None, 'updated_at': None, 'revision': 0}
    return {'exists': True, 'state': json.loads(row['state_json']), 'updated_at': row['updated_at'], 'revision': row['revision']}

@app.put('/api/account/state')
def put_state(body: StateBody, account=Depends(current_account)):
    payload = json.dumps(body.state, ensure_ascii=False, separators=(',', ':'))
    if len(payload.encode('utf-8')) > 5_000_000:
        raise HTTPException(status_code=413, detail='حجم ذخیره بیش از حد مجاز است')
    con = db()
    con.execute('''INSERT INTO account_saves(account_id,state_json,updated_at,revision)
                   VALUES(?,?,CURRENT_TIMESTAMP,1)
                   ON CONFLICT(account_id) DO UPDATE SET state_json=excluded.state_json,
                   updated_at=CURRENT_TIMESTAMP, revision=account_saves.revision+1''', (account['id'], payload))
    con.commit()
    row = con.execute('SELECT updated_at,revision FROM account_saves WHERE account_id=?', (account['id'],)).fetchone()
    con.close()
    return {'ok': True, 'updated_at': row['updated_at'], 'revision': row['revision']}

@app.post('/api/account/logout')
def logout(authorization: str = Header(default='')):
    if authorization.startswith('Bearer '):
        token_hash = hashlib.sha256(authorization[7:].strip().encode()).hexdigest()
        con = db(); con.execute('DELETE FROM sessions WHERE token_hash=?', (token_hash,)); con.commit(); con.close()
    return {'ok': True}

@app.get('/')
def index():
    return FileResponse(BASE / 'index.html')
