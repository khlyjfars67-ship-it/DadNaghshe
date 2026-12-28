"""HTTP + database layer of the shared game worlds (one row per server in `worlds`)."""
import json
import threading
import time
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Response
from pydantic import BaseModel

from . import engine, security
from .units import UNITS, BUILDINGS, BUY, SELL


class Action(BaseModel):
    server_id: int
    type: str
    data: dict[str, Any] = {}


class AdminAction(BaseModel):
    server_id: int
    type: str
    country: str = ""
    values: dict[str, int] = {}


def create_router(db, account_from_token, validate_server_id, reset_expired_servers,
                  creator, server_payload, tick_seconds):
    router = APIRouter()
    cache: dict[int, tuple] = {}
    locks = {i: threading.Lock() for i in range(1, 5)}

    with db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS worlds (
            server_id INTEGER PRIMARY KEY REFERENCES game_servers(id) ON DELETE CASCADE,
            cycle INTEGER NOT NULL, version BIGINT NOT NULL,
            last_tick DOUBLE PRECISION NOT NULL, state_json TEXT NOT NULL)""")

    def with_world(sid, fn=None):
        """Lock the world row, advance time, optionally apply fn(state), save if changed."""
        with locks[sid]:
            try:
                with db() as con:
                    reset_expired_servers(con)
                    server = con.execute("SELECT * FROM game_servers WHERE id=%s", (sid,)).fetchone()
                    cycle = server["reset_count"]
                    # Serialises first-time creation across several worker processes too.
                    con.execute("SELECT pg_advisory_xact_lock(%s, %s)", (7431, sid))
                    row = con.execute("SELECT cycle,version,last_tick FROM worlds WHERE server_id=%s",
                                      (sid,)).fetchone()
                    now, dirty = time.time(), False
                    if not row or row["cycle"] != cycle:
                        state, last, version, dirty = engine.new_world(), now, (row["version"] if row else 0), True
                    else:
                        last, version = row["last_tick"], row["version"]
                        hit = cache.get(sid)
                        if hit and hit[0] == version:
                            state = hit[1]
                        else:
                            state = json.loads(con.execute("SELECT state_json FROM worlds WHERE server_id=%s",
                                                           (sid,)).fetchone()["state_json"])
                    due = int((now - last) // tick_seconds)
                    if due > 0:
                        # After a long sleep only replay a bounded number of turns.
                        for _ in range(min(due, 36)):
                            engine.tick(state)
                        last, dirty = last + due * tick_seconds, True
                    result = None
                    if fn:
                        result = fn(state, con)
                        dirty = True
                    if dirty:
                        version += 1
                        con.execute("""INSERT INTO worlds(server_id,cycle,version,last_tick,state_json)
                            VALUES(%s,%s,%s,%s,%s) ON CONFLICT(server_id) DO UPDATE SET cycle=EXCLUDED.cycle,
                            version=EXCLUDED.version,last_tick=EXCLUDED.last_tick,state_json=EXCLUDED.state_json""",
                                    (sid, cycle, version, last,
                                     json.dumps(state, ensure_ascii=False, separators=(",", ":"))))
                cache[sid] = (version, state)
                meta = {"version": version, "next_tick": max(0, int(last + tick_seconds - now)),
                        "server": server_payload(server)}
                return state, result, meta
            except BaseException:
                cache.pop(sid, None)  # never keep a half-applied state
                raise

    @router.get("/api/game/catalog")
    def catalog():
        return {"units": UNITS, "buildings": BUILDINGS, "buy": BUY, "sell": SELL}

    @router.get("/api/game/state")
    def game_state(server_id: int, v: int = -1, authorization: str | None = Header(default=None)):
        account = account_from_token(authorization)
        sid = validate_server_id(server_id)
        state, _, meta = with_world(sid)
        if v == meta["version"]:
            return {"ok": True, "unchanged": True, **meta}
        with locks[sid]:
            return {"ok": True, **meta, **engine.view(state, account["id"])}

    @router.post("/api/game/action")
    def game_action(body: Action, authorization: str | None = Header(default=None)):
        account = account_from_token(authorization)
        sid = validate_server_id(body.server_id)
        security.limited(f"action:{account['id']}", 120, 60)
        d = body.data

        def number(key):
            x = d.get(key)
            if not isinstance(x, int) or isinstance(x, bool) or x < 0:
                raise engine.GameError("ورودی معتبر نیست.")
            return x

        def province(key):
            x = number(key)
            if x >= len(engine.world_map()["provinces"]):
                raise engine.GameError("استان معتبر نیست.")
            return x

        def apply(state, con):
            if body.type == "claim":
                engine.claim(state, str(d.get("country")), account["id"], account["username"])
                con.execute("UPDATE accounts SET server_id=%s WHERE id=%s", (sid, account["id"]))
                return {"message": "کشور به شما سپرده شد."}
            code = next((k for k, c in state["countries"].items() if c["player"] == account["id"]), None)
            if not code:
                raise engine.GameError("ابتدا یک کشور انتخاب کنید.")
            if body.type == "attack":
                return {"report": engine.attack(state, code, province("from"), province("to"), d.get("units"))}
            if body.type == "move":
                engine.move(state, code, province("from"), province("to"), d.get("units"))
                return {"message": "نیروها جابه‌جا شدند."}
            if body.type == "recruit":
                engine.recruit(state, code, province("province"), str(d.get("unit")), d.get("count"))
                return {"message": "نیرو استخدام شد؛ از نوبت بعد آماده است."}
            if body.type == "build":
                engine.build(state, code, province("province"), str(d.get("building")))
                return {"message": "ساخته شد."}
            if body.type == "market":
                engine.market(state, code, d.get("resource"), d.get("side"), d.get("lots"))
                return {"message": "معامله انجام شد."}
            if body.type == "diplomacy":
                return {"message": engine.diplomacy(state, code, str(d.get("target")), d.get("action"),
                                                    d.get("give"), d.get("want"))}
            if body.type == "answer":
                engine.answer(state, code, number("offer"), bool(d.get("accept")))
                return {"message": "پاسخ ثبت شد."}
            raise engine.GameError("دستور ناشناخته است.")

        try:
            _, result, meta = with_world(sid, apply)
        except engine.GameError as error:
            raise HTTPException(400, str(error))
        except (TypeError, ValueError, AttributeError, KeyError, OverflowError):
            raise HTTPException(400, "ورودی معتبر نیست.")
        return {"ok": True, **result, **meta}

    @router.post("/api/admin/world")
    def admin_world(body: AdminAction, authorization: str | None = Header(default=None),
                    x_admin_token: str | None = Header(default=None)):
        who = creator.require(authorization, x_admin_token)
        print("admin action:", who["username"], body.type, body.server_id, body.country)
        sid = validate_server_id(body.server_id)

        def apply(state, con):
            if body.type == "tick":
                engine.tick(state)
            elif body.type == "reset":
                # Accounts are never touched; only this server's world is rebuilt.
                state.clear()
                state.update(engine.new_world())
            elif body.type in ("edit", "release"):
                c = state["countries"].get(body.country)
                if not c:
                    raise engine.GameError("کد کشور معتبر نیست.")
                if body.type == "release":
                    c["player"], c["username"] = None, None
                else:
                    for k, v in body.values.items():
                        if k not in ("money", "oil", "steel", "food", "stab") or v < 0:
                            raise engine.GameError("مقدار معتبر نیست.")
                        c[k] = min(v, 100 if k == "stab" else 10_000_000)
            else:
                raise engine.GameError("دستور ناشناخته است.")

        try:
            _, _, meta = with_world(sid, apply)
        except engine.GameError as error:
            raise HTTPException(400, str(error))
        return {"ok": True, **meta}

    def background():
        while True:
            time.sleep(min(60, tick_seconds))
            for sid in range(1, 5):
                try:
                    with_world(sid)
                except Exception as error:  # keep the clock alive
                    print("world tick failed:", sid, error)

    router.start_clock = lambda: threading.Thread(target=background, daemon=True).start()
    return router
