"""
Dad Naghshe - server-authoritative province war module.
Integration: in app.py, after `app = FastAPI(...)`, add:
    from war_system import router as war_router
    app.include_router(war_router)
The module uses the same Neon DATABASE_URL and account/session tables.
"""
import os, json, time, hashlib
from datetime import datetime, timezone
from typing import Any
import psycopg
from psycopg.rows import dict_row
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
router = APIRouter(prefix="/api/war", tags=["war"])
SERVER_COUNT = 4

def _db():
    if not DATABASE_URL:
        raise HTTPException(503, "DATABASE_URL تنظیم نشده است.")
    return psycopg.connect(DATABASE_URL, row_factory=dict_row, connect_timeout=12)

def _now():
    return datetime.now(timezone.utc).isoformat()

def _account(authorization: str | None):
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "ابتدا وارد حساب شو.")
    token = authorization.split(" ", 1)[1].strip()
    digest = hashlib.sha256(token.encode()).hexdigest()
    with _db() as con:
        row = con.execute("""
            SELECT a.id,a.username,a.server_id,s.expires_at
            FROM sessions s JOIN accounts a ON a.id=s.account_id
            WHERE s.token_hash=%s
        """, (digest,)).fetchone()
    if not row or row["expires_at"] < time.time():
        raise HTTPException(401, "نشست منقضی شده؛ دوباره وارد شو.")
    return {"id": int(row["id"]), "username": row["username"], "server_id": int(row["server_id"] or 1)}

def _validate_name(value, label):
    value = str(value or "").strip()
    if not value or len(value) > 80:
        raise HTTPException(400, f"{label} معتبر نیست.")
    return value

def _init(con):
    con.execute("""
      CREATE TABLE IF NOT EXISTS war_nations(
        server_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        owner_account BIGINT NULL REFERENCES accounts(id) ON DELETE SET NULL,
        is_bot BOOLEAN NOT NULL DEFAULT TRUE,
        state_json TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY(server_id,name)
      )
    """)
    con.execute("""
      CREATE TABLE IF NOT EXISTS war_conflicts(
        id BIGSERIAL PRIMARY KEY,
        server_id INTEGER NOT NULL,
        attacker TEXT NOT NULL,
        defender TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'active',
        created_at TEXT NOT NULL,
        UNIQUE(server_id,attacker,defender)
      )
    """)
    con.execute("""
      CREATE TABLE IF NOT EXISTS war_events(
        id BIGSERIAL PRIMARY KEY,
        server_id INTEGER NOT NULL,
        event_json TEXT NOT NULL,
        created_at TEXT NOT NULL
      )
    """)

def _default_nation(name):
    # All values are game abstractions, not real-world military estimates.
    return {
      "name": name, "provinces": {
        "استان مرکزی": {"owner": name, "defense": 20, "infrastructure": 100,
                        "buildings": {"کارخانه": 100, "زیرساخت": 100}, "garrison": 30}
      },
      "resources": {"money": 2500, "oil": 980, "industry": 420, "food": 310},
      "army": {"infantry": 100, "tanks": 0, "air": 0, "drones": 0},
      "casualties": 0
    }

def _load_nation(con, sid, name, create=True):
    row = con.execute("SELECT state_json FROM war_nations WHERE server_id=%s AND name=%s",
                      (sid,name)).fetchone()
    if row:
        try: return json.loads(row["state_json"])
        except Exception: pass
    if not create: return None
    state = _default_nation(name)
    con.execute("""INSERT INTO war_nations(server_id,name,owner_account,is_bot,state_json,updated_at)
                   VALUES(%s,%s,NULL,TRUE,%s,%s) ON CONFLICT(server_id,name) DO NOTHING""",
                (sid,name,json.dumps(state,ensure_ascii=False),_now()))
    return state

def _save_nation(con, sid, name, state):
    con.execute("UPDATE war_nations SET state_json=%s,updated_at=%s WHERE server_id=%s AND name=%s",
                (json.dumps(state,ensure_ascii=False,separators=(",",":")),_now(),sid,name))

def _log(con,sid,event):
    con.execute("INSERT INTO war_events(server_id,event_json,created_at) VALUES(%s,%s,%s)",
                (sid,json.dumps(event,ensure_ascii=False),_now()))

class ClaimInput(BaseModel):
    country: str = Field(min_length=1,max_length=80)
    provinces: list[str] = Field(default_factory=list,max_length=100)

class WarInput(BaseModel):
    attacker: str = Field(min_length=1,max_length=80)
    defender: str = Field(min_length=1,max_length=80)

class AttackInput(BaseModel):
    attacker: str = Field(min_length=1,max_length=80)
    defender: str = Field(min_length=1,max_length=80)
    province: str = Field(min_length=1,max_length=80)
    units: dict[str,int] = Field(default_factory=dict)

@router.post("/claim")
def claim_country(data: ClaimInput, authorization: str | None = Header(default=None)):
    account = _account(authorization); sid = account["server_id"]
    country = _validate_name(data.country,"نام کشور")
    with _db() as con:
        _init(con)
        state = _load_nation(con,sid,country)
        row = con.execute("SELECT owner_account,is_bot FROM war_nations WHERE server_id=%s AND name=%s FOR UPDATE",
                          (sid,country)).fetchone()
        if row["owner_account"] not in (None, account["id"]):
            raise HTTPException(409,"این کشور بازیکن دارد.")
        if data.provinces:
            state["provinces"] = {p: state["provinces"].get(p, {
                "owner":country,"defense":20,"infrastructure":100,
                "buildings":{"کارخانه":100,"زیرساخت":100},"garrison":30
            }) for p in data.provinces[:100]}
        con.execute("""UPDATE war_nations SET owner_account=%s,is_bot=FALSE,state_json=%s,updated_at=%s
                       WHERE server_id=%s AND name=%s""",
                    (account["id"],json.dumps(state,ensure_ascii=False),_now(),sid,country))
    return {"ok":True,"country":country,"control":"player","server_id":sid}

@router.post("/declare")
def declare_war(data: WarInput, authorization: str | None = Header(default=None)):
    account = _account(authorization); sid=account["server_id"]
    a=_validate_name(data.attacker,"کشور مهاجم"); d=_validate_name(data.defender,"کشور هدف")
    if a==d: raise HTTPException(400,"نمی‌توانی به کشور خودت حمله کنی.")
    with _db() as con:
        _init(con)
        ar=_load_nation(con,sid,a); dr=_load_nation(con,sid,d)
        owner=con.execute("SELECT owner_account FROM war_nations WHERE server_id=%s AND name=%s",(sid,a)).fetchone()
        if not owner or owner["owner_account"] != account["id"]:
            raise HTTPException(403,"فقط صاحب کشور می‌تواند اعلان جنگ کند.")
        con.execute("""INSERT INTO war_conflicts(server_id,attacker,defender,status,created_at)
                       VALUES(%s,%s,%s,'active',%s) ON CONFLICT(server_id,attacker,defender)
                       DO UPDATE SET status='active',created_at=EXCLUDED.created_at""",(sid,a,d,_now()))
        _log(con,sid,{"type":"declare","attacker":a,"defender":d,"by":account["username"]})
    return {"ok":True,"message":"اعلان جنگ ثبت شد.","attacker":a,"defender":d}

@router.post("/attack")
def attack_province(data: AttackInput, authorization: str | None = Header(default=None)):
    account=_account(authorization); sid=account["server_id"]
    a=_validate_name(data.attacker,"مهاجم"); d=_validate_name(data.defender,"مدافع"); p=_validate_name(data.province,"استان")
    with _db() as con:
        _init(con)
        owner=con.execute("SELECT owner_account FROM war_nations WHERE server_id=%s AND name=%s",(sid,a)).fetchone()
        if not owner or owner["owner_account"] != account["id"]:
            raise HTTPException(403,"کشور مهاجم متعلق به حساب شما نیست.")
        conflict=con.execute("""SELECT id FROM war_conflicts WHERE server_id=%s AND attacker=%s AND defender=%s AND status='active'""",(sid,a,d)).fetchone()
        if not conflict: raise HTTPException(409,"ابتدا باید به این کشور اعلان جنگ کنی.")
        attacker=_load_nation(con,sid,a); defender=_load_nation(con,sid,d)
        target=defender["provinces"].get(p)
        if target is None:
            # Province can be added to the target's world map on first encounter.
            target={"owner":d,"defense":20,"infrastructure":100,
                    "buildings":{"کارخانه":100,"زیرساخت":100},"garrison":30}
            defender["provinces"][p]=target
        # Use owned game equipment supplied by the player; clamp to prevent negative/absurd values.
        counts={k:max(0,min(int(v or 0),100000)) for k,v in data.units.items()
                if k in ("infantry","tanks","air","drones")}
        own=attacker.get("army",{})
        for k,v in counts.items():
            if v>int(own.get(k,0)): raise HTTPException(400,f"تعداد {k} بیشتر از موجودی ارتش است.")
        power=counts.get("infantry",0)*1 + counts.get("tanks",0)*5 + counts.get("air",0)*4 + counts.get("drones",0)*2
        if power<=0: raise HTTPException(400,"برای حمله حداقل یک واحد نظامی انتخاب کن.")
        defense=max(1,int(target.get("defense",20))+int(target.get("garrison",30)))
        # Deterministic battle score plus small bounded randomness.
        import random
        attack_score=power*random.uniform(0.85,1.15)
        defend_score=defense*random.uniform(0.85,1.15)
        attacker_losses=min(sum(counts.values()),max(1,int(sum(counts.values())*min(.45,defend_score/(attack_score+defend_score)*.35))))
        defender_losses=max(1,int(defense*min(.65,attack_score/(attack_score+defend_score)*.55)))
        for k,v in counts.items(): own[k]=max(0,int(own.get(k,0))-max(0,int(attacker_losses*v/max(1,sum(counts.values())))))
        attacker["army"]=own; attacker["casualties"]=int(attacker.get("casualties",0))+attacker_losses
        defender["casualties"]=int(defender.get("casualties",0))+defender_losses
        target["garrison"]=max(0,int(target.get("garrison",30))-defender_losses)
        damage=min(70,max(5,int(attack_score/(attack_score+defend_score)*60)))
        target["infrastructure"]=max(0,int(target.get("infrastructure",100))-damage)
        buildings=target.setdefault("buildings",{})
        for key in list(buildings):
            buildings[key]=max(0,int(buildings[key])-int(damage*0.65))
        won=attack_score>defend_score
        if won:
            target["owner"]=a
            target["defense"]=max(5,int(target.get("defense",20))//2)
        _save_nation(con,sid,a,attacker); _save_nation(con,sid,d,defender)
        event={"type":"battle","attacker":a,"defender":d,"province":p,"won":won,
               "attack_power":round(attack_score,1),"defense_power":round(defend_score,1),
               "attacker_losses":attacker_losses,"defender_losses":defender_losses,
               "infrastructure_damage":damage,"province_owner":target["owner"],
               "buildings":buildings}
        _log(con,sid,event)
    return {"ok":True,**event,"message":"استان تصرف شد." if won else "حمله دفع شد؛ استان در کنترل مدافع ماند."}

@router.get("/status")
def war_status(country: str, authorization: str | None = Header(default=None)):
    account=_account(authorization); sid=account["server_id"]
    country=_validate_name(country,"نام کشور")
    with _db() as con:
        _init(con)
        state=_load_nation(con,sid,country)
        row=con.execute("SELECT owner_account,is_bot FROM war_nations WHERE server_id=%s AND name=%s",(sid,country)).fetchone()
        events=con.execute("SELECT event_json,created_at FROM war_events WHERE server_id=%s ORDER BY id DESC LIMIT 20",(sid,)).fetchall()
    return {"ok":True,"country":country,"control":"bot" if row["is_bot"] else "player",
            "provinces":state["provinces"],"army":state["army"],"casualties":state["casualties"],
            "events":[json.loads(x["event_json"]) for x in events]}

@router.post("/ai/turn")
def ai_turn(authorization: str | None = Header(default=None)):
    # Bot nations remain bot-controlled only until a player claims them.
    account=_account(authorization); sid=account["server_id"]
    with _db() as con:
        _init(con)
        bots=con.execute("SELECT name,state_json FROM war_nations WHERE server_id=%s AND is_bot=TRUE ORDER BY name",(sid,)).fetchall()
        actions=[]
        for row in bots:
            state=json.loads(row["state_json"])
            state.setdefault("army",{}); state["army"]["infantry"]=min(10000,int(state["army"].get("infantry",100))+5)
            state.setdefault("resources",{}); state["resources"]["money"]=max(0,int(state["resources"].get("money",0))-25)
            _save_nation(con,sid,row["name"],state)
            actions.append({"country":row["name"],"action":"تقویت نیروهای دفاعی"})
        return {"ok":True,"bot_countries":len(bots),"actions":actions}
