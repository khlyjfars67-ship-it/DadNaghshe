"""
Dad Naghshe — server-authoritative province war module (v2).

Install:
  1) Put this file beside app.py.
  2) In app.py, immediately after `app = FastAPI(...)`, add:
       from war_system import router as war_router
       app.include_router(war_router)
  3) Deploy the repository.

This module stores war state per server in Neon/PostgreSQL. It deliberately
does not delete or modify accounts, sessions, or account_saves.
"""
import os
import json
import time
import hashlib
import secrets
from datetime import datetime, timezone
from typing import Optional

import psycopg
from psycopg.rows import dict_row
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field, ConfigDict

DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
router = APIRouter(prefix="/api/war", tags=["war"])

UNIT_TYPES = ("infantry", "tanks", "air", "drones")
UNIT_POWER = {"infantry": 1, "tanks": 5, "air": 4, "drones": 2}
MAX_UNIT_COUNT = 100000
MAX_PROVINCES = 300
AI_COOLDOWN_SECONDS = 6 * 60 * 60


def _db():
    if not DATABASE_URL:
        raise HTTPException(503, "DATABASE_URL تنظیم نشده است.")
    return psycopg.connect(DATABASE_URL, row_factory=dict_row, connect_timeout=12)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _account(authorization: Optional[str]):
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "ابتدا وارد حساب شو.")
    token = authorization.split(" ", 1)[1].strip()
    if not token:
        raise HTTPException(401, "نشست معتبر نیست.")
    digest = hashlib.sha256(token.encode()).hexdigest()
    with _db() as con:
        row = con.execute(
            """
            SELECT a.id, a.username, a.server_id, s.expires_at
            FROM sessions s
            JOIN accounts a ON a.id=s.account_id
            WHERE s.token_hash=%s
            """,
            (digest,),
        ).fetchone()
    if not row:
        raise HTTPException(401, "نشست حساب معتبر نیست؛ دوباره وارد شو.")
    try:
        expired = float(row["expires_at"]) <= time.time()
    except (TypeError, ValueError):
        expired = str(row["expires_at"]) <= _now()
    if expired:
        raise HTTPException(401, "نشست منقضی شده؛ دوباره وارد شو.")
    sid = int(row["server_id"] or 1)
    if sid < 1 or sid > 4:
        raise HTTPException(400, "سرور حساب معتبر نیست.")
    return {
        "id": int(row["id"]),
        "username": row["username"],
        "server_id": sid,
    }


def _name(value, label):
    value = str(value or "").strip()
    if not value or len(value) > 80:
        raise HTTPException(400, f"{label} معتبر نیست.")
    return value


def _json_load(raw, fallback):
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
        return value if isinstance(value, dict) else fallback
    except Exception:
        return fallback


def _default_province(country):
    return {
        "owner": country,
        "defense": 20,
        "infrastructure": 100,
        "buildings": {"کارخانه": 100, "زیرساخت": 100},
        "garrison": 30,
    }


def _default_nation(name):
    return {
        "name": name,
        "provinces": {},
        "resources": {"money": 2500, "oil": 980, "industry": 420, "food": 310},
        "army": {"infantry": 100, "tanks": 0, "air": 0, "drones": 0},
        "casualties": 0,
    }


def _init(con):
    con.execute("""
        CREATE TABLE IF NOT EXISTS war_nations (
            server_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            owner_account BIGINT NULL REFERENCES accounts(id) ON DELETE SET NULL,
            is_bot BOOLEAN NOT NULL DEFAULT TRUE,
            state_json TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(server_id, name)
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS war_conflicts (
            id BIGSERIAL PRIMARY KEY,
            server_id INTEGER NOT NULL,
            attacker TEXT NOT NULL,
            defender TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL,
            UNIQUE(server_id, attacker, defender)
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS war_events (
            id BIGSERIAL PRIMARY KEY,
            server_id INTEGER NOT NULL,
            event_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS war_ai_runs (
            server_id INTEGER PRIMARY KEY,
            last_run DOUBLE PRECISION NOT NULL DEFAULT 0
        )
    """)
    con.execute("CREATE INDEX IF NOT EXISTS idx_war_nations_owner ON war_nations(server_id, owner_account)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_war_events_server ON war_events(server_id, id DESC)")


def _load_nation(con, sid, name, create=True):
    row = con.execute(
        "SELECT state_json FROM war_nations WHERE server_id=%s AND name=%s",
        (sid, name),
    ).fetchone()
    if row:
        state = _json_load(row["state_json"], _default_nation(name))
        state.setdefault("name", name)
        state.setdefault("provinces", {})
        state.setdefault("army", {})
        for unit in UNIT_TYPES:
            state["army"].setdefault(unit, 0)
        state.setdefault("resources", {})
        state.setdefault("casualties", 0)
        return state
    if not create:
        return None
    state = _default_nation(name)
    con.execute(
        """
        INSERT INTO war_nations(server_id,name,owner_account,is_bot,state_json,updated_at)
        VALUES(%s,%s,NULL,TRUE,%s,%s)
        ON CONFLICT(server_id,name) DO NOTHING
        """,
        (sid, name, json.dumps(state, ensure_ascii=False), _now()),
    )
    return state


def _save_nation(con, sid, name, state):
    con.execute(
        """
        UPDATE war_nations SET state_json=%s, updated_at=%s
        WHERE server_id=%s AND name=%s
        """,
        (json.dumps(state, ensure_ascii=False, separators=(",", ":")), _now(), sid, name),
    )


def _log(con, sid, event):
    con.execute(
        "INSERT INTO war_events(server_id,event_json,created_at) VALUES(%s,%s,%s)",
        (sid, json.dumps(event, ensure_ascii=False), _now()),
    )


def _owned_country(con, sid, country, account_id):
    row = con.execute(
        "SELECT owner_account,is_bot FROM war_nations WHERE server_id=%s AND name=%s FOR UPDATE",
        (sid, country),
    ).fetchone()
    if not row or row["owner_account"] != account_id or row["is_bot"]:
        raise HTTPException(403, "این کشور متعلق به حساب شما نیست.")
    return row


class ClaimInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    country: str = Field(min_length=1, max_length=80)
    provinces: list[str] = Field(default_factory=list, max_length=MAX_PROVINCES)


class WarInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    attacker: str = Field(min_length=1, max_length=80)
    defender: str = Field(min_length=1, max_length=80)


class AttackInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    attacker: str = Field(min_length=1, max_length=80)
    defender: str = Field(min_length=1, max_length=80)
    province: str = Field(min_length=1, max_length=80)
    units: dict[str, int] = Field(default_factory=dict)


class ArmySyncInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    country: str = Field(min_length=1, max_length=80)
    army: dict[str, int]


@router.post("/claim")
def claim_country(data: ClaimInput, authorization: Optional[str] = Header(default=None)):
    account = _account(authorization)
    sid = account["server_id"]
    country = _name(data.country, "نام کشور")
    provinces = list(dict.fromkeys(_name(p, "نام استان") for p in data.provinces))
    if len(provinces) > MAX_PROVINCES:
        raise HTTPException(400, "تعداد استان‌ها بیش از حد مجاز است.")

    with _db() as con:
        _init(con)
        _load_nation(con, sid, country)
        row = con.execute(
            "SELECT owner_account FROM war_nations WHERE server_id=%s AND name=%s FOR UPDATE",
            (sid, country),
        ).fetchone()
        if row["owner_account"] not in (None, account["id"]):
            raise HTTPException(409, "این کشور بازیکن دیگری دارد.")
        state = _load_nation(con, sid, country)
        if provinces:
            old = state.get("provinces", {})
            state["provinces"] = {
                p: old.get(p, _default_province(country)) for p in provinces
            }
        if not state["provinces"]:
            state["provinces"] = {"مرکز": _default_province(country)}
        con.execute(
            """
            UPDATE war_nations
            SET owner_account=%s,is_bot=FALSE,state_json=%s,updated_at=%s
            WHERE server_id=%s AND name=%s
            """,
            (account["id"], json.dumps(state, ensure_ascii=False), _now(), sid, country),
        )
        _log(con, sid, {"type": "claim", "country": country, "account": account["username"]})
    return {"ok": True, "country": country, "control": "player", "server_id": sid}


@router.post("/sync-army")
def sync_army(data: ArmySyncInput, authorization: Optional[str] = Header(default=None)):
    """Sync the player's current game army into the authoritative war database."""
    account = _account(authorization)
    country = _name(data.country, "نام کشور")
    clean = {}
    for unit in UNIT_TYPES:
        value = data.army.get(unit, 0)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > MAX_UNIT_COUNT:
            raise HTTPException(400, f"مقدار {unit} معتبر نیست.")
        clean[unit] = value

    with _db() as con:
        _init(con)
        _owned_country(con, account["server_id"], country, account["id"])
        state = _load_nation(con, account["server_id"], country)
        state["army"] = clean
        _save_nation(con, account["server_id"], country, state)
        _log(con, account["server_id"], {"type": "army_sync", "country": country})
    return {"ok": True, "country": country, "army": clean}


@router.post("/declare")
def declare_war(data: WarInput, authorization: Optional[str] = Header(default=None)):
    account = _account(authorization)
    sid = account["server_id"]
    attacker = _name(data.attacker, "کشور مهاجم")
    defender = _name(data.defender, "کشور هدف")
    if attacker == defender:
        raise HTTPException(400, "نمی‌توانی به کشور خودت حمله کنی.")

    with _db() as con:
        _init(con)
        _owned_country(con, sid, attacker, account["id"])
        _load_nation(con, sid, defender)
        con.execute(
            """
            INSERT INTO war_conflicts(server_id,attacker,defender,status,created_at)
            VALUES(%s,%s,%s,'active',%s)
            ON CONFLICT(server_id,attacker,defender)
            DO UPDATE SET status='active',created_at=EXCLUDED.created_at
            """,
            (sid, attacker, defender, _now()),
        )
        _log(con, sid, {
            "type": "declare", "attacker": attacker, "defender": defender,
            "by": account["username"],
        })
    return {"ok": True, "message": "اعلان جنگ ثبت شد.", "attacker": attacker, "defender": defender}


@router.post("/attack")
def attack_province(data: AttackInput, authorization: Optional[str] = Header(default=None)):
    account = _account(authorization)
    sid = account["server_id"]
    attacker_name = _name(data.attacker, "کشور مهاجم")
    defender_name = _name(data.defender, "کشور مدافع")
    province_name = _name(data.province, "استان")

    if attacker_name == defender_name:
        raise HTTPException(400, "کشور مهاجم و مدافع نمی‌توانند یکسان باشند.")
    counts = {}
    for key, value in data.units.items():
        if key not in UNIT_TYPES:
            raise HTTPException(400, "نوع نیروی نظامی ناشناخته است.")
        if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > MAX_UNIT_COUNT:
            raise HTTPException(400, f"تعداد {key} معتبر نیست.")
        counts[key] = value
    counts = {k: counts.get(k, 0) for k in UNIT_TYPES}
    total_units = sum(counts.values())
    if total_units <= 0:
        raise HTTPException(400, "برای حمله حداقل یک واحد نظامی انتخاب کن.")

    with _db() as con:
        _init(con)
        _owned_country(con, sid, attacker_name, account["id"])
        conflict = con.execute(
            """
            SELECT id FROM war_conflicts
            WHERE server_id=%s AND attacker=%s AND defender=%s AND status='active'
            FOR UPDATE
            """,
            (sid, attacker_name, defender_name),
        ).fetchone()
        if not conflict:
            raise HTTPException(409, "ابتدا باید به این کشور اعلان جنگ کنی.")

        attacker = _load_nation(con, sid, attacker_name)
        defender = _load_nation(con, sid, defender_name)
        own_army = attacker.setdefault("army", {})
        for unit, amount in counts.items():
            available = int(own_army.get(unit, 0))
            if amount > available:
                raise HTTPException(400, f"تعداد {unit} بیشتر از موجودی ارتش است.")

        # Resolve the target from the defender's current territory. For older
        # saves without a province entry, create a neutral default target.
        target = defender.setdefault("provinces", {}).get(province_name)
        if target is None:
            target = _default_province(defender_name)
            defender["provinces"][province_name] = target

        attack_power = sum(counts[k] * UNIT_POWER[k] for k in UNIT_TYPES)
        defense_power = max(
            1,
            int(target.get("defense", 20)) + int(target.get("garrison", 30)),
        )
        # Bounded randomness prevents an identical outcome every time while
        # keeping the result on the server, not the browser.
        attack_score = attack_power * secrets.SystemRandom().uniform(0.90, 1.10)
        defense_score = defense_power * secrets.SystemRandom().uniform(0.90, 1.10)
        won = attack_score > defense_score

        # Losses are bounded by the committed attacking force and defender
        # strength. Losses are distributed proportionally across selected units.
        attacker_loss = min(
            total_units,
            max(1, int(total_units * min(0.45, (defense_score / (attack_score + defense_score)) * 0.35))),
        )
        defender_strength = max(1, int(target.get("garrison", 30)) + int(target.get("defense", 20)))
        defender_loss = min(
            defender_strength,
            max(1, int(defender_strength * min(0.65, (attack_score / (attack_score + defense_score)) * 0.55))),
        )

        remaining_loss = attacker_loss
        for unit in UNIT_TYPES:
            sent = counts[unit]
            if not sent:
                continue
            loss = min(sent, int(attacker_loss * sent / total_units))
            own_army[unit] = max(0, int(own_army.get(unit, 0)) - loss)
            remaining_loss -= loss
        # Allocate rounding remainder without ever exceeding the sent force.
        for unit in UNIT_TYPES:
            if remaining_loss <= 0:
                break
            extra = min(counts[unit] - max(0, counts[unit] - int(own_army.get(unit, 0))), remaining_loss)
            if extra > 0:
                own_army[unit] = max(0, int(own_army.get(unit, 0)) - extra)
                remaining_loss -= extra

        attacker["casualties"] = int(attacker.get("casualties", 0)) + attacker_loss
        defender["casualties"] = int(defender.get("casualties", 0)) + defender_loss
        target["garrison"] = max(0, int(target.get("garrison", 30)) - defender_loss)

        damage = min(70, max(5, int((attack_score / (attack_score + defense_score)) * 60)))
        target["infrastructure"] = max(0, int(target.get("infrastructure", 100)) - damage)
        buildings = target.setdefault("buildings", {})
        for building in list(buildings):
            buildings[building] = max(0, int(buildings[building]) - int(damage * 0.65))

        if won:
            # Transfer the province between nation records; it is not duplicated.
            defender["provinces"].pop(province_name, None)
            target["owner"] = attacker_name
            target["defense"] = max(5, int(target.get("defense", 20)) // 2)
            attacker.setdefault("provinces", {})[province_name] = target

        attacker["army"] = own_army
        _save_nation(con, sid, attacker_name, attacker)
        _save_nation(con, sid, defender_name, defender)

        event = {
            "type": "battle",
            "attacker": attacker_name,
            "defender": defender_name,
            "province": province_name,
            "won": won,
            "attack_power": round(attack_score, 1),
            "defense_power": round(defense_score, 1),
            "attacker_losses": attacker_loss,
            "defender_losses": defender_loss,
            "infrastructure_damage": damage,
            "province_owner": attacker_name if won else defender_name,
            "remaining_attacker_army": attacker["army"],
            "remaining_garrison": target["garrison"],
        }
        _log(con, sid, event)

    return {
        "ok": True,
        **event,
        "message": "استان تصرف شد." if won else "حمله دفع شد؛ استان در کنترل مدافع ماند.",
    }


@router.get("/status")
def war_status(country: str, authorization: Optional[str] = Header(default=None)):
    account = _account(authorization)
    sid = account["server_id"]
    country = _name(country, "نام کشور")
    with _db() as con:
        _init(con)
        state = _load_nation(con, sid, country)
        row = con.execute(
            "SELECT owner_account,is_bot FROM war_nations WHERE server_id=%s AND name=%s",
            (sid, country),
        ).fetchone()
        events = con.execute(
            """
            SELECT event_json FROM war_events
            WHERE server_id=%s
            ORDER BY id DESC LIMIT 20
            """,
            (sid,),
        ).fetchall()
    return {
        "ok": True,
        "country": country,
        "control": "bot" if row["is_bot"] else "player",
        "provinces": state.get("provinces", {}),
        "army": state.get("army", {}),
        "casualties": state.get("casualties", 0),
        "events": [_json_load(x["event_json"], {}) for x in events],
    }


@router.get("/events")
def war_events(limit: int = 20, authorization: Optional[str] = Header(default=None)):
    account = _account(authorization)
    limit = max(1, min(int(limit), 100))
    with _db() as con:
        _init(con)
        rows = con.execute(
            """
            SELECT event_json,created_at FROM war_events
            WHERE server_id=%s ORDER BY id DESC LIMIT %s
            """,
            (account["server_id"], limit),
        ).fetchall()
    return {
        "ok": True,
        "events": [
            {"event": _json_load(r["event_json"], {}), "created_at": r["created_at"]}
            for r in rows
        ],
    }


@router.post("/ai/turn")
def ai_turn(authorization: Optional[str] = Header(default=None)):
    """
    Run one server's bot-economy turn. A six-hour DB cooldown prevents a player
    from repeatedly invoking the endpoint to farm bot reinforcements.
    This endpoint is callable by the game server/client; it is not a background
    scheduler by itself.
    """
    account = _account(authorization)
    sid = account["server_id"]
    with _db() as con:
        _init(con)
        con.execute(
            "INSERT INTO war_ai_runs(server_id,last_run) VALUES(%s,0) ON CONFLICT(server_id) DO NOTHING",
            (sid,),
        )
        run = con.execute(
            "SELECT last_run FROM war_ai_runs WHERE server_id=%s FOR UPDATE",
            (sid,),
        ).fetchone()
        now = time.time()
        if now - float(run["last_run"]) < AI_COOLDOWN_SECONDS:
            wait = int(AI_COOLDOWN_SECONDS - (now - float(run["last_run"])))
            return {"ok": True, "skipped": True, "seconds_until_next_turn": wait, "actions": []}

        bots = con.execute(
            """
            SELECT name FROM war_nations
            WHERE server_id=%s AND is_bot=TRUE
            ORDER BY name
            FOR UPDATE
            """,
            (sid,),
        ).fetchall()
        actions = []
        for row in bots:
            name = row["name"]
            state = _load_nation(con, sid, name)
            army = state.setdefault("army", {})
            before = int(army.get("infantry", 0))
            army["infantry"] = min(10000, before + 5)
            resources = state.setdefault("resources", {})
            resources["money"] = max(0, int(resources.get("money", 0)) - 25)
            _save_nation(con, sid, name, state)
            actions.append({"country": name, "action": "تقویت نیروهای دفاعی"})
        con.execute(
            "UPDATE war_ai_runs SET last_run=%s WHERE server_id=%s",
            (now, sid),
        )
        _log(con, sid, {"type": "ai_turn", "bot_countries": len(bots)})
    return {"ok": True, "bot_countries": len(bots), "actions": actions}
