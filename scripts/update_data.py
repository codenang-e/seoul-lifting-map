#!/usr/bin/env python3
"""울쎄라(멀츠)·써마지·세르프 공식 병원찾기에서 서울 병원을 모아 index.html 안의 병원 데이터를 갱신한다.

데이터 형식(index.html의 <script id="clinic-data"> 안): CLINICS={"updated": "YYYY-MM-DD", "clinics": [[병원명, 구, 주소, 전화, 위도, 경도, 장비비트(1=울쎄라 2=써마지 4=세르프), 프라임여부], ...]};
(데이터를 별도 파일로 두면 index.html만 따로 열거나 파일로 직접 열 때(file://) 불러오지 못하므로 index.html 안에 둔다)
써마지 공식 좌표는 여러 병원이 한 점에 몰려 있는 등 부정확해서, 같은 건물의 울쎄라·세르프 좌표를 빌리거나
주소로 좌표를 다시 구한다(OpenStreetMap Nominatim, 결과는 scripts/geocode_cache.json에 저장해 다음 달부터는 새 주소만 조회).
표준 라이브러리만 사용한다. 실행: python3 scripts/update_data.py
"""
import datetime
import html
import json
import math
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INDEX = ROOT / "index.html"
OLD_FILES = [ROOT / "clinics.js", ROOT / "clinics.json"]  # 예전에 데이터를 따로 두던 파일
DATA_RE = re.compile(r'(<script id="clinic-data">\n)(.*?)(</script>)', re.S)
GEOCACHE = ROOT / "scripts" / "geocode_cache.json"
UA = "Mozilla/5.0 (compatible; seoul-lifting-map-updater/1.0)"
ULTHERA, THERMAGE, XERF = 1, 2, 4


def http(url, data=None, headers=None):
    h = {"User-Agent": UA, **(headers or {})}
    req = urllib.request.Request(url, data=data, headers=h)
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read().decode("utf-8")


def in_seoul(addr):
    return addr.strip().startswith(("서울", "서울시", "서울특별시"))


# ---------- 수집 ----------
def fetch_ulthera():
    # 멀츠 병원찾기는 '울쎄라피 프라임'과 '울쎄라' 두 목록으로 나뉘어 있다
    out = []
    for cls, prime in (("200000979", True), ("5036100", False)):
        body = urllib.parse.urlencode({"lang_type": "kr", "page_num": "1", "search_class": cls, "search_area": "", "search_text": ""}).encode()
        page = http("https://merz.co.kr/wp-content/find-hospital.php", body, {"Content-Type": "application/x-www-form-urlencoded"})
        m = re.search(r"var STORE_MARKERS = (\[.*?\]);\s*\n", page, re.S)
        if not m:
            sys.exit("멀츠 병원찾기 페이지에서 병원 목록(STORE_MARKERS)을 찾지 못했습니다.")
        for h in json.loads(m.group(1)):
            out.append(dict(name=html.unescape(h["title"]).strip(), addr=(h.get("address") or "").strip(), phone=(h.get("tel") or "").strip(),
                            lat=h.get("lat"), lng=h.get("lng"), bit=ULTHERA, prime=prime))
    return [r for r in out if in_seoul(r["addr"])]


def fetch_thermage():
    body = json.dumps({"city": "서울권", "isDp": "Y", "searchVal": ""}).encode()
    d = json.loads(http("https://was.new-thermage.com/user/hospital", body, {"Content-Type": "application/json", "Origin": "https://www.thermage.co.kr", "Referer": "https://www.thermage.co.kr/"}))
    out = []
    for h in d["data"]:
        if h.get("useYN", "Y") != "Y":
            continue
        out.append(dict(name=h["hospitalName"].strip(), addr=(h.get("hospitalAddress") or "").strip(), phone=(h.get("phone") or "").strip(),
                        lat=h.get("latitude"), lng=h.get("longitude"), bit=THERMAGE, prime=False))
    return [r for r in out if in_seoul(r["addr"])]


def fetch_xerf():
    q = urllib.parse.urlencode({"sort": "name", "type": "", "area": "서울", "area2": "", "search": "", "page": 1})
    d = json.loads(http("https://www.xerf.kr/clinics.map/?" + q))
    out = []
    for h in d["locations"]:
        if h.get("is_delete") == "Y":
            continue
        lat, _, lng = (h.get("tmp2") or "").partition(",")
        out.append(dict(name=h["subject"].strip(), addr=(h.get("content") or "").strip(), phone=(h.get("tmp1") or "").strip(),
                        lat=lat, lng=lng, bit=XERF, prime=False))
    return [r for r in out if in_seoul(r["addr"])]


# ---------- 주소 ----------
ROAD = re.compile(r"(\S+구)\s+([가-힣A-Za-z0-9]+(?:로|길))\s*(\d+(?:-\d+)?)(?!\d)")


def addr_key(addr):
    """도로명 주소에서 '구|도로명|건물번호'를 뽑는다. 같으면 같은 건물. (지번 주소 등은 None)"""
    m = ROAD.search(addr or "")
    if not m:
        return None
    gu, road, num = m.groups()
    road = re.sub(r"(\d+)번길$", r"\1길", road)
    return f"{gu}|{road}|{num}"


# ---------- 좌표 보정 ----------
def load_cache():
    try:
        return json.loads(GEOCACHE.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def save_cache(cache):
    GEOCACHE.write_text(json.dumps(dict(sorted(cache.items())), ensure_ascii=False, indent=0) + "\n", encoding="utf-8")


_last_call = [0.0]


def geocode(key):
    """Nominatim으로 '서울특별시 구 도로명 건물번호'를 찾는다. 건물번호까지 일치한 결과만 쓴다 (도로만 찾은 결과는 버림)."""
    gu, road, num = key.split("|")
    q = urllib.parse.urlencode({"q": f"서울특별시 {gu} {road} {num}", "format": "jsonv2", "addressdetails": 1, "limit": 3, "countrycodes": "kr"})
    wait = 1.1 - (time.time() - _last_call[0])  # Nominatim 이용 정책: 초당 1회 이하
    if wait > 0:
        time.sleep(wait)
    _last_call[0] = time.time()
    try:
        res = json.loads(http("https://nominatim.openstreetmap.org/search?" + q, headers={"Accept-Language": "ko"}))
    except Exception as e:  # 네트워크 오류는 이번 달만 건너뛴다 (캐시에 남기지 않음)
        print("좌표 조회 실패:", key, repr(e), file=sys.stderr)
        return "error"
    for r in res:
        a = r.get("address", {})
        if a.get("house_number", "").split(",")[0].strip() == num and road in (a.get("road", "") + " " + r.get("display_name", "")):
            return [round(float(r["lat"]), 6), round(float(r["lon"]), 6)]
    return None


def repair_coords(rows):
    """써마지 좌표를 같은 건물의 울쎄라·세르프 좌표 → 주소 좌표 조회 순으로 바꾼다. 둘 다 없으면 원래 좌표를 둔다."""
    trusted = {}
    for r in rows:
        if r["bit"] != THERMAGE and r["akey"] and None not in r["pos"]:
            trusted.setdefault(r["akey"], r["pos"])
    cache = load_cache()
    stats = dict(borrowed=0, geocoded=0, kept=0)
    for r in rows:
        if r["bit"] != THERMAGE:
            continue
        k = r["akey"]
        if k and k in trusted:
            r["pos"] = trusted[k]
            stats["borrowed"] += 1
            continue
        if k and k not in cache:
            g = geocode(k)
            if g != "error":
                cache[k] = g
        g = cache.get(k) if k else None
        if g:
            r["pos"] = tuple(g)
            stats["geocoded"] += 1
        else:
            stats["kept"] += 1
    save_cache(cache)
    print("써마지 좌표 보정: 같은 건물 좌표 사용 {borrowed}곳, 주소로 조회 {geocoded}곳, 원래 좌표 유지 {kept}곳".format(**stats))


# ---------- 병합 ----------
def to_float(v):
    try:
        f = float(v)
        return f if math.isfinite(f) and f != 0 else None
    except (TypeError, ValueError):
        return None


def meters(a, b):
    t = math.pi / 180
    x = math.sin((b[0] - a[0]) * t / 2) ** 2 + math.cos(a[0] * t) * math.cos(b[0] * t) * math.sin((b[1] - a[1]) * t / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(x))


LETTERS = dict(zip("abcdefghijklmnopqrstuvwxyz", "에이 비 씨 디 이 에프 지 에이치 아이 제이 케이 엘 엠 엔 오 피 큐 알 에스 티 유 브이 더블유 엑스 와이 제트".split()))
DIGITS = dict(zip("0123456789", "영 일 이 삼 사 오 육 칠 팔 구".split()))


def norm(n):
    n = re.sub(r"[\s\-·.,/'\"]", "", n.lower().replace("&", "앤"))
    for w in ("의원", "clinic", "클리닉"):
        n = n.replace(w, "")
    return n


def name_keys(n):
    """병원명 비교용 키 집합: 괄호 안 별칭, 지점명을 뗀 이름, 영문·숫자를 한글 읽기로 바꾼 형태를 모두 포함 (BLS=비엘에스, 815=팔일오)"""
    base = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", n).strip()
    # 괄호 안은 'BLS', 'VS라인의원'처럼 별칭일 때만 쓴다 ('(신사동)', '(청담)' 같은 지역명은 제외)
    alias = [a for a in re.findall(r"\(([^)]*)\)", n) if re.search(r"[A-Za-z]|의원|피부과|성형외과", a)]
    variants = [base, re.sub(r"\s+(본점|\S{1,6}점)$", "", base)] + alias
    toks = base.split()
    if len(toks) >= 2:  # '대치 밴스의원' = '밴스의원 대치': 앞뒤에 붙은 짧은 지역명을 뗀 이름도 키로
        if len(toks[0]) <= 4 and "의원" not in toks[0]:
            variants.append(" ".join(toks[1:]))
        if len(toks[-1]) <= 4 and "의원" not in toks[-1]:
            variants.append(" ".join(toks[:-1]))
    keys = set()
    for v in variants:
        k = norm(v)
        # '러블리안 성형외과의원'에서 앞 단어를 떼면 '성형외과'만 남는다: 진료과명뿐인 키는 다른 병원과 겹치므로 쓰지 않는다
        if SPECIALTY.sub("", k):
            keys.add(k)
            keys.add("".join(LETTERS.get(c) or DIGITS.get(c) or c for c in k))
    return keys


def digits(p):
    return re.sub(r"\D", "", p or "")


SPECIALTY = re.compile(r"(피부성형|피부과|성형외과|정형외과|재활의학과|피부|성형)")


def cores(keys):
    """진료과명까지 뗀 핵심 이름 (온리프성형외과 = 온리프). 2글자 이상만"""
    return {c for c in (SPECIALTY.sub("", k) for k in keys) if len(c) >= 2}


def part_of(x, y):
    """x가 y의 앞이나 뒤에 붙어 있는지 (청담끌레어 ⊃ 끌레어). 진료과명을 뗀 핵심 이름이 3글자 이상일 때만 인정 (장성형외과 ⊄ 리엔장성형외과)"""
    cx, cy = SPECIALTY.sub("", x), SPECIALTY.sub("", y)
    return len(cx) >= 3 and cx != cy and (cy.startswith(cx) or cy.endswith(cx))


def match(a, b):
    """같은 병원으로 볼 근거의 강도: 0=이름 일치, 1=전화 일치 또는 진료과명만 다름, 2=이름 포함 관계, None=다른 병원
    같은 건물(도로명+건물번호 일치)이면 좌표가 멀어도 비교하고, 아니면 300m 안에서만 비교한다."""
    same_bldg = a["akey"] is not None and a["akey"] == b["akey"]
    d = meters(a["pos"], b["pos"])
    if d > 300 and not same_bldg:
        return None
    if a["keys"] & b["keys"]:
        return 0
    pa, pb = digits(a["phone"]), digits(b["phone"])
    if len(pa) >= 8 and pa == pb:
        return 1
    # '온리프성형외과의원' = '온리프의원': 진료과명만 다른 경우는 같은 건물이거나 50m 안일 때만 (드림성형외과 ≠ 드림피부과)
    if (same_bldg or d <= 50) and a["cores"] & b["cores"]:
        return 1
    if any(part_of(x, y) or part_of(y, x) for x in a["keys"] for y in b["keys"]):
        return 2
    return None


def merge(rows):
    items = []
    for r in rows:
        r["pos"] = (to_float(r["lat"]), to_float(r["lng"]))
        r["akey"] = addr_key(r["addr"])
        items.append(r)
    repair_coords(items)
    kept = []
    for r in items:
        if None in r["pos"]:
            print("좌표 없음, 건너뜀:", r["name"], r["addr"], file=sys.stderr)
            continue
        r["keys"] = name_keys(r["name"])
        r["cores"] = cores(r["keys"])
        kept.append(r)
    items = kept
    # 같은 브랜드 목록 안의 중복(예: 울쎄라피 프라임 + 울쎄라 목록에 모두 있는 병원)은 먼저 하나로
    parent = list(range(len(items)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    bits = [r["bit"] for r in items]
    edges = []
    for i, a in enumerate(items):
        for j in range(i + 1, len(items)):
            b = items[j]
            if abs(a["pos"][0] - b["pos"][0]) > 0.003 and (a["akey"] is None or a["akey"] != b["akey"]):  # 약 330m, 빠른 거르기
                continue
            s = match(a, b)
            if s is None:
                continue
            if a["bit"] == b["bit"] and s != 0:
                continue
            edges.append((s, meters(a["pos"], b["pos"]), i, j))
    # 근거가 강하고 가까운 쌍부터 묶되, 한 병원에 같은 브랜드가 두 번 들어가지 않게 한다
    for s, _, i, j in sorted(edges):
        ri, rj = find(i), find(j)
        if ri == rj:
            continue
        same_brand = items[i]["bit"] == items[j]["bit"]
        if not same_brand and bits[ri] & bits[rj]:
            continue
        parent[rj] = ri
        bits[ri] |= bits[rj]
    groups = {}
    for i in range(len(items)):
        groups.setdefault(find(i), []).append(items[i])
    out = []
    for g in groups.values():
        first = g[0]  # 수집 순서(울쎄라 → 세르프 → 써마지)가 우선
        pos = next((x["pos"] for x in g if x["bit"] != THERMAGE), first["pos"])  # 좌표는 울쎄라·세르프 쪽을 우선
        gu = next((m.group(1) for x in g for m in [re.search(r"서울\S*\s+(\S+구)", x["addr"])] if m), "")
        out.append([
            first["name"], gu, first["addr"],
            next((x["phone"] for x in g if x["phone"]), ""),
            round(pos[0], 6), round(pos[1], 6),
            sum({x["bit"] for x in g}), 1 if any(x["prime"] for x in g) else 0,
        ])
    out.sort(key=lambda d: (d[1], d[0]))
    return out


# ---------- index.html 안의 병원 데이터 갱신 ----------
def load_prev():
    m = DATA_RE.search(INDEX.read_text(encoding="utf-8"))
    if not m:
        sys.exit('index.html에서 <script id="clinic-data"> 블록을 찾지 못했습니다.')
    t = m.group(2)
    return json.loads(t[t.index("{"):t.rindex("}") + 1])


def dump(updated, clinics):
    """한 병원을 한 줄로 써서 git diff에서 추가·삭제된 병원이 바로 보이게 한다"""
    rows = ",\n".join(json.dumps(d, ensure_ascii=False, separators=(",", ":")) for d in clinics)
    return 'CLINICS={"updated":"%s","clinics":[\n%s\n]};\n' % (updated, rows)


def main():
    prev = load_prev()
    counts = {b: sum(1 for x in prev["clinics"] if x[6] & b) for b in (ULTHERA, THERMAGE, XERF)}
    sources = {ULTHERA: ("울쎄라", fetch_ulthera), XERF: ("세르프", fetch_xerf), THERMAGE: ("써마지", fetch_thermage)}
    rows = []
    for bit, (label, fn) in sources.items():
        got = fn()
        print(f"{label}: {len(got)}곳 (이전 지도 {counts[bit]}곳)")
        # 사이트 구조가 바뀌어 수집이 크게 실패하면 기존 데이터를 지키기 위해 중단
        if len(got) < counts[bit] * 0.6:
            sys.exit(f"{label} 수집 결과가 이전보다 너무 적어 중단합니다 ({len(got)} < {counts[bit]}의 60%). 사이트 구조 변경 여부를 확인하세요.")
        rows += got
    data = merge(rows)
    combos = {k: sum(1 for d in data if d[6] == k) for k in (7, 3, 5, 6, 1, 2, 4)}
    print(f"병합 후 {len(data)}곳 (이전 {len(prev['clinics'])}곳) · 조합별 {combos}")
    # 병원 목록이 같아도 '수집일'은 오늘로 바꾼다 (매달 확인했다는 표시)
    today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).date().isoformat()
    page = INDEX.read_text(encoding="utf-8")
    INDEX.write_text(DATA_RE.sub(lambda m: m.group(1) + dump(today, data) + m.group(3), page, count=1), encoding="utf-8")
    for f in OLD_FILES:
        if f.exists():
            f.unlink()
    print("index.html 병원 데이터 갱신 완료:", today)


if __name__ == "__main__":
    main()
