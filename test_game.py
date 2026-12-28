"""Run with:  TEST_DATABASE_URL=postgresql://... pytest -q
Use an EMPTY throw-away database: the tests reset server worlds."""
import os
import random
import time

import pytest

from game import engine as e

DB = os.environ.get("TEST_DATABASE_URL")


def find(state, country):
    return e.provinces_of(state, country)


def border(state, a, b):
    mp = e.world_map()["provinces"]
    for i in find(state, a):
        for j in mp[i]["adj"]:
            if state["prov"][j]["o"] == b:
                return i, j
    raise AssertionError("no border")


@pytest.fixture
def state():
    return e.new_world(1)


def test_battle_occupies_and_counts_casualties(state):
    src, dst = border(state, "IRN", "IRQ")
    state["prov"][src]["u"] = {"zolfaghar": 40, "infantry": 100}
    state["prov"][dst]["u"] = {"infantry": 10, "merkava": 2}
    infra = state["prov"][dst]["i"]
    with pytest.raises(e.GameError):
        e.attack(state, "IRN", src, dst, {"infantry": 1})  # no war yet
    e.declare_war(state, "IRN", "IRQ")
    r = e.attack(state, "IRN", src, dst, {"zolfaghar": 40, "infantry": 100}, random.Random(1))
    assert r["captured"] and state["prov"][dst]["o"] == "IRN"
    assert r["lost_a"] and r["lost_d"]
    assert state["prov"][dst]["i"] < infra
    assert not e.ready_units(state["prov"][dst])  # survivors rest until next turn


def test_weak_attack_fails(state):
    src, dst = border(state, "IRN", "IRQ")
    state["prov"][src]["u"] = {"infantry": 3}
    state["prov"][dst]["u"] = {"infantry": 50}
    e.declare_war(state, "IRN", "IRQ")
    r = e.attack(state, "IRN", src, dst, {"infantry": 3}, random.Random(1))
    assert not r["captured"] and state["prov"][dst]["o"] == "IRQ"


def test_air_defence_intercepts(state):
    src, dst = border(state, "IRN", "IRQ")
    state["prov"][src]["u"] = {"shahed": 4}
    state["prov"][dst]["u"] = {"patriot": 4}
    e.declare_war(state, "IRN", "IRQ")
    r = e.attack(state, "IRN", src, dst, {"shahed": 4}, random.Random(1))
    assert r["intercepted"] == {"shahed": 4}


@pytest.mark.parametrize("units", [{"infantry": -5}, {"infantry": 10 ** 6}, {"nope": 1}, {"infantry": 1.5}, {}])
def test_bad_unit_orders_rejected(state, units):
    src, dst = border(state, "IRN", "IRQ")
    e.declare_war(state, "IRN", "IRQ")
    with pytest.raises(e.GameError):
        e.attack(state, "IRN", src, dst, units)


def test_ai_never_controls_a_claimed_country(state):
    e.claim(state, "IRN", 7, "ali")
    before = {i: dict(state["prov"][i]["u"]) for i in find(state, "IRN")}
    state["countries"]["IRN"]["joined"] = 10 ** 6  # stays protected during the run
    rnd = random.Random(3)
    for _ in range(200):
        e.tick(state, rnd)
    assert {i: state["prov"][i]["u"] for i in find(state, "IRN")} == before


def test_one_country_per_player_and_no_stealing(state):
    e.claim(state, "IRN", 7, "ali")
    with pytest.raises(e.GameError):
        e.claim(state, "IRQ", 7, "ali")
    with pytest.raises(e.GameError):
        e.claim(state, "IRN", 8, "sara")


def test_no_market_money_loop(state):
    for res in e.BUY:
        assert e.SELL[res] < e.BUY[res]


@pytest.mark.skipif(not DB, reason="TEST_DATABASE_URL not set")
def test_full_api_flow():
    os.environ.update(DATABASE_URL=DB, BACKGROUND_TICK="0", CREATOR_USERNAME="boss_test",
                      CREATOR_ADMIN_KEY="test-only-key-0123456789", CREATOR_TOTP_SECRET="JBSWY3DPEHPK3PXP")
    from fastapi.testclient import TestClient
    import app as server

    c = TestClient(server.app)
    name = f"tester{random.randint(1, 10 ** 8)}"
    r = c.post("/api/account/register", json={"username": name, "password": "password123"})
    assert r.status_code == 200, r.text
    h = {"Authorization": "Bearer " + r.json()["token"]}
    from game.security import totp
    boss = c.post("/api/account/register", json={"username": "boss_test", "password": "password123"})
    if boss.status_code == 409:
        boss = c.post("/api/account/login", json={"username": "boss_test", "password": "password123"})
    bh = {"Authorization": "Bearer " + boss.json()["token"]}
    with server.db() as con:
        con.execute("DELETE FROM admin_totp_used")
    good = {"key": "test-only-key-0123456789", "code": totp("JBSWY3DPEHPK3PXP", int(time.time() // 30))}
    assert c.post("/api/admin/unlock", json=good, headers=h).status_code == 403  # not the creator account
    assert c.post("/api/admin/unlock", json={**good, "key": "wrong"}, headers=bh).status_code == 403
    unlocked = c.post("/api/admin/unlock", json=good, headers=bh)
    assert unlocked.status_code == 200, unlocked.text
    assert c.post("/api/admin/unlock", json=good, headers=bh).status_code == 403  # code replay
    admin = {**bh, "X-Admin-Token": unlocked.json()["admin_token"]}
    reset = {"server_id": 1, "type": "reset"}
    assert c.post("/api/admin/world", json=reset, headers=bh).status_code == 403
    assert c.post("/api/admin/world", json=reset, headers={**h, "X-Admin-Token": admin["X-Admin-Token"]}).status_code == 403

    def action(sid, kind, **data):
        return c.post("/api/game/action", json={"server_id": sid, "type": kind, "data": data}, headers=h)

    def view(sid):
        return c.get(f"/api/game/state?server_id={sid}", headers=h).json()

    assert c.get("/api/game/state?server_id=1").status_code == 401
    assert c.get("/api/game/state?server_id=9", headers=h).status_code == 400
    assert c.post("/api/admin/world", json={"server_id": 1, "type": "reset"}).status_code == 401
    for sid in (1, 2, 3, 4):
        c.post("/api/admin/world", json={"server_id": sid, "type": "reset"}, headers=admin)
    assert action(1, "claim", country="IRN").status_code == 200
    assert view(1)["me"]["code"] == "IRN" and view(2)["me"] is None  # servers are independent
    assert action(2, "claim", country="TUR").status_code == 200

    v = view(1)
    mine = next(i for i, o in enumerate(v["owners"]) if v["codes"][o] == "IRN")
    assert action(1, "recruit", province=mine, unit="infantry", count=5).status_code == 200
    assert view(1)["me"]["money"] == 2500 - 150
    assert action(1, "recruit", province=mine, unit="infantry", count=-5).status_code == 400
    assert action(1, "market", resource="oil", side="buy", lots=1).status_code == 200
    assert action(1, "attack", **{"from": mine, "to": 10 ** 9, "units": {}}).status_code == 400
    assert c.get(f"/api/game/state?server_id=1&v={view(1)['version']}", headers=h).json().get("unchanged")

    # 30-day reset of server 1 only: the world restarts, the account and other servers remain.
    with server.db() as con:
        con.execute("UPDATE game_servers SET next_reset=%s WHERE id=1", (0,))
        con.execute("UPDATE game_servers SET next_reset=extract(epoch from now())-5 WHERE id=1")
    assert view(1)["me"] is None
    assert view(2)["me"]["code"] == "TUR"
    assert c.get("/api/account/me", headers=h).status_code == 200
    assert c.post("/api/account/login", json={"username": name, "password": "password123"}).status_code == 200

    assert c.get("/").status_code == 200
    assert c.get("/static/map.json").status_code == 200
    assert c.get("/app.py").status_code == 404

    # security hardening
    assert c.put("/api/account/state", json={}, headers=h).status_code in (404, 405)
    assert c.post("/api/war/sync-army", json={}, headers=h).status_code == 404
    assert c.get("/openapi.json").status_code == 404
    assert c.get("/api/health").json() == {"ok": True}
    assert "script-src 'self'" in c.get("/").headers["content-security-policy"]
    assert c.post("/api/account/login", content=b"x" * 70_000).status_code == 413
    action(3, "claim", country="EGY")
    for bad in ({"resource": {}, "side": "buy", "lots": 1}, {"resource": "oil", "side": [], "lots": 1}):
        assert action(3, "market", **bad).status_code == 400
    wrong = [c.post("/api/account/login", json={"username": name, "password": "nope-nope"}).status_code
             for _ in range(10)]
    assert wrong[0] == 401 and wrong[-1] == 429


def test_old_war_module_is_never_imported():
    from pathlib import Path
    import re
    source = (Path(__file__).resolve().parent.parent / "app.py").read_text(encoding="utf-8")
    assert not re.search(r"^\s*(from|import)\s+war_system", source, re.M)
