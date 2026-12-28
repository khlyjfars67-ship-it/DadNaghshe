"""Market API for Dad Naghshe.

Add this file as game/market.py, then include its router from app.py:
    from game.market import router as market_router
    app.include_router(market_router)

The market uses separate PostgreSQL tables keyed by account and server. These
records are intentionally not tied to account_saves, so 30-day world resets
do not erase purchases or inventory.
"""
import hashlib
import os
import time
from datetime import datetime, timezone

import psycopg
from psycopg.rows import dict_row
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/market", tags=["market"])
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()

def db():
    if not DATABASE_URL:
        raise HTTPException(503, "اتصال پایگاه داده تنظیم نشده است.")
    return psycopg.connect(DATABASE_URL, row_factory=dict_row, connect_timeout=12)

def now():
    return datetime.now(timezone.utc).isoformat()

def account_from_token(authorization):
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "ابتدا وارد حساب کاربری شوید.")
    token = authorization.split(" ", 1)[1].strip()
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    with db() as con:
        row = con.execute(
            """SELECT a.id, a.server_id, a.username, s.expires_at
               FROM sessions s JOIN accounts a ON a.id=s.account_id
               WHERE s.token_hash=%s""", (token_hash,)
        ).fetchone()
    if not row or row["expires_at"] < time.time():
        raise HTTPException(401, "نشست شما معتبر نیست؛ دوباره وارد شوید.")
    return row

# Price for weapons is per 100 units. Each next model doubles in price.
WEAPONS = [
    ("pistol", "کلت کمری", 100), ("beretta", "برتا", 200),
    ("glock17", "گلاک ۱۷", 400), ("m1911", "۱۹۱۱", 800),
    ("ak47", "AK-47", 1600), ("ak74", "AK-74", 3200),
    ("m4", "M4", 6400), ("m16", "M16", 12800),
    ("g3", "G3", 25600), ("fal", "FAL", 51200),
    ("sniper", "تفنگ تک‌تیرانداز", 102400),
]
# Tank prices double from one model to the next.
TANKS = [
    ("karar", "کرار", 100), ("zolfaghar", "ذوالفقار", 200),
    ("tiam", "تیام", 400), ("m1", "M1 آبرامز", 800),
    ("leopard2", "لئوپارد ۲", 1600), ("challenger2", "چلنجر ۲", 3200),
    ("merkava", "مرکاوا", 6400), ("t90", "T-90", 12800),
    ("k2", "K2 بلک پنتر", 25600), ("type99", "Type 99", 51200),
]
SOLDIERS = [
    ("infantry", "سرباز پیاده‌نظام", "نیروی انسانی", 100),
    ("commando", "تکاور", "نیروی انسانی", 150),
    ("special", "نیروی ویژه", "نیروی انسانی", 250),
    ("paratrooper", "چترباز", "نیروی انسانی", 180),
    ("engineer", "مهندس رزمی", "نیروی انسانی", 120),
]
CATALOG = []
for code, name, price in WEAPONS:
    CATALOG.append((code, name, "سلاح‌های انفرادی", price, "هر ۱۰۰ عدد"))
for code, name, price in TANKS:
    CATALOG.append((code, name, "تانک‌ها", price, "هر دستگاه"))
for code, name, category, price in SOLDIERS:
    CATALOG.append((code, name, category, price, "هر نفر"))

def init_market(con):
    con.execute("""
        CREATE TABLE IF NOT EXISTS market_wallets (
            account_id BIGINT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
            server_id INTEGER NOT NULL,
            balance BIGINT NOT NULL DEFAULT 2500,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(account_id, server_id)
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS market_inventory (
            account_id BIGINT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
            server_id INTEGER NOT NULL,
            item_code TEXT NOT NULL,
            quantity BIGINT NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(account_id, server_id, item_code)
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS market_transactions (
            id BIGSERIAL PRIMARY KEY,
            account_id BIGINT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
            server_id INTEGER NOT NULL,
            item_code TEXT NOT NULL,
            action TEXT NOT NULL,
            quantity BIGINT NOT NULL,
            total_price BIGINT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)
def ensure_wallet(con, account):
    con.execute("""
        INSERT INTO market_wallets(account_id,server_id,balance,updated_at)
        VALUES(%s,%s,2500,%s) ON CONFLICT(account_id,server_id) DO NOTHING
    """, (account["id"], account["server_id"], now()))

class TradeInput(BaseModel):
    item_code: str = Field(min_length=1, max_length=40)
    quantity: int = Field(gt=0, le=1_000_000)

@router.get("")
def market_catalog(authorization: str | None = Header(default=None)):
    account = account_from_token(authorization)
    with db() as con:
        init_market(con)
        ensure_wallet(con, account)
        wallet = con.execute(
            "SELECT balance FROM market_wallets WHERE account_id=%s AND server_id=%s",
            (account["id"], account["server_id"])
        ).fetchone()
        inventory = con.execute(
            "SELECT item_code,quantity FROM market_inventory WHERE account_id=%s AND server_id=%s ORDER BY item_code",
            (account["id"], account["server_id"])
        ).fetchall()
    items = [{
        "code": code, "name": name, "category": category,
        "unit_price": price, "unit": unit,
        "quantity_step": 100 if unit == "هر ۱۰۰ عدد" else 1
    } for code, name, category, price, unit in CATALOG]
    return {"ok": True, "balance": wallet["balance"], "items": items, "inventory": inventory}

@router.post("/buy")
def buy(data: TradeInput, authorization: str | None = Header(default=None)):
    account = account_from_token(authorization)
    item = next((x for x in CATALOG if x[0] == data.item_code), None)
    if not item:
        raise HTTPException(404, "این کالا در بازار وجود ندارد.")
    code, name, category, unit_price, unit = item
    step = 100 if unit == "هر ۱۰۰ عدد" else 1
    if data.quantity % step:
        raise HTTPException(400, f"تعداد باید مضربی از {step} باشد.")
    total = unit_price * (data.quantity // step)
    with db() as con:
        init_market(con)
        ensure_wallet(con, account)
        wallet = con.execute(
            "SELECT balance FROM market_wallets WHERE account_id=%s AND server_id=%s FOR UPDATE",
            (account["id"], account["server_id"])
        ).fetchone()
        if wallet["balance"] < total:
            raise HTTPException(400, "موجودی پول برای این خرید کافی نیست.")
        con.execute(
            "UPDATE market_wallets SET balance=balance-%s,updated_at=%s WHERE account_id=%s AND server_id=%s",
            (total, now(), account["id"], account["server_id"])
        )
        con.execute("""
            INSERT INTO market_inventory(account_id,server_id,item_code,quantity,updated_at)
            VALUES(%s,%s,%s,%s,%s)
            ON CONFLICT(account_id,server_id,item_code)
            DO UPDATE SET quantity=market_inventory.quantity+EXCLUDED.quantity,updated_at=EXCLUDED.updated_at
        """, (account["id"], account["server_id"], code, data.quantity, now()))
        con.execute("""
            INSERT INTO market_transactions(account_id,server_id,item_code,action,quantity,total_price,created_at)
            VALUES(%s,%s,%s,'buy',%s,%s,%s)
        """, (account["id"], account["server_id"], code, data.quantity, total, now()))
        balance = wallet["balance"] - total
    return {"ok": True, "item": name, "quantity": data.quantity, "total_price": total, "balance": balance}

@router.post("/sell")
def sell(data: TradeInput, authorization: str | None = Header(default=None)):
    account = account_from_token(authorization)
    item = next((x for x in CATALOG if x[0] == data.item_code), None)
    if not item:
        raise HTTPException(404, "این کالا در بازار وجود ندارد.")
    code, name, category, unit_price, unit = item
    step = 100 if unit == "هر ۱۰۰ عدد" else 1
    if data.quantity % step:
        raise HTTPException(400, f"تعداد باید مضربی از {step} باشد.")
    total = max(1, (unit_price * (data.quantity // step)) // 2)
    with db() as con:
        init_market(con)
        ensure_wallet(con, account)
        row = con.execute(
            "SELECT quantity FROM market_inventory WHERE account_id=%s AND server_id=%s AND item_code=%s FOR UPDATE",
            (account["id"], account["server_id"], code)
        ).fetchone()
        if not row or row["quantity"] < data.quantity:
            raise HTTPException(400, "موجودی انبار برای فروش کافی نیست.")
        con.execute(
            "UPDATE market_inventory SET quantity=quantity-%s,updated_at=%s WHERE account_id=%s AND server_id=%s AND item_code=%s",
            (data.quantity, now(), account["id"], account["server_id"], code)
        )
        con.execute(
            "UPDATE market_wallets SET balance=balance+%s,updated_at=%s WHERE account_id=%s AND server_id=%s",
            (total, now(), account["id"], account["server_id"])
        )
        con.execute("""
            INSERT INTO market_transactions(account_id,server_id,item_code,action,quantity,total_price,created_at)
            VALUES(%s,%s,%s,'sell',%s,%s,%s)
        """, (account["id"], account["server_id"], code, data.quantity, total, now()))
        balance = con.execute(
            "SELECT balance FROM market_wallets WHERE account_id=%s AND server_id=%s",
            (account["id"], account["server_id"])
        ).fetchone()["balance"]
    return {"ok": True, "item": name, "quantity": data.quantity, "total_price": total, "balance": balance}

@router.get("/history")
def market_history(authorization: str | None = Header(default=None)):
    account = account_from_token(authorization)
    with db() as con:
        init_market(con)
        rows = con.execute("""
            SELECT item_code,action,quantity,total_price,created_at
            FROM market_transactions
            WHERE account_id=%s AND server_id=%s ORDER BY id DESC LIMIT 100
        """, (account["id"], account["server_id"])).fetchall()
    return {"ok": True, "history": rows}
