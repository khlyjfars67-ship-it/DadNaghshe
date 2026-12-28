"""Unit and building catalogue. Edit the numbers here to rebalance the game."""


def U(name, kind, cls, atk, hp, money, steel=0, oil=0, rng=0, note=""):
    return {"name": name, "kind": kind, "cls": cls, "atk": atk, "hp": hp, "money": money,
            "steel": steel, "oil": oil, "range": rng, "note": note}


# kind: land / air / drone / recon / sea / ad
UNITS = {
    "infantry": U("پیاده‌نظام", "land", "inf", 4, 10, 30, 0, 0, note="ارزان؛ برای اشغال و دفاع"),
    "artillery": U("توپخانه", "land", "art", 14, 8, 110, 20, 0, note="قوی علیه پیاده و سازه"),
    "merkava": U("تانک مرکاوا", "land", "tank", 10, 30, 180, 20, 5),
    "karrar": U("تانک کرار", "land", "tank", 20, 34, 240, 30, 8),
    "zolfaghar": U("تانک ذوالفقار", "land", "tank", 50, 42, 340, 45, 10),
    "mq1": U("پهپاد شناسایی MQ-1", "recon", "drone", 0, 4, 110, 5, 5, 1500, "شناسایی نیروهای دشمن"),
    "mq9": U("پهپاد شناسایی MQ-9", "recon", "drone", 0, 6, 160, 8, 6, 2500, "شناسایی دوربرد"),
    "lucas": U("پهپاد تهاجمی لوکاس", "drone", "drone", 20, 5, 190, 10, 8, 1200, "مناسب زیرساخت"),
    "shahed": U("پهپاد شاهد", "drone", "drone", 50, 6, 260, 15, 10, 1500),
    "saeqeh": U("جنگنده صاعقه", "air", "air", 5, 14, 200, 25, 15, 1000),
    "f5": U("جنگنده F-5", "air", "air", 10, 15, 240, 30, 15, 1100),
    "f22": U("جنگنده F-22", "air", "air", 20, 30, 420, 50, 25, 1600, "مانورپذیری بالا"),
    "f35": U("جنگنده F-35", "air", "air", 30, 28, 480, 60, 25, 1600, "پنهان‌کار"),
    "azarakhsh": U("جنگنده آذرخش", "air", "air", 60, 24, 520, 60, 30, 1400, "می‌تواند یک ساختمان را کامل نابود کند"),
    "frigate": U("ناوچه", "sea", "sea", 18, 40, 350, 80, 20, 2500, "حمل نیرو در حمله‌ی دریایی"),
    "destroyer": U("ناوشکن", "sea", "sea", 40, 70, 700, 160, 40, 3000),
    "submarine": U("زیردریایی", "sea", "sea", 45, 40, 600, 120, 30, 3000, "قوی علیه کشتی"),
    "bavar": U("سامانه باور", "ad", "ad", 2, 10, 180, 20, note="رهگیری پهپاد شناسایی ۵۰٪"),
    "khordad": U("سامانه خرداد", "ad", "ad", 2, 12, 240, 25, note="رهگیری حتمی پهپاد شناسایی"),
    "thaad": U("سامانه تاد", "ad", "ad", 2, 14, 300, 30, note="پهپاد، F-5، صاعقه ۵۰٪"),
    "patriot": U("سامانه پاتریوت", "ad", "ad", 2, 16, 360, 40, note="پهپاد، F-5، صاعقه حتمی"),
    "irondome": U("گنبد آهنین", "ad", "ad", 2, 16, 390, 40, note="+ F-22 با ۵۰٪"),
    "s500": U("سامانه S-500", "ad", "ad", 2, 20, 520, 60, note="پهپاد، F-5، صاعقه، F-22 حتمی"),
}

_drones = ["mq1", "mq9", "lucas", "shahed"]
_light = _drones + ["f5", "saeqeh"]
# Chance that one air-defence battery downs one attacker (each battery fires once per raid).
INTERCEPT = {
    "bavar": {k: 0.5 for k in ("mq1", "mq9")},
    "khordad": {k: 1.0 for k in ("mq1", "mq9")},
    "thaad": {k: 0.5 for k in _light},
    "patriot": {k: 1.0 for k in _light},
    "irondome": dict({k: 1.0 for k in _light}, f22=0.5),
    "s500": dict({k: 1.0 for k in _light}, f22=1.0),
}

# (attacker class, defender class) damage multipliers
COUNTER = {("tank", "inf"): 1.3, ("art", "inf"): 1.3, ("inf", "art"): 1.4, ("air", "tank"): 1.5,
           ("sea", "sea"): 1.1, ("air", "sea"): 1.2, ("art", "tank"): 0.8, ("inf", "tank"): 0.8}

BUILDINGS = {
    "factory": {"name": "کارخانه", "key": "f", "max": 30, "money": 400, "steel": 50},
    "farm": {"name": "مزرعه", "key": "a", "max": 20, "money": 150, "steel": 10},
    "well": {"name": "چاه نفت", "key": "w", "max": 20, "money": 300, "steel": 40},
    "fort": {"name": "استحکامات", "key": "d", "max": 3, "money": 250, "steel": 60},
    "infra": {"name": "زیرساخت (+۱۰)", "key": "i", "max": 100, "money": 100, "steel": 10},
}

RESOURCES = {"money": "پول", "oil": "نفت", "steel": "صنعت", "food": "غذا"}
# Global market, per 100 units. Selling is always cheaper than buying (no money loops).
BUY = {"oil": 120, "steel": 150, "food": 90}
SELL = {"oil": 70, "steel": 90, "food": 50}
