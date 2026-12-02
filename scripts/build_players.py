#!/usr/bin/env python3
"""🔍 선수 검색 — 인덱스와 대표 프로필 파일을 만든다.

만드는 파일
  data/players-index.json     이름·소속·리그·종목·포지션·사진 — 앱이 즉시 검색하는 명단
  data/players-featured.json  손흥민 외 9명의 상세 프로필(소개·경력·수상·기록)

원칙
  * 새로 만드는 요청은 적게, 이미 받아 둔 파일을 먼저 쓴다.
    - data/leaders.json(5분마다 갱신되는 선수 순위) → 사진·한국어 팀 이름·포지션이 다 있다
    - ESPN 구단 명단(로스터) → 이름만으로는 찾기 어려운 선수를 넓게 채운다
    - KBL 선수 명단(622명) · KBO 등록 현황 → 국내 리그
  * 한 소스가 막혀도(해외 IP 차단 등) 나머지로 만들고, 예전 인덱스에 있던 선수는 잃지 않는다.
  * 앱이 검색으로 여는 상세 화면은 index 의 a(ESPN id)·g(리그 경로)로 실시간 조회한다.

실행
  python3 scripts/build_players.py          # 지금 다시 만들기
  fetch_espn.py 안에서 하루 한 번(20시간 지나면) 부른다.
"""
from __future__ import annotations

import io
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

# 사진 방향(EXIF orientation)을 픽셀에 적용하려면 Pillow 가 필요하다.
# 수집 서버에 Pillow 가 없어도 나머지 인덱스 만들기는 그대로 돌아가게 둔다.
try:
    from PIL import Image, ImageOps
except Exception:  # noqa: BLE001
    Image = ImageOps = None

KST = timezone(timedelta(hours=9))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
SITE = "https://site.web.api.espn.com/apis/site/v2/sports"
INDEX_NAME = "players-index.json"
FEATURED_NAME = "players-featured.json"

MAX_PER_TEAM = 30          # 로스터에서 담을 선수 수(포지션 묶음마다 골고루 — 아래 _sample_athletes)
MAX_PER_LEAGUE = 520       # 리그 하나에서 담을 상한
MAX_TOTAL = 7000           # 인덱스 전체 상한(파일이 너무 커지지 않게)
INDEX_TTL_HOURS = 20       # 이 시간이 지나면 다시 만든다

# ESPN 로스터를 받을 리그 — (ESPN 경로, 리그 이름, 종목)
ROSTER_LEAGUES = [
    ("baseball/mlb", "MLB", "야구"),
    ("basketball/nba", "NBA", "농구"),
    ("soccer/eng.1", "프리미어리그", "축구"),
    ("soccer/esp.1", "라리가", "축구"),
    ("soccer/ita.1", "세리에A", "축구"),
    ("soccer/ger.1", "분데스리가", "축구"),
    ("soccer/fra.1", "리그1", "축구"),
    ("soccer/ned.1", "에레디비시", "축구"),
    ("soccer/por.1", "프리메이라", "축구"),
    ("soccer/tur.1", "튀르키예 쉬페르리그", "축구"),
    ("soccer/uefa.champions", "챔피언스리그", "축구"),
    ("soccer/usa.1", "MLS", "축구"),
]

# 한국 구단 이름 (KBO 등록 현황 표의 짧은 이름 → 정식 이름)
KBO_TEAMS = {
    "삼성": "삼성 라이온즈", "KT": "KT 위즈", "KIA": "KIA 타이거즈", "LG": "LG 트윈스",
    "두산": "두산 베어스", "SSG": "SSG 랜더스", "롯데": "롯데 자이언츠", "NC": "NC 다이노스",
    "한화": "한화 이글스", "키움": "키움 히어로즈",
}
SPORT_KO = {"baseball": "야구", "basketball": "농구", "soccer": "축구", "football": "미식축구"}
# 수집기 leaders.json 은 앱의 탭 이름(해외야구·해외축구…)을 쓰므로 선수 검색에서는 4종목으로 줄인다
SPORT_NORM = {"해외야구": "야구", "해외축구": "축구", "해외농구": "농구", "미국축구": "미식축구",
              "야구": "야구", "축구": "축구", "농구": "농구", "미식축구": "미식축구", "배구": "배구"}
POS_KO = {
    "Pitchers": "투수", "Catchers": "포수", "Infielders": "내야수", "Outfielders": "외야수",
    "Designated Hitter": "지명타자", "Starting Pitcher": "선발투수", "Relief Pitcher": "불펜투수",
    "Goalkeeper": "골키퍼", "Defender": "수비수", "Midfielder": "미드필더", "Forward": "공격수",
    "Guard": "가드", "Center": "센터", "Forward-Center": "포워드",
    "Point Guard": "포인트가드", "Shooting Guard": "슈팅가드", "Small Forward": "스몰포워드",
    "Power Forward": "파워포워드",
}


def now_kst() -> datetime:
    return datetime.now(KST)


def read_json(name: str, default=None):
    try:
        with open(os.path.join(DATA_DIR, name), encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return default


def write_json(name: str, obj) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    path = os.path.join(DATA_DIR, name)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def http_json(url: str, headers: dict | None = None, timeout: int = 20):
    h = {"User-Agent": UA}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return json.loads(res.read())


def http_text(url: str, headers: dict | None = None, timeout: int = 25) -> str:
    h = {"User-Agent": UA}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return res.read().decode("utf-8", "ignore")


# ══ 사진 — 항상 정방향으로 저장한다 ══════════════════════════════════
PHOTO_DIR = os.path.join(ROOT, "assets", "players")
PHOTO_MAX_W = 800


def http_bytes(url: str, headers: dict | None = None, timeout: int = 40) -> bytes:
    h = {"User-Agent": UA}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return res.read()


def save_photo(raw: bytes, name: str, max_w: int = PHOTO_MAX_W, quality: int = 88) -> str:
    """내려받은 사진을 EXIF 방향을 픽셀에 적용해 정방향으로 저장한다.

    · ImageOps.exif_transpose() 로 orientation(274) 태그를 실제 회전으로 바꾸고
    · 태그 없이 다시 저장하므로 브라우저마다 다르게 보이는 일이 없다.
    Pillow 가 없으면 원본 그대로 저장한다(수집이 멈추지 않게).
    """
    os.makedirs(PHOTO_DIR, exist_ok=True)
    path = os.path.join(PHOTO_DIR, name)
    if Image is None:
        with open(path, "wb") as f:
            f.write(raw)
        return path
    im = ImageOps.exif_transpose(Image.open(io.BytesIO(raw)))
    if im.mode not in ("RGB", "L"):
        im = im.convert("RGB")
    if im.width > max_w:
        im = im.resize((max_w, round(im.height * max_w / im.width)), Image.LANCZOS)
    if name.lower().endswith(".png"):
        im.save(path, "PNG", optimize=True)
    else:
        im.save(path, "JPEG", quality=quality, optimize=True)
    return path


def download_photo(url: str, name: str, max_w: int = PHOTO_MAX_W) -> str:
    """사진을 내려받아 정방향으로 저장한다. (새 선수 사진을 넣을 때 이 함수를 쓴다)"""
    return save_photo(http_bytes(url), name, max_w=max_w)


def normalize_player_photos() -> int:
    """assets/players 의 사진에 남은 EXIF 방향 태그를 실제 회전으로 바꿔 저장한다.

    이미 정방향인 사진은 건드리지 않는다. 김도영 사진처럼 태그 없이 물리적으로
    돌아가 있던 사진은 2026-11-30 에 한 번 바로잡아 두었다.
    """
    if Image is None or not os.path.isdir(PHOTO_DIR):
        return 0
    fixed = 0
    for fn in sorted(os.listdir(PHOTO_DIR)):
        if not fn.lower().endswith((".jpg", ".jpeg", ".png")):
            continue
        path = os.path.join(PHOTO_DIR, fn)
        try:
            im = Image.open(path)
            if (im.getexif() or {}).get(274, 1) in (None, 1):
                continue
            im = ImageOps.exif_transpose(im)
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            if fn.lower().endswith(".png"):
                im.save(path, "PNG", optimize=True)
            else:
                im.save(path, "JPEG", quality=92, optimize=True)
            fixed += 1
        except Exception:  # noqa: BLE001
            continue
    return fixed


def clean(v):
    if v is None:
        return ""
    return re.sub(r"\s+", " ", str(v)).strip()


# ══ 한글 이름 사전 ═════════════════════════════════════════════════
# ESPN 은 영어 이름만 준다. 아이가 한글로 검색해도 바로 찾도록
# scripts/players_ko.json (ESPN 표기 → 한글 이름)을 읽어 n 을 바꾸고 영어 이름은 e 에 남긴다.
_KO_CACHE: dict[str, str] | None = None

def _name_norm(v: str) -> str:
    import unicodedata
    s = unicodedata.normalize("NFKD", str(v or ""))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^0-9a-z\uac00-\ud7a3]", "", s.lower())


def ko_names() -> dict[str, str]:
    global _KO_CACHE
    if _KO_CACHE is not None:
        return _KO_CACHE
    out = {}
    try:
        with open(os.path.join(ROOT, "scripts", "players_ko.json"), encoding="utf-8") as f:
            raw = json.load(f)
        for k, v in raw.items():
            if k.startswith("_") or not v:
                continue
            out[_name_norm(k)] = clean(v)
    except Exception as exc:  # noqa: BLE001
        print(f"  한글 이름 사전을 읽지 못했어요: {exc}", flush=True)
    _KO_CACHE = out
    return out


def korean_name(name: str) -> str:
    return ko_names().get(_name_norm(name), "")


def entry(**kw) -> dict:
    """빈 값을 뺀 짧은 키의 인덱스 한 줄."""
    out = {}
    for k, v in kw.items():
        v = clean(v)
        if v:
            out[k] = v
    return out


def team_ko_maps() -> dict:
    """리그별 팀 약어 → 한국어 (앱의 ko-teams.json + 수집기의 사전)."""
    maps = {"byLeague": {}, "flat": {}}
    try:
        ko = read_json("ko-teams.json", {}) or {}
        maps["byLeague"] = ko.get("byLeague") or {}
    except Exception:  # noqa: BLE001
        pass
    try:
        sys.path.insert(0, os.path.join(ROOT, "scripts"))
        import fetch_espn  # noqa: PLC0415  (상수 사전만 쓴다)
        maps["flat"] = dict(getattr(fetch_espn, "TEAMS_KO", {}) or {})
    except Exception:  # noqa: BLE001
        pass
    return maps


def ko_team(abbr: str, espn_path: str, maps: dict) -> str:
    abbr = (abbr or "").upper()
    for key in (espn_path, espn_path.replace("soccer/", "soccer/")):
        hit = (maps["byLeague"].get(key) or {}).get(abbr)
        if hit:
            return hit
    return maps["flat"].get(abbr) or ""


# ══ 소스 1 — 이미 모아 둔 선수 순위(leaders.json) ═════════════════════
def from_leaders() -> list[dict]:
    d = read_json("leaders.json", {}) or {}
    out, seen = [], set()
    for lg in d.get("leagues") or []:
        for cat in lg.get("categories") or []:
            for row in cat.get("rows") or []:
                aid = str(row.get("id") or "")
                key = ("a", aid) if aid else ("n", clean(row.get("player")) + lg.get("name", ""))
                if key in seen:
                    continue
                seen.add(key)
                name = clean(row.get("player"))
                ko = korean_name(name)
                out.append(entry(
                    n=ko or name, e=name if ko else "", t=row.get("team"), l=lg.get("name"),
                    s=SPORT_NORM.get(lg.get("sport"), lg.get("sport")), p=row.get("position"), a=aid,
                    h=row.get("photo"), j=row.get("jersey"), c=row.get("citizenship"),
                    ht=f'{row.get("height")}cm' if row.get("height") else "",
                    w=f'{row.get("weight")}kg' if row.get("weight") else "",
                ))
    return out


# ══ 소스 2 — ESPN 구단 명단 ═══════════════════════════════════════════
def _flatten(athletes: list) -> list[dict]:
    """MLB·NFL 명단은 포지션 묶음(items)으로 오고, NBA·축구는 평평하게 온다."""
    out = []
    for a in athletes or []:
        if isinstance(a, dict) and isinstance(a.get("items"), list):
            pos = a.get("position") or ""
            for p in a["items"]:
                if isinstance(p, dict):
                    out.append({**p, "groupPosition": pos})
        elif isinstance(a, dict):
            out.append(a)
    return out


def _sample_athletes(athletes: list[dict], limit: int) -> list[dict]:
    """로스터를 포지션 묶음마다 돌아가며 담는다.

    ESPN 축구 로스터는 GK·DF·MF·FW 순서라 앞에서 limit 명만 자르면 공격수가 통째로 빠진다
    (2026-12 사용자 지적: 르로이 사네·마테우스 쿠냐를 찾을 수 없음).
    """
    if len(athletes) <= limit:
        return athletes
    buckets: dict[str, list[dict]] = {}
    for a in athletes:
        pos = a.get("groupPosition") or ""
        if not pos:
            p = a.get("position")
            pos = (p.get("abbreviation") if isinstance(p, dict) else str(p or "")) or "?"
        buckets.setdefault(str(pos), []).append(a)
    if len(buckets) <= 1:
        return athletes[:limit]
    out: list[dict] = []
    idx = 0
    while len(out) < limit:
        added = False
        for pos in buckets:
            if idx < len(buckets[pos]):
                out.append(buckets[pos][idx])
                added = True
                if len(out) >= limit:
                    break
        if not added:
            break
        idx += 1
    return out


def _team_players(espn_path: str, league_name: str, sport: str, team: dict, maps: dict) -> list[dict]:
    tid = str(team.get("id"))
    abbr = team.get("abbreviation") or ""
    tname = ko_team(abbr, espn_path, maps) or team.get("displayName") or team.get("name") or ""
    try:
        d = http_json(f"{SITE}/{espn_path}/teams/{tid}/roster", timeout=20)
    except Exception:  # noqa: BLE001
        return []
    out = []
    for p in _sample_athletes(_flatten(d.get("athletes") or []), MAX_PER_TEAM):
        name = p.get("displayName") or p.get("fullName") or ""
        if not name:
            continue
        ko = korean_name(name)
        pos = p.get("position")
        if isinstance(pos, dict):
            pos = pos.get("abbreviation") or pos.get("displayName") or ""
        pos = POS_KO.get(p.get("groupPosition") or "", "") or POS_KO.get(str(pos), "") or str(pos or "")
        hs = p.get("headshot")
        hs = hs.get("href") if isinstance(hs, dict) else ""
        # 상세(생년월일·키·몸무게·국적)는 앱이 선수를 열 때 ESPN에서 바로 받으므로
        # 인덱스에는 검색에 필요한 것만 담는다(파일 크기를 줄인다).
        out.append(entry(
            n=ko or name, e=name if ko else "", t=tname, l=league_name, s=sport, p=pos,
            a=str(p.get("id") or ""), g=espn_path, h=hs,
        ))
    return out


def from_rosters(maps: dict, budget_s: float = 150.0) -> list[dict]:
    start = time.time()
    out: list[dict] = []
    jobs: list[tuple] = []
    for espn_path, league_name, sport in ROSTER_LEAGUES:
        try:
            d = http_json(f"{SITE}/{espn_path}/teams", timeout=20)
            teams = [t.get("team") or {} for t in
                     ((d.get("sports") or [{}])[0].get("leagues") or [{}])[0].get("teams") or []]
        except Exception as exc:  # noqa: BLE001
            print(f"  명단 실패 {league_name}: {exc}", flush=True)
            continue
        for t in teams:
            if t.get("id"):
                jobs.append((espn_path, league_name, sport, t))
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(_team_players, *j, maps) for j in jobs]
        for f in futures:
            if time.time() - start > budget_s:
                f.cancel()
                continue
            try:
                out.extend(f.result())
            except Exception:  # noqa: BLE001
                pass
    # 리그별 상한 — 한 리그가 인덱스를 다 차지하지 않게
    per_league: dict[str, int] = {}
    kept = []
    for e in out:
        lg = e.get("l") or ""
        per_league[lg] = per_league.get(lg, 0) + 1
        if per_league[lg] <= MAX_PER_LEAGUE:
            kept.append(e)
    return kept


# ══ 소스 3 — KBL 선수 명단 ═══════════════════════════════════════════
KBL_HEADERS = {"Referer": "https://www.kbl.or.kr/", "accept": "application/json",
               "Accept-Language": "ko-KR"}
KBL_TEAMS: dict[str, str] = {}   # teamCode → 구단 이름 (기록표에서 채운다)


def from_kbl() -> list[dict]:
    """KBL — 기록표(이번 시즌 팀 이름) + 선수 명단(등번호·키·몸무게)."""
    KBL_TEAMS.clear()
    records = []
    url = ("https://api-stats.kbl.or.kr/api/records/player/general/traditional"
           "?seasonCode=49&gameCode=01&sortDataSc=SCORE&sortOrderSc=desc&listCn=200"
           "&pageNo=1&ruleCk=1&perCn=1&lastCn=0&partIfList=0&draftNo=0")
    try:
        d = http_json(url, KBL_HEADERS)
        records = d.get("data") or []
        for r in records:
            code = str(r.get("teamCode") or "")
            name = clean(r.get("teamName1") or r.get("teamName4"))
            if code and name:
                KBL_TEAMS[code] = name
    except Exception as exc:  # noqa: BLE001
        print(f"  KBL 기록표 실패: {exc}", flush=True)
    out = []
    for r in records:
        name = clean(r.get("kname")).lstrip("* ")
        if name:
            out.append(entry(n=name, e=r.get("ename"), t=KBL_TEAMS.get(str(r.get("teamCode") or ""), ""),
                             l="KBL", s="농구", a=""))
    try:
        d = http_json("https://api-stats.kbl.or.kr/api/players?seasonCode=49", KBL_HEADERS)
    except Exception as exc:  # noqa: BLE001
        print(f"  KBL 명단 실패: {exc}", flush=True)
        return out
    for p in d.get("data") or []:
        name = clean(p.get("kname")).lstrip("* ")
        code = str(p.get("teamCode") or "")
        if not name or len(name) < 2 or code not in KBL_TEAMS:
            continue   # 지난 시즌·은퇴 선수(현재 구단 코드가 없음)는 넣지 않는다
        out.append(entry(
            n=name, e=p.get("ename"), t=KBL_TEAMS.get(code, ""),
            l="KBL", s="농구", p=POS_KO.get(str(p.get("pos") or ""), str(p.get("pos") or "")),
            j=p.get("backNum"), b=(p.get("birthday") or "")[:10],
            ht=f'{p.get("pHeight")}cm' if p.get("pHeight") else "",
            w=f'{p.get("pWeight")}kg' if p.get("pWeight") else "",
        ))
    return out


# ══ 소스 4 — KBO 등록 현황 ═══════════════════════════════════════════
def from_kbo() -> list[dict]:
    try:
        html = http_text("https://www.koreabaseball.com/Player/RegisterAll.aspx",
                         {"Accept-Language": "ko-KR"}, timeout=30)
    except Exception as exc:  # noqa: BLE001
        print(f"  KBO 명단 실패: {exc}", flush=True)
        return []
    out = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S):
        cells = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", c)).strip()
                 for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S)]
        m0 = re.match(r"^([가-힣A-Za-z]{1,4})\s*\d+명$", cells[0] or "")
        if len(cells) < 7 or not m0:
            continue
        short = m0.group(1)
        team = KBO_TEAMS.get(short) or short
        # 0 구단 · 1 감독 · 2 코치 · 3 투수 · 4 포수 · 5 내야수 · 6 외야수
        for idx, pos in ((3, "투수"), (4, "포수"), (5, "내야수"), (6, "외야수")):
            if idx >= len(cells):
                continue
            for m in re.finditer(r"([가-힣A-Za-z][가-힣A-Za-z·\s]{0,8}?)\((\d*)\)", cells[idx]):
                name = clean(m.group(1))
                if not name or len(name) > 5:
                    continue
                out.append(entry(n=name, t=team, l="KBO", s="야구", p=pos, j=m.group(2)))
    return out


# ══ 합치기 ═══════════════════════════════════════════════════════════
def featured_players() -> list[dict]:
    # 손으로 정리한 원본(scripts/players_featured.json)이 기준이다.
    # data/players-featured.json 은 이 스크립트가 만든 결과물이라, 원본이 있으면 원본을 쓴다.
    try:
        with open(os.path.join(ROOT, "scripts", "players_featured.json"), encoding="utf-8") as f:
            d = json.load(f)
        if d.get("players"):
            return d["players"]
    except Exception:  # noqa: BLE001
        pass
    d = read_json(FEATURED_NAME, None) or {}
    return d.get("players") or []


def featured_entries(feats: list[dict]) -> list[dict]:
    out = []
    for p in feats:
        out.append(entry(
            n=p.get("nameKo"), e=p.get("nameEn"), t=p.get("team"), l=p.get("league"),
            s=p.get("sport"), p=p.get("pos"), h=p.get("photo"), k=p.get("key"),
            j=p.get("jersey"), b=(p.get("birth") or ""), ht=p.get("height"), w=p.get("weight"),
            c=p.get("nation"),
        ))
    return out


def _name_key(e: dict) -> str:
    aid = e.get("a")
    if aid:
        return "a:" + aid
    return "n:" + re.sub(r"[^0-9a-z가-힣]", "", (e.get("n") or "").lower()) + "|" + (e.get("t") or "")


def merge(*groups: list[dict]) -> list[dict]:
    out, seen = [], set()
    for group in groups:
        for e in group:
            if not e.get("n"):
                continue
            k = _name_key(e)
            if k in seen:
                continue
            seen.add(k)
            out.append(e)
            if len(out) >= MAX_TOTAL:
                return out
    return out


# ══ 소스 5 — 저장소에 두는 보충 명단 (K리그1 등 ESPN 에 없는 리그) ════════
def from_extra() -> list[dict]:
    """scripts/players_extra.json — build_extra.py 가 K리그 공식 사이트에서 만든 명단.

    ESPN 에 K리그가 없어서, 이 파일이 없으면 감독실에서 K리그 선수를 거의 찾을 수 없다.
    """
    try:
        with open(os.path.join(ROOT, "scripts", "players_extra.json"), encoding="utf-8") as f:
            d = json.load(f)
    except Exception:  # noqa: BLE001
        return []
    out = []
    for p in d.get("players") or []:
        if not p.get("n"):
            continue
        out.append(entry(n=p.get("n"), e=p.get("e"), t=p.get("t"), l=p.get("l"),
                         s=p.get("s"), p=p.get("p"), j=p.get("j"), c=p.get("c"),
                         ht=p.get("ht"), w=p.get("w"), a=p.get("a"), h=p.get("h")))
    return out


def previous_index() -> list[dict]:
    d = read_json(INDEX_NAME, {}) or {}
    return [p for p in (d.get("players") or []) if isinstance(p, dict) and p.get("n")]


def drop_featured_dupes(players: list[dict]) -> list[dict]:
    """대표 프로필(손흥민·김민재…)과 같은 이름이 영어 명단에서 또 들어오면 한 줄만 남긴다."""
    feat_names = {p.get("n") for p in players if p.get("k") and p.get("n")}
    if not feat_names:
        return players
    out, seen = [], set()
    for p in players:
        n = p.get("n")
        if n in feat_names:
            if n in seen:
                continue
            seen.add(n)
        out.append(p)
    return out



def build(force: bool = False) -> dict:
    now = now_kst()
    maps = team_ko_maps()
    feats = featured_players()
    old = previous_index()

    fixed = normalize_player_photos()
    if fixed:
        print(f"    선수 사진 방향 보정 {fixed}장", flush=True)

    print("  선수 인덱스: 순위·명단 모으는 중…", flush=True)
    led = from_leaders()
    print(f"    선수 순위 {len(led)}명", flush=True)
    ros = from_rosters(maps)
    print(f"    ESPN 구단 명단 {len(ros)}명", flush=True)
    kbl = from_kbl()
    print(f"    KBL 명단 {len(kbl)}명", flush=True)
    kbo = from_kbo()
    print(f"    KBO 명단 {len(kbo)}명", flush=True)
    extra = from_extra()
    print(f"    보충 명단(K리그 등) {len(extra)}명", flush=True)

    # 앞쪽 소스가 우선(같은 선수는 먼저 들어온 줄을 쓴다).
    # 예전 인덱스는 ‘이번에 한 명도 못 받은 리그’만 채워 넣는다 — 소스가 막힌 날에도
    # 검색 결과가 통째로 비지 않으면서, 정상인 리그의 명단이 두 겹으로 늘지 않는다.
    fresh = led + ros + kbl + kbo
    covered = {e.get("l") for e in fresh if e.get("l")}
    keep_old = [e for e in old if e.get("l") not in covered] if fresh else old
    if keep_old:
        print(f"    지난 인덱스에서 채움 {len(keep_old)}명", flush=True)
    players = drop_featured_dupes(merge(featured_entries(feats), extra, fresh, keep_old))
    leagues = sorted({p.get("l") for p in players if p.get("l")})
    sports = sorted({p.get("s") for p in players if p.get("s")})
    index = {
        "updated": now.isoformat(timespec="seconds"),
        "count": len(players),
        "leagues": leagues,
        "sports": sports,
        "note": "이름·소속·리그·포지션만 담습니다. 상세 기록은 앱이 열 때 ESPN·위키피디아에서 바로 가져와요.",
        "players": players,
    }
    write_json(INDEX_NAME, index)

    if feats:
        write_json(FEATURED_NAME, {
            "updated": now.isoformat(timespec="seconds"),
            "count": len(feats),
            "note": "위키피디아·ESPN·KBO·KBL·K리그 공식 기록을 확인해 정리한 대표 선수 프로필",
            "players": feats,
        })
    size = os.path.getsize(os.path.join(DATA_DIR, INDEX_NAME)) / 1024
    print(f"  인덱스 {len(players)}명 · 리그 {len(leagues)}개 · {size:.0f}KB", flush=True)
    return index


def is_stale() -> bool:
    d = read_json(INDEX_NAME, {}) or {}
    if not d.get("players"):
        return True
    try:
        when = datetime.fromisoformat(d.get("updated") or "")
        if when.tzinfo is None:
            when = when.replace(tzinfo=KST)
    except Exception:  # noqa: BLE001
        return True
    return (now_kst() - when) > timedelta(hours=INDEX_TTL_HOURS)


if __name__ == "__main__":
    t0 = time.time()
    print(f"[{now_kst().isoformat(timespec='seconds')}] 선수 인덱스 만들기", flush=True)
    build(force=True)
    print(f"끝 ({time.time() - t0:.0f}s)", flush=True)
