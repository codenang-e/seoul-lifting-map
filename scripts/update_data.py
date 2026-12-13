#!/usr/bin/env python3
"""울쎄라(멀츠)·써마지·세르프 공식 병원찾기에서 서울 병원을 모아 index.html의 데이터를 갱신한다.

데이터 한 줄 형식: [병원명, 구, 주소, 전화, 위도, 경도, 장비비트(1=울쎄라 2=써마지 4=세르프), 프라임여부]
표준 라이브러리만 사용한다. 실행: python3 scripts/update_data.py
"""
import datetime
import html
import json
import math
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INDEX = ROOT / "index.html"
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
        if k:
            keys.add(k)
            keys.add("".join(LETTERS.get(c) or DIGITS.get(c) or c for c in k))
    return keys


def digits(p):
    return re.sub(r"\D", "", p or "")


SPECIALTY = re.compile(r"(피부성형|피부과|성형외과|정형외과|재활의학과|피부|성형)")


def part_of(x, y):
    """x가 y의 앞이나 뒤에 붙어 있는지 (청담끌레어 ⊃ 끌레어). 진료과명을 뗀 핵심 이름이 3글자 이상일 때만 인정 (장성형외과 ⊄ 리엔장성형외과)"""
    cx, cy = SPECIALTY.sub("", x), SPECIALTY.sub("", y)
    return len(cx) >= 3 and cx != cy and (cy.startswith(cx) or cy.endswith(cx))


def match(a, b):
    """같은 병원으로 볼 근거의 강도: 0=이름 일치, 1=전화 일치, 2=이름 포함 관계, None=다른 병원"""
    if meters(a["pos"], b["pos"]) > 300:
        return None
    if a["keys"] & b["keys"]:
        return 0
    pa, pb = digits(a["phone"]), digits(b["phone"])
    if len(pa) >= 8 and pa == pb:
        return 1
    if any(part_of(x, y) or part_of(y, x) for x in a["keys"] for y in b["keys"]):
        return 2
    return None


def merge(rows):
    items = []
    for r in rows:
        r["pos"] = (to_float(r["lat"]), to_float(r["lng"]))
        if None in r["pos"]:
            print("좌표 없음, 건너뜀:", r["name"], r["addr"], file=sys.stderr)
            continue
        r["keys"] = name_keys(r["name"])
        items.append(r)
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
            if abs(a["pos"][0] - b["pos"][0]) > 0.003:  # 약 330m, 빠른 거르기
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
        gu = next((m.group(1) for x in g for m in [re.search(r"서울\S*\s+(\S+구)", x["addr"])] if m), "")
        out.append([
            first["name"], gu, first["addr"],
            next((x["phone"] for x in g if x["phone"]), ""),
            round(first["pos"][0], 6), round(first["pos"][1], 6),
            sum({x["bit"] for x in g}), 1 if any(x["prime"] for x in g) else 0,
        ])
    out.sort(key=lambda d: (d[1], d[0]))
    return out


# ---------- index.html 갱신 ----------
def old_counts(text):
    m = re.search(r"^const D=(\[.*\]);$", text, re.M)
    d = json.loads(m.group(1))
    return {b: sum(1 for x in d if x[6] & b) for b in (ULTHERA, THERMAGE, XERF)}


def main():
    text = INDEX.read_text(encoding="utf-8")
    prev = old_counts(text)
    sources = {ULTHERA: ("울쎄라", fetch_ulthera), XERF: ("세르프", fetch_xerf), THERMAGE: ("써마지", fetch_thermage)}
    rows = []
    for bit, (label, fn) in sources.items():
        got = fn()
        print(f"{label}: {len(got)}곳 (이전 지도 {prev[bit]}곳)")
        # 사이트 구조가 바뀌어 수집이 크게 실패하면 기존 데이터를 지키기 위해 중단
        if len(got) < prev[bit] * 0.6:
            sys.exit(f"{label} 수집 결과가 이전보다 너무 적어 중단합니다 ({len(got)} < {prev[bit]}의 60%). 사이트 구조 변경 여부를 확인하세요.")
        rows += got
    data = merge(rows)
    print(f"병합 후 {len(data)}곳")
    line = "const D=" + json.dumps(data, ensure_ascii=False, separators=(",", ":")) + ";"
    new = re.sub(r"^const D=\[.*\];$", lambda _: line, text, count=1, flags=re.M)
    # 병원 목록이 같아도 '수집일'은 오늘로 바꾼다 (매달 확인했다는 표시)
    today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).date().isoformat()
    new = re.sub(r"^const UPDATED='[\d-]+';", f"const UPDATED='{today}';", new, count=1, flags=re.M)
    if new == text:
        print("변경 없음")
        return
    INDEX.write_text(new, encoding="utf-8")
    print("index.html 갱신 완료:", today)


if __name__ == "__main__":
    main()
