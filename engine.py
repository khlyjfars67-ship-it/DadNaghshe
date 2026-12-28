"""Game rules. Pure functions over a JSON-serialisable world state (no database here)."""
import json
import math
import random
import zlib
from functools import lru_cache
from pathlib import Path

from .units import UNITS, INTERCEPT, COUNTER, BUILDINGS, RESOURCES, BUY, SELL

MAP_PATH = Path(__file__).resolve().parent.parent / "static" / "map.json"
PROTECT_TICKS = 144          # new players cannot be attacked for this many ticks
AMPHIBIOUS_KM = 1200
LOG_LIMIT = 300
# Starting economic power / stability taken from the original game.
LEGACY = {"IRN": (85, 78), "TUR": (80, 75), "IRQ": (58, 62), "SYR": (32, 45), "LBN": (35, 55),
          "ISR": (68, 60), "PSX": (20, 40), "JOR": (42, 72), "SAU": (82, 80), "KWT": (70, 83), "BHR": (50, 76),
          "QAT": (76, 85), "ARE": (78, 82), "OMN": (52, 80), "YEM": (24, 35), "EGY": (65, 60),
          "SDN": (28, 42), "GEO": (38, 75), "ARM": (35, 70), "AZE": (55, 73)}


class GameError(Exception):
    pass


@lru_cache(maxsize=1)
def world_map():
    return json.loads(MAP_PATH.read_text(encoding="utf-8"))


def km(a, b):
    p, q = world_map()["provinces"][a], world_map()["provinces"][b]
    la1, la2 = math.radians(p["lat"]), math.radians(q["lat"])
    dla, dlo = la2 - la1, math.radians(q["lon"] - p["lon"])
    h = math.sin(dla / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin(dlo / 2) ** 2
    return 12742 * math.asin(min(1, math.sqrt(h)))


def cname(code):
    return world_map()["countries"].get(code, {}).get("name", code)


def pname(pid):
    return world_map()["provinces"][pid]["n"]


def pair(a, b):
    return "|".join(sorted((a, b)))


def add(units, key, n):
    units[key] = units.get(key, 0) + n
    if units[key] <= 0:
        units.pop(key)


# ---------------------------------------------------------------- world creation
def new_world(seed=None):
    rnd = random.Random(seed)
    m = world_map()
    by_country = {}
    for i, p in enumerate(m["provinces"]):
        by_country.setdefault(p["c"], []).append(i)
    state = {"tick": 0, "countries": {}, "prov": [None] * len(m["provinces"]), "wars": {}, "allies": [],
             "rel": {}, "offers": [], "log": [], "seq": 0}
    for code, ids in by_country.items():
        info = m["countries"][code]
        gdp, pop = max(info["gdp"], 500), max(info["pop"], 50_000)
        stab = LEGACY.get(code, (0, rnd.randint(55, 80)))[1]
        state["countries"][code] = {"money": 2500, "oil": 980, "steel": 420, "food": 310, "stab": stab,
                                    "player": None, "username": None, "joined": 0, "intel": {}}
        order = sorted(ids, key=lambda i: -m["provinces"][i]["a"])
        factories = max(1, round(math.sqrt(gdp) / 10))
        wells = max(1, factories // 4)
        farms = max(len(ids), round(math.sqrt(pop) / 300))
        for i in ids:
            state["prov"][i] = {"o": code, "i": 60, "f": 0, "a": 0, "w": 0, "d": 0, "u": {}, "t": {}}
        for n, key in ((factories, "f"), (wells, "w"), (farms, "a")):
            for k in range(n):
                state["prov"][order[k % len(order)]][key] += 1

        def spread(unit, total, places):
            for k in range(total):
                add(state["prov"][places[k % len(places)]]["u"], unit, 1)

        border = [i for i in ids if any(m["provinces"][j]["c"] != code for j in m["provinces"][i]["adj"])] or order
        spread("infantry", max(4, min(250, round(math.sqrt(pop) / 90))), border + order)
        spread("karrar" if code == "IRN" else "merkava", max(1, min(90, round(math.sqrt(gdp) / 40))), border)
        spread("f5", min(30, round(math.sqrt(gdp) / 150)), order)
        spread("thaad" if code != "IRN" else "khordad", 1 if gdp > 30_000 else 0, order)
        coast = [i for i in order if m["provinces"][i]["co"]]
        if coast:
            spread("frigate", min(12, round(math.sqrt(gdp) / 250)), coast)
    return state


def log(state, text, *codes):
    state["seq"] += 1
    state["log"].append({"id": state["seq"], "t": state["tick"], "text": text, "c": list(codes)})
    del state["log"][:-LOG_LIMIT]


# ---------------------------------------------------------------- relations
def relation(state, a, b):
    k = pair(a, b)
    if k in state["rel"]:
        return state["rel"][k]
    return zlib.crc32(k.encode()) % 61 - 30


def change_relation(state, a, b, delta):
    state["rel"][pair(a, b)] = max(-100, min(100, relation(state, a, b) + delta))


def allied(state, a, b):
    return pair(a, b) in state["allies"]


def at_war(state, a, b):
    return pair(a, b) in state["wars"]


def war_active(state, a, b):
    k = pair(a, b)
    return k in state["wars"] and state["tick"] >= state["wars"][k]


def enemies(state, code):
    return [c for k in state["wars"] for c in k.split("|") if code in k.split("|") and c != code]


def protected(state, code):
    c = state["countries"][code]
    return bool(c["player"]) and state["tick"] - c["joined"] < PROTECT_TICKS


def provinces_of(state, code):
    return [i for i, p in enumerate(state["prov"]) if p["o"] == code]


def power(units):
    return sum((UNITS[k]["atk"] + UNITS[k]["hp"] / 4) * n for k, n in units.items())


def declare_war(state, a, b):
    if a == b or b not in state["countries"]:
        raise GameError("کشور هدف معتبر نیست.")
    if at_war(state, a, b):
        raise GameError("هم‌اکنون در جنگ هستید.")
    if protected(state, b):
        raise GameError("این بازیکن تازه‌وارد هنوز تحت حفاظت است.")
    state["countries"][a]["joined"] = -PROTECT_TICKS  # attacking ends your own protection
    if allied(state, a, b):
        state["allies"].remove(pair(a, b))
    notice = 1 if state["countries"][b]["player"] else 0
    state["wars"][pair(a, b)] = state["tick"] + notice
    state["rel"][pair(a, b)] = -100
    log(state, f"⚔️ {cname(a)} به {cname(b)} اعلان جنگ داد.", a, b)
    # AI allies of the defender honour the alliance.
    for k in list(state["allies"]):
        x, y = k.split("|")
        if b in (x, y):
            ally = y if x == b else x
            if ally != a and not state["countries"][ally]["player"] and not allied(state, ally, a) \
                    and not at_war(state, ally, a):
                state["wars"][pair(ally, a)] = state["tick"] + 1
                state["rel"][pair(ally, a)] = -80
                log(state, f"🛡 {cname(ally)} در دفاع از {cname(b)} وارد جنگ شد.", ally, a, b)


def make_peace(state, a, b):
    state["wars"].pop(pair(a, b), None)
    state["rel"][pair(a, b)] = -20
    log(state, f"🕊 {cname(a)} و {cname(b)} صلح کردند.", a, b)


# ---------------------------------------------------------------- combat
def take_losses(units, damage, rnd):
    """Spread damage over a unit stack, in proportion to hit points. Returns what died."""
    total = sum(UNITS[k]["hp"] * n for k, n in units.items())
    lost = {}
    if total <= 0 or damage <= 0:
        return lost
    share = min(1.0, damage / total)
    for k, n in list(units.items()):
        x = n * share
        d = min(n, int(x) + (1 if rnd.random() < x - int(x) else 0))
        if d:
            lost[k] = d
            add(units, k, -d)
    return lost


def strike_power(units, targets, rnd):
    total = sum(UNITS[k]["hp"] * n for k, n in targets.items()) or 1
    out = 0.0
    for k, n in units.items():
        u = UNITS[k]
        mult = sum(COUNTER.get((u["cls"], UNITS[t]["cls"]), 1.0) * UNITS[t]["hp"] * m
                   for t, m in targets.items()) / total
        out += u["atk"] * n * mult
    return out * rnd.uniform(0.8, 1.2)


def merge(into, more):
    for k, n in more.items():
        into[k] = into.get(k, 0) + n


def damage_buildings(prov, intensity, rnd, precision=0):
    hit = {}
    drop = min(prov["i"], int(min(35, intensity / 25)))
    if drop:
        prov["i"] -= drop
        hit["infra"] = drop
    for name in ("factory", "farm", "well", "fort"):
        key = BUILDINGS[name]["key"]
        if prov[key] and rnd.random() < min(0.6, intensity / 1500):
            prov[key] -= 1
            hit[name] = hit.get(name, 0) + 1
    for _ in range(precision):
        choices = [n for n in ("factory", "well", "fort", "farm") if prov[BUILDINGS[n]["key"]]]
        if choices:
            name = rnd.choice(choices)
            prov[BUILDINGS[name]["key"]] -= 1
            hit[name] = hit.get(name, 0) + 1
    return hit


def intercept(attackers, defenders, rnd):
    downed = {}
    for battery, table in INTERCEPT.items():
        for _ in range(defenders.get(battery, 0)):
            targets = [k for k in attackers if k in table]
            if not targets:
                break
            k = max(targets, key=lambda x: UNITS[x]["money"])
            if rnd.random() < table[k]:
                add(attackers, k, -1)
                downed[k] = downed.get(k, 0) + 1
    return downed


def ready_units(prov):
    return {k: n - prov["t"].get(k, 0) for k, n in prov["u"].items() if n - prov["t"].get(k, 0) > 0}


def retreat_or_destroy(state, pid, code, units):
    """Aircraft and ships caught in a captured province fly/sail to another owned province."""
    mp = world_map()["provinces"]
    own = [i for i in provinces_of(state, code) if i != pid]
    for k, n in units.items():
        kind = UNITS[k]["kind"]
        places = [i for i in own if mp[i]["co"]] if kind == "sea" else own
        if kind in ("air", "drone", "recon", "sea") and places:
            dest = min(places, key=lambda i: km(pid, i))
            add(state["prov"][dest]["u"], k, n)


def attack(state, code, src, dst, units, rnd=None):
    """Attack dst from src with the chosen units. Returns a battle report."""
    rnd = rnd or random.Random()
    mp = world_map()["provinces"]
    s, d = state["prov"][src], state["prov"][dst]
    enemy = d["o"]
    if s["o"] != code:
        raise GameError("استان مبدأ متعلق به شما نیست.")
    if enemy == code:
        raise GameError("نمی‌توانید به خاک خودتان حمله کنید.")
    if not war_active(state, code, enemy):
        raise GameError("جنگ فعال نیست؛ ابتدا اعلان جنگ کنید (علیه بازیکن یک نوبت مهلت دارد).")
    force = check_units(s, units)
    kinds = {UNITS[k]["kind"] for k in force}
    distance = km(src, dst)
    ground = bool(kinds & {"land", "ad"})
    if ground:
        if kinds & {"air", "drone", "recon", "sea"}:
            raise GameError("نیروی زمینی را جدا از هوایی و دریایی بفرستید.")
        if dst not in mp[src]["adj"]:
            ships = any(UNITS[k]["kind"] == "sea" for k in ready_units(s))
            if not (mp[src]["co"] and mp[dst]["co"] and ships and distance <= AMPHIBIOUS_KM):
                raise GameError("نیروی زمینی فقط به استان همسایه حمله می‌کند (یا دریایی، با ناو و تا ۱۲۰۰ کیلومتر).")
    else:
        for k in force:
            if UNITS[k]["range"] < distance:
                raise GameError(f"{UNITS[k]['name']} به این فاصله ({int(distance)} کیلومتر) نمی‌رسد.")
        if "sea" in kinds and not mp[dst]["co"]:
            raise GameError("کشتی‌ها فقط به استان ساحلی حمله می‌کنند.")

    for k, n in force.items():
        add(s["u"], k, -n)
    before = dict(force)
    report = {"from": src, "to": dst, "attacker": code, "defender": enemy, "captured": False,
              "intercepted": {}, "lost_a": {}, "lost_d": {}, "buildings": {}}

    if kinds == {"recon"}:
        report["intercepted"] = intercept(force, d["u"], rnd)
        if force:
            state["countries"][code]["intel"][str(dst)] = state["tick"] + 6
            report["recon"] = True
        report["lost_a"] = dict(report["intercepted"])
        finish_return(s, force)
        log(state, f"🛰 شناسایی {pname(dst)} توسط {cname(code)}" + ("" if force else " ناکام ماند."), code)
        return report

    morale_a = 0.6 + state["countries"][code]["stab"] / 250
    if state["countries"][code]["oil"] <= 0 or state["countries"][code]["food"] <= 0:
        morale_a *= 0.6
    morale_d = 0.6 + state["countries"][enemy]["stab"] / 250
    fort = 1 + 0.2 * d["d"] + d["i"] / 500
    total_fire = 0.0

    if ground:
        militia = {"infantry": 1 + 2 * d["d"]} if not d["u"] else {}
        defend = dict(militia or d["u"])
        start = sum(UNITS[k]["hp"] * n for k, n in force.items())
        for _ in range(6):
            if not force or not any(UNITS[k]["kind"] in ("land", "ad") for k in defend):
                break
            pa = strike_power(force, defend, rnd) * morale_a
            pd = strike_power(defend, force, rnd) * morale_d * fort
            total_fire += pa + pd
            merge(report["lost_d"], take_losses(defend, pa * 0.7 / fort ** 0.5, rnd))
            merge(report["lost_a"], take_losses(force, pd * 0.6, rnd))
            if sum(UNITS[k]["hp"] * n for k, n in force.items()) < 0.35 * start:
                break
        report["buildings"] = damage_buildings(d, total_fire / 2, rnd)
        defenders_left = any(UNITS[k]["kind"] in ("land", "ad") for k in defend)
        if not militia:
            d["u"] = defend
            d["t"] = {k: min(n, d["u"].get(k, 0)) for k, n in d["t"].items() if d["u"].get(k)}
        if force and not defenders_left:
            escaped = dict(d["u"])
            d["u"], d["t"] = {}, {}
            d["o"] = code
            retreat_or_destroy(state, dst, enemy, escaped)
            d["u"] = dict(force)
            d["t"] = dict(force)
            report["captured"] = True
            state["countries"][code]["stab"] = max(10, state["countries"][code]["stab"] - 1)
            state["countries"][enemy]["stab"] = max(10, state["countries"][enemy]["stab"] - 3)
        else:
            finish_return(s, force)
    else:
        report["intercepted"] = intercept(force, d["u"], rnd)
        merge(report["lost_a"], report["intercepted"])
        cover = {k: n for k, n in d["u"].items() if UNITS[k]["kind"] in ("air", "sea")}
        if force and cover:
            pd = strike_power(cover, force, rnd) * morale_d
            merge(report["lost_a"], take_losses(force, pd * 0.5, rnd))
        if force:
            if d["u"]:
                pa = strike_power(force, d["u"], rnd) * morale_a
                lost = take_losses(d["u"], pa * 0.6 / fort ** 0.5, rnd)
                merge(report["lost_d"], lost)
                d["t"] = {k: min(n, d["u"].get(k, 0)) for k, n in d["t"].items() if d["u"].get(k)}
            fire = sum(UNITS[k]["atk"] * n for k, n in force.items())
            infra_bonus = 1 + force.get("lucas", 0) * 0.3
            report["buildings"] = damage_buildings(d, fire * infra_bonus, rnd,
                                                   precision=min(3, force.get("azarakhsh", 0)))
        finish_return(s, force)

    report["sent"] = before
    lost_a, lost_d = sum(report["lost_a"].values()), sum(report["lost_d"].values())
    result = "استان اشغال شد" if report["captured"] else "حمله انجام شد"
    log(state, f"💥 {cname(code)} ← {pname(dst)} ({cname(enemy)}): {result}. تلفات مهاجم {lost_a}، مدافع {lost_d}.",
        code, enemy)
    change_relation(state, code, enemy, -5)
    if not provinces_of(state, enemy):
        eliminate(state, enemy, code)
    return report


def finish_return(prov, force):
    for k, n in force.items():
        add(prov["u"], k, n)
        prov["t"][k] = prov["t"].get(k, 0) + n


def eliminate(state, code, by):
    for k in [k for k in state["wars"] if code in k.split("|")]:
        state["wars"].pop(k)
    state["allies"] = [k for k in state["allies"] if code not in k.split("|")]
    c = state["countries"][code]
    c["player"], c["username"] = None, None
    drop_offers(state, code)
    log(state, f"🏴 {cname(code)} به دست {cname(by)} سقوط کرد.", code, by)


def check_units(prov, units):
    ready = ready_units(prov)
    force = {}
    if not isinstance(units, dict):
        raise GameError("فهرست نیرو معتبر نیست.")
    for k, n in units.items():
        if k not in UNITS or not isinstance(n, int) or isinstance(n, bool) or n < 0:
            raise GameError("تعداد یا نوع نیرو معتبر نیست.")
        if n > ready.get(k, 0):
            raise GameError(f"{UNITS[k]['name']}: نیروی آماده کافی نیست.")
        if n:
            force[k] = n
    if not force:
        raise GameError("هیچ نیرویی انتخاب نشده است.")
    return force


def move(state, code, src, dst, units):
    mp = world_map()["provinces"]
    s, d = state["prov"][src], state["prov"][dst]
    if s["o"] != code or src == dst:
        raise GameError("مبدأ یا مقصد معتبر نیست.")
    if d["o"] != code and not allied(state, code, d["o"]):
        raise GameError("فقط به خاک خود یا متحدان می‌توان نیرو فرستاد.")
    if d["o"] != code:
        raise GameError("استقرار در خاک متحد هنوز پشتیبانی نمی‌شود.")
    force = check_units(s, units)
    kinds = {UNITS[k]["kind"] for k in force}
    if "sea" in kinds:
        if not mp[dst]["co"]:
            raise GameError("مقصد کشتی باید ساحلی باشد.")
        if any(UNITS[k]["kind"] == "sea" and UNITS[k]["range"] < km(src, dst) for k in force):
            raise GameError("مقصد برای ناوگان بیش از حد دور است.")
    if kinds & {"land", "ad"} and dst not in mp[src]["adj"]:
        # Long redeployment: through your own connected land, or by sea with a ship.
        seen, queue = {src}, [src]
        while queue and dst not in seen:
            for j in mp[queue.pop()]["adj"]:
                if j not in seen and state["prov"][j]["o"] == code:
                    seen.add(j)
                    queue.append(j)
        by_sea = mp[src]["co"] and mp[dst]["co"] and km(src, dst) <= 2500 and \
            any(UNITS[k]["kind"] == "sea" for k in ready_units(s))
        if dst not in seen and not by_sea:
            raise GameError("مسیر زمینی یا دریایی تا مقصد وجود ندارد.")
    for k, n in force.items():
        add(s["u"], k, -n)
        add(d["u"], k, n)
        d["t"][k] = d["t"].get(k, 0) + n


# ---------------------------------------------------------------- economy
def pay(country, **cost):
    for r, v in cost.items():
        if country[r] < v:
            raise GameError(f"{RESOURCES[r]} کافی نیست.")
    for r, v in cost.items():
        country[r] -= v


def count(n):
    if not isinstance(n, int) or isinstance(n, bool) or not 1 <= n <= 100:
        raise GameError("تعداد باید بین ۱ تا ۱۰۰ باشد.")
    return n


def recruit(state, code, pid, unit, n):
    p = state["prov"][pid]
    if p["o"] != code:
        raise GameError("این استان متعلق به شما نیست.")
    if unit not in UNITS:
        raise GameError("یگان ناشناخته است.")
    u, n = UNITS[unit], count(n)
    if u["kind"] == "sea" and not world_map()["provinces"][pid]["co"]:
        raise GameError("کشتی فقط در استان ساحلی ساخته می‌شود.")
    pay(state["countries"][code], money=u["money"] * n, steel=u["steel"] * n, oil=u["oil"] * n)
    add(p["u"], unit, n)
    p["t"][unit] = p["t"].get(unit, 0) + n


def build(state, code, pid, what):
    p = state["prov"][pid]
    if p["o"] != code:
        raise GameError("این استان متعلق به شما نیست.")
    b = BUILDINGS.get(what)
    if not b:
        raise GameError("سازه ناشناخته است.")
    if p[b["key"]] >= b["max"]:
        raise GameError("به حداکثر رسیده است.")
    pay(state["countries"][code], money=b["money"], steel=b["steel"])
    p[b["key"]] = min(b["max"], p[b["key"]] + (10 if what == "infra" else 1))


def market(state, code, resource, side, lots):
    c, lots = state["countries"][code], count(lots)
    if not isinstance(resource, str) or resource not in BUY or side not in ("buy", "sell"):
        raise GameError("معامله معتبر نیست.")
    if side == "buy":
        pay(c, money=BUY[resource] * lots)
        c[resource] += 100 * lots
    else:
        pay(c, **{resource: 100 * lots})
        c["money"] += SELL[resource] * lots


def bundle(x):
    if not isinstance(x, dict):
        raise GameError("مقدار معتبر نیست.")
    out = {}
    for r, v in x.items():
        if r not in RESOURCES or not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 1_000_000:
            raise GameError("مقدار معتبر نیست.")
        if v:
            out[r] = v
    return out


def worth(b):
    return sum(v * {"money": 1, "oil": 1.0, "steel": 1.2, "food": 0.7}[r] for r, v in b.items())


def swap(state, a, b, give, want):
    ca, cb = state["countries"][a], state["countries"][b]
    for c, items in ((ca, give), (cb, want)):
        for r, v in items.items():
            if c[r] < v:
                raise GameError(f"{RESOURCES[r]} برای این معامله کافی نیست.")
    for r, v in give.items():
        ca[r] -= v
        cb[r] += v
    for r, v in want.items():
        cb[r] -= v
        ca[r] += v


def diplomacy(state, code, target, action, give=None, want=None):
    if target == code or target not in state["countries"] or not provinces_of(state, target):
        raise GameError("کشور هدف معتبر نیست.")
    me, other = state["countries"][code], state["countries"][target]
    if action == "war":
        declare_war(state, code, target)
        return "اعلان جنگ شد."
    if action == "improve":
        if at_war(state, code, target):
            raise GameError("در زمان جنگ ممکن نیست.")
        pay(me, money=60)
        change_relation(state, code, target, 8)
        return "روابط بهتر شد."
    if action == "break":
        if not allied(state, code, target):
            raise GameError("متحد نیستید.")
        state["allies"].remove(pair(code, target))
        change_relation(state, code, target, -30)
        log(state, f"💔 {cname(code)} اتحاد با {cname(target)} را لغو کرد.", code, target)
        return "اتحاد لغو شد."
    if action == "aid":
        items = bundle(give or {})
        if not items:
            raise GameError("مقدار کمک را وارد کنید.")
        if at_war(state, code, target):
            raise GameError("در زمان جنگ ممکن نیست.")
        swap(state, code, target, items, {})
        change_relation(state, code, target, min(20, int(worth(items) / 50)))
        log(state, f"🎁 {cname(code)} به {cname(target)} کمک فرستاد.", code, target)
        return "کمک ارسال شد."
    if action not in ("alliance", "peace", "trade"):
        raise GameError("عملیات دیپلماتیک ناشناخته است.")
    if action == "peace" and not at_war(state, code, target):
        raise GameError("در جنگ نیستید.")
    if action != "peace" and at_war(state, code, target):
        raise GameError("در زمان جنگ ممکن نیست.")
    if action == "alliance" and allied(state, code, target):
        raise GameError("از قبل متحد هستید.")
    offer = {"type": action, "from": code, "to": target, "t": state["tick"]}
    if action == "trade":
        offer["give"], offer["want"] = bundle(give or {}), bundle(want or {})
        if not offer["give"] and not offer["want"]:
            raise GameError("پیشنهاد تجاری خالی است.")
    if other["player"]:
        if any(o["from"] == code and o["to"] == target and o["type"] == action for o in state["offers"]):
            raise GameError("پیشنهاد قبلی هنوز در انتظار پاسخ است.")
        state["seq"] += 1
        offer["id"] = state["seq"]
        state["offers"].append(offer)
        return "پیشنهاد برای بازیکن ارسال شد."
    if ai_accepts(state, offer):
        apply_offer(state, offer)
        return "کشور مقابل پذیرفت ✅"
    return "کشور مقابل نپذیرفت ❌"


def ai_accepts(state, o):
    a, b = o["from"], o["to"]
    if o["type"] == "alliance":
        return relation(state, a, b) >= 40
    if o["type"] == "peace":
        mine = sum(power(p["u"]) for p in state["prov"] if p["o"] == b)
        theirs = sum(power(p["u"]) for p in state["prov"] if p["o"] == a)
        return theirs > mine * 0.6 or state["tick"] - state["wars"][pair(a, b)] > 20
    c = state["countries"][b]
    if any(c[r] < v for r, v in o["want"].items()):
        return False
    return worth(o["give"]) >= worth(o["want"]) * (1.15 - relation(state, a, b) / 500)


def drop_offers(state, code):
    state["offers"] = [o for o in state["offers"] if code not in (o["from"], o["to"])]


def apply_offer(state, o):
    a, b = o["from"], o["to"]
    if o["type"] != "peace" and at_war(state, a, b):
        raise GameError("در جنگ هستید.")
    if o["type"] == "peace" and not at_war(state, a, b):
        raise GameError("جنگی در جریان نیست.")
    if o["type"] == "alliance":
        if not allied(state, a, b):
            state["allies"].append(pair(a, b))
        change_relation(state, a, b, 20)
        log(state, f"🤝 {cname(a)} و {cname(b)} متحد شدند.", a, b)
    elif o["type"] == "peace":
        make_peace(state, a, b)
    else:
        swap(state, a, b, o["give"], o["want"])
        change_relation(state, a, b, 5)
        log(state, f"🚢 دادوستد میان {cname(a)} و {cname(b)} انجام شد.", a, b)


def answer(state, code, offer_id, accept):
    for o in state["offers"]:
        if o["id"] == offer_id and o["to"] == code:
            if accept:
                apply_offer(state, o)
            state["offers"].remove(o)
            return
    raise GameError("پیشنهاد پیدا نشد.")


def claim(state, code, account_id, username):
    if any(c["player"] == account_id for c in state["countries"].values()):
        raise GameError("شما در این سرور کشور دارید.")
    c = state["countries"].get(code)
    if not c or not provinces_of(state, code):
        raise GameError("این کشور در دسترس نیست.")
    if c["player"]:
        raise GameError("این کشور را بازیکن دیگری انتخاب کرده است.")
    # A newcomer starts from the classic opening stock and with no inherited wars.
    for k in [k for k in state["wars"] if code in k.split("|")]:
        state["wars"].pop(k)
    drop_offers(state, code)
    c.update(player=account_id, username=username, joined=state["tick"],
             money=2500, oil=980, steel=420, food=310, intel={})
    log(state, f"👤 {username} رهبری {cname(code)} را به دست گرفت.", code)


# ---------------------------------------------------------------- time
def income(state):
    """Per-country production and upkeep for one tick."""
    out = {}
    for p in state["prov"]:
        e = out.setdefault(p["o"], {"money": 40, "oil": 5, "steel": 2, "food": 10})
        eff = 0.3 + 0.7 * p["i"] / 100
        e["money"] += (4 * p["f"] + 0.3) * eff
        e["steel"] += 0.8 * p["f"] * eff
        e["oil"] += 3 * p["w"] * eff
        e["food"] += 2 * p["a"] * eff
        for k, n in p["u"].items():
            kind = UNITS[k]["kind"]
            e["money"] -= n * UNITS[k]["money"] * 0.003
            if k == "infantry":
                e["food"] -= n * 0.15
            elif kind != "ad":
                e["oil"] -= n * 0.3
    return out


def tick(state, rnd=None):
    rnd = rnd or random.Random()
    state["tick"] += 1
    for code, e in income(state).items():
        c = state["countries"][code]
        mood = 0.5 + c["stab"] / 150
        for r, v in e.items():
            c[r] = max(0, min(10_000_000, int(c[r] + (v * mood if v > 0 else v))))
        if c["food"] == 0 or c["money"] == 0:
            c["stab"] = max(10, c["stab"] - 2)
        elif c["stab"] < 75:
            c["stab"] += 1
        c["intel"] = {k: v for k, v in c["intel"].items() if v > state["tick"]}
    for p in state["prov"]:
        p["t"] = {}
        if p["i"] < 40:
            p["i"] += 1
    state["offers"] = [o for o in state["offers"] if state["tick"] - o["t"] < 144]
    run_ai(state, rnd)


def run_ai(state, rnd):
    """Controls only countries with no player."""
    mp = world_map()["provinces"]
    owned = {}
    for i, p in enumerate(state["prov"]):
        owned.setdefault(p["o"], []).append(i)
    codes = list(owned)
    rnd.shuffle(codes)
    for code in codes:
        c = state["countries"][code]
        if c["player"]:
            continue
        ids = owned[code]
        ids = [i for i in ids if state["prov"][i]["o"] == code]
        if not ids:
            continue
        foes = [e for e in enemies(state, code)]
        border = [i for i in ids if any(state["prov"][j]["o"] != code for j in mp[i]["adj"])]
        front = [i for i in border if any(state["prov"][j]["o"] in foes for j in mp[i]["adj"])]
        # Spend: army first in war, economy in peace.
        if foes or rnd.random() < 0.08:
            where = rnd.choice(front or border or ids)
            unit = rnd.choice(["infantry"] * 5 + ["artillery", "merkava", "merkava", "karrar", "thaad", "f5"])
            u = UNITS[unit]
            n = min(8 if foes else 2, c["money"] // (u["money"] * 2 or 1))
            if n > 0 and c["steel"] >= u["steel"] * n and c["oil"] >= u["oil"] * n:
                recruit(state, code, where, unit, n)
        elif rnd.random() < 0.05:
            what = rnd.choice(["factory", "farm", "well", "infra"])
            try:
                build(state, code, rnd.choice(ids), what)
            except GameError:
                pass
        if foes:
            attacks = 0
            for src in rnd.sample(front, len(front)):
                if attacks >= 3 or state["prov"][src]["o"] != code:
                    continue
                force = {k: n for k, n in ready_units(state["prov"][src]).items() if UNITS[k]["kind"] == "land"}
                if not force:
                    continue
                targets = [j for j in mp[src]["adj"] if state["prov"][j]["o"] != code
                           and war_active(state, code, state["prov"][j]["o"])]
                if not targets:
                    continue
                dst = min(targets, key=lambda j: power(state["prov"][j]["u"]))
                if power(force) > 1.3 * power(state["prov"][dst]["u"]):
                    attack(state, code, src, dst, force, rnd)
                    attacks += 1
            # Bring reserves towards the front.
            if front:
                rear = [i for i in ids if i not in front and ready_units(state["prov"][i])]
                for i in rnd.sample(rear, min(3, len(rear))):
                    force = {k: n for k, n in ready_units(state["prov"][i]).items() if UNITS[k]["kind"] == "land"}
                    if force:
                        try:
                            move(state, code, i, rnd.choice(front), force)
                        except GameError:
                            pass
            for foe in foes:
                if not at_war(state, code, foe) or state["tick"] - state["wars"][pair(code, foe)] < 30 \
                        or rnd.random() > 0.05:
                    continue
                if not state["countries"][foe]["player"]:
                    make_peace(state, code, foe)
                elif not any(o["from"] == code and o["to"] == foe for o in state["offers"]):
                    diplomacy(state, code, foe, "peace")
        elif border and rnd.random() < 0.002:
            near = {state["prov"][j]["o"] for i in border for j in mp[i]["adj"]} - {code}
            mine = sum(power(state["prov"][i]["u"]) for i in ids)
            for other in sorted(near):
                if relation(state, code, other) < -10 and not allied(state, code, other) \
                        and not protected(state, other) and owned.get(other) \
                        and mine > 2 * sum(power(state["prov"][i]["u"]) for i in owned[other]):
                    declare_war(state, code, other)
                    break


# ---------------------------------------------------------------- view
def view(state, account_id):
    """What one player is allowed to see (enemy armies are hidden by fog of war)."""
    mp = world_map()["provinces"]
    mine = next((k for k, c in state["countries"].items() if c["player"] == account_id), None)
    visible = set()
    if mine:
        friends = {mine} | {c for k in state["allies"] if mine in k.split("|") for c in k.split("|")}
        for i, p in enumerate(state["prov"]):
            if p["o"] in friends:
                visible.add(i)
                visible.update(mp[i]["adj"])
        visible.update(int(k) for k in state["countries"][mine]["intel"])
    codes = sorted(state["countries"])
    index = {c: n for n, c in enumerate(codes)}
    armies = {i: state["prov"][i]["u"] for i in visible if state["prov"][i]["u"]}
    me = None
    if mine:
        c = state["countries"][mine]
        e = income(state).get(mine, {})
        me = {"code": mine, "money": c["money"], "oil": c["oil"], "steel": c["steel"], "food": c["food"],
              "stab": c["stab"], "income": {k: int(v) for k, v in e.items()},
              "protect": max(0, PROTECT_TICKS - (state["tick"] - c["joined"])),
              "tired": {i: p["t"] for i, p in enumerate(state["prov"]) if p["o"] == mine and p["t"]},
              "offers": [o for o in state["offers"] if o["to"] == mine],
              "wars": enemies(state, mine),
              "allies": [x for k in state["allies"] if mine in k.split("|") for x in k.split("|") if x != mine],
              "relations": {x: relation(state, mine, x) for x in codes if x != mine}}
    return {"tick": state["tick"], "codes": codes, "owners": [index[p["o"]] for p in state["prov"]],
            "info": [[p["i"], p["f"], p["a"], p["w"], p["d"]] for p in state["prov"]],
            "armies": armies, "visible": sorted(visible), "me": me,
            "players": {k: c["username"] for k, c in state["countries"].items() if c["player"]},
            "log": [x for x in state["log"] if not mine or mine in x["c"]][-40:],
            "news": state["log"][-25:]}
