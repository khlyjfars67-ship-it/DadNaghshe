"""Builds static/map.json (geometry for the browser + province facts for the server)
from Natural Earth (public domain).
  1) mapshaper admin1.geojson -simplify 5% keep-shapes -o format=topojson quantization=20000 topo.json
  2) python build_map.py topo.json admin0.geojson ../static/map.json
"""
import json, math, sys
from collections import defaultdict

topo = json.load(open(sys.argv[1], encoding="utf-8"))
admin0 = json.load(open(sys.argv[2], encoding="utf-8"))
sx, sy = topo["transform"]["scale"]; tx, ty = topo["transform"]["translate"]

def decode(arc):
    x = y = 0; out = []
    for dx, dy in arc:
        x += dx; y += dy
        out.append((x * sx + tx, y * sy + ty))
    return out

arcs = [decode(a) for a in topo["arcs"]]
geoms = next(iter(topo["objects"].values()))["geometries"]

def project(lon, lat):  # equirectangular, 4000 x 2000
    return (round((lon + 180) * 4000 / 360, 1), round((90 - lat) * 2000 / 180, 1))

def ring_points(ring):
    pts = []
    for i in ring:
        part = arcs[i] if i >= 0 else arcs[~i][::-1]
        pts.extend(part if not pts else part[1:])
    return pts

countries = {}
for f in admin0["features"]:
    p = f["properties"]
    countries[p["ADM0_A3"]] = {"name": p.get("NAME_FA") or p.get("NAME"),
                               "pop": int(p.get("POP_EST") or 0), "gdp": int(p.get("GDP_MD") or 0)}

arc_users = defaultdict(set); provinces = []
for g in geoms:
    props = g["properties"]; a3 = props.get("adm0_a3")
    if a3 == "ATA" or not g.get("type"):
        continue
    polys = g["arcs"] if g["type"] == "MultiPolygon" else [g["arcs"]]
    pid = len(provinces); rings = []; best = (0, None)
    for poly in polys:
        for n, ring in enumerate(poly):
            for i in ring:
                arc_users[i if i >= 0 else ~i].add(pid)
            pts = ring_points(ring)
            if n == 0:
                area = abs(sum(a[0]*b[1]-b[0]*a[1] for a, b in zip(pts, pts[1:]))) / 2
                if area >= best[0]:
                    best = (area, pts)
            flat = []
            for lon, lat in pts:
                flat.extend(project(lon, lat))
            if len(flat) >= 6:
                rings.append(flat)
    lon, lat = props.get("longitude"), props.get("latitude")
    if lon is None or lat is None:
        lon = sum(p[0] for p in best[1]) / len(best[1]); lat = sum(p[1] for p in best[1]) / len(best[1])
    if a3 not in countries:
        countries[a3] = {"name": props.get("admin") or a3, "pop": 0, "gdp": 0}
    provinces.append({"n": props.get("name_fa") or props.get("name") or countries[a3]["name"], "c": a3,
                      "lon": round(lon, 3), "lat": round(lat, 3), "a": round(best[0] * math.cos(math.radians(lat)), 3),
                      "xy": list(project(lon, lat)), "r": rings, "adj": set(), "co": 0})

for users in arc_users.values():
    if len(users) == 1:
        provinces[next(iter(users))]["co"] = 1
    for a in users:
        provinces[a]["adj"].update(users - {a})
for p in provinces:
    p["adj"] = sorted(p["adj"])

used = {p["c"] for p in provinces}
out = {"countries": {k: v for k, v in countries.items() if k in used}, "provinces": provinces}
json.dump(out, open(sys.argv[3], "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
print(len(provinces), "provinces", len(used), "countries", sum(p["co"] for p in provinces), "coastal")
