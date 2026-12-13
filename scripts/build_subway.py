#!/usr/bin/env python3
"""OpenStreetMap(Overpass)에서 서울·수도권 전철 노선과 역을 받아 subway.json을 만든다.

출력 형식 (지도에서 노선별 색으로 그리기 위한 최소 데이터):
  {"lines": [{"ko": "2호선", "en": "Line 2", "c": "#00A23F", "p": [[[lat,lng],...], ...]}, ...],
   "stations": [["강남", "Gangnam", "江南", "江南", lat, lng], ...]}
표준 라이브러리만 사용한다. 실행: python3 scripts/build_subway.py
"""
import json
import math
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "subway.json"
BBOX = (37.40, 126.75, 37.72, 127.22)  # 서울 + 경계 약간
SERVERS = ["https://maps.mail.ru/osm/tools/overpass/api/interpreter", "https://overpass-api.de/api/interpreter"]
QUERY = f"""[out:json][timeout:180];
relation["route"~"^(subway|light_rail|train|monorail)$"]["colour"]["network"!~"코레일|KTX"]({BBOX[0]},{BBOX[1]},{BBOX[2]},{BBOX[3]})->.r;
.r out body;
.r >> -> .m;
way.m["railway"]({BBOX[0]},{BBOX[1]},{BBOX[2]},{BBOX[3]});
out geom;
node["railway"="station"]({BBOX[0]},{BBOX[1]},{BBOX[2]},{BBOX[3]});
out;
"""


def overpass():
    last = None
    for attempt in range(6):
        url = SERVERS[attempt % len(SERVERS)]
        try:
            req = urllib.request.Request(url, data=urllib.parse.urlencode({"data": QUERY}).encode(), headers={"User-Agent": "seoul-lifting-map/1.0"})
            with urllib.request.urlopen(req, timeout=240) as r:
                body = r.read().decode("utf-8")
            if body.lstrip().startswith("{"):
                return json.loads(body)
            last = body[:200]
        except Exception as e:  # 서버 혼잡 시 다른 서버로 재시도
            last = repr(e)
        time.sleep(10 * (attempt + 1))
    sys.exit("Overpass 응답 실패: " + str(last))


def simplify(pts, tol=0.00004):
    """Douglas-Peucker (약 4m)"""
    if len(pts) < 3:
        return pts
    a, b = pts[0], pts[-1]
    dx, dy = b[0] - a[0], b[1] - a[1]
    n = math.hypot(dx, dy) or 1e-12
    i, dmax = 0, -1
    for k in range(1, len(pts) - 1):
        d = abs(dy * (pts[k][0] - a[0]) - dx * (pts[k][1] - a[1])) / n
        if d > dmax:
            i, dmax = k, d
    if dmax <= tol:
        return [a, b]
    return simplify(pts[: i + 1], tol)[:-1] + simplify(pts[i:], tol)


RENAME = {  # OSM 이름 → 지도에 보일 짧은 이름 (ko, en)
    "인천국제공항철도": ("공항철도", "AREX"),
    "수도권 광역급행철도 A선": ("GTX-A", "GTX-A"),
    "서울 경전철 신림선": ("신림선", "Sillim Line"),
    "우이신설선": ("우이신설선", "Ui-Sinseol Line"),
    "김포 골드라인": ("김포골드라인", "Gimpo Goldline"),
    "인천 도시철도 2호선": ("인천 2호선", "Incheon Line 2"),
}


def line_names(tags):
    ref = (tags.get("ref") or "").strip()
    full = (tags.get("name:ko") or tags.get("name") or "").split(":")[0].strip()
    for k, v in RENAME.items():
        if full.startswith(k):
            return v
    if "인천" in (tags.get("network") or "") + full and re.fullmatch(r"\d+", ref):
        return f"인천 {ref}호선", f"Incheon Line {ref}"
    if re.fullmatch(r"\d+", ref):
        return f"{ref}호선", f"Line {ref}"
    ko = re.sub(r"^(수도권 전철|서울 지하철|서울 도시철도|수도권 광역전철)\s*", "", full)
    ko = re.sub(r"\s*(급행|특급|직통|일반열차|직통열차)$", "", ko).strip()
    en = (tags.get("name:en") or "").split(":")[0].strip()
    en = re.sub(r"^(Seoul Metropolitan Subway|Seoul Subway|Seoul Metro)\s*", "", en)
    en = re.sub(r"\s*(Express|Rapid)$", "", en).strip() or ko
    return ko, en


def main():
    d = overpass()
    rels = [e for e in d["elements"] if e["type"] == "relation"]
    ways = {e["id"]: e for e in d["elements"] if e["type"] == "way"}
    nodes = [e for e in d["elements"] if e["type"] == "node"]
    print(f"노선 관계 {len(rels)}개, 선로 {len(ways)}개, 역 {len(nodes)}개")

    lines = {}  # colour -> {"ko","en","c","ways":set}
    for r in rels:
        t = r.get("tags", {})
        colour = (t.get("colour") or "").strip()
        if not re.fullmatch(r"#[0-9A-Fa-f]{6}", colour):
            continue
        ko, en = line_names(t)
        if not ko:
            continue
        ln = lines.setdefault(colour.upper(), {"ko": ko, "en": en, "c": colour.upper(), "ways": set()})  # 노선별 색이 고유하므로 색으로 묶는다
        for m in r.get("members", []):
            if m["type"] == "way" and m["ref"] in ways and m.get("role", "") in ("", "forward", "backward"):
                ln["ways"].add(m["ref"])
    out_lines = []
    for ln in sorted(lines.values(), key=lambda x: (not x["ko"][0].isdigit(), len(x["ko"]), x["ko"])):
        paths = []
        for wid in sorted(ln["ways"]):
            g = ways[wid].get("geometry") or []
            pts = [(round(p["lat"], 5), round(p["lon"], 5)) for p in g if p]
            if len(pts) >= 2:
                paths.append([list(p) for p in simplify(pts)])
        if paths:
            out_lines.append({"ko": ln["ko"], "en": ln["en"], "c": ln["c"], "p": paths})

    stations, seen = [], set()
    for n in nodes:
        t = n.get("tags", {})
        if t.get("station") not in ("subway", "light_rail", "train", "monorail") and t.get("subway") != "yes":
            continue
        ko = t.get("name:ko") or t.get("name")
        if not ko:
            continue
        ko = re.sub(r"역$", "", ko)
        key = (ko, round(n["lat"], 3), round(n["lon"], 3))
        if key in seen:
            continue
        seen.add(key)
        en = re.sub(r"\s+Station$", "", t.get("name:en") or "")
        ja = re.sub(r"[（(][^)）]*[)）]|駅$", "", t.get("name:ja") or "").strip()  # 읽는 법 괄호 제거
        zh = re.sub(r"站$", "", t.get("name:zh-Hans") or t.get("name:zh") or "")
        stations.append([ko, en, ja, zh, round(n["lat"], 5), round(n["lon"], 5)])

    if len(out_lines) < 10 or len(stations) < 200:
        sys.exit(f"결과가 너무 적어 저장하지 않습니다 (노선 {len(out_lines)}, 역 {len(stations)})")
    OUT.write_text(json.dumps({"lines": out_lines, "stations": stations}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"subway.json 저장: 노선 {len(out_lines)}개, 역 {len(stations)}개, {OUT.stat().st_size // 1024}KB")
    for ln in out_lines:
        print(f"  {ln['ko']:<12} {ln['en']:<24} {ln['c']}")


if __name__ == "__main__":
    main()
