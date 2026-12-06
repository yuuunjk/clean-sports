#!/usr/bin/env python3
"""팀별 다음 경기 일정 수집 — data/next-games.json

`🏆 순위 → 팀 순위`에서 팀을 누르면 뜨는 **🗓 팀 상세 창**이 읽는 파일을 만든다.
ESPN(해외축구·NBA·NFL·MLB) + K리그·KBL·V리그 공식 JSON에서
지난 30일 ~ 앞으로 21일 경기를 모아 팀별 다음 경기·최근 결과로 묶는다.

## 왜 22회 × 9리그를 매번 두드리지 않나
워크플로가 5분마다 도는데, 날짜별로 scoreboard를 훑으면 회차마다 400번이 넘는 요청이
나간다(한 리그당 지난 30일 + 앞으로 21일 = 51회). 그래서 두 가지를 둔다.

1. **월 단위 조회** — ESPN scoreboard는 `dates=YYYYMM&limit=1000`으로 한 달치를
   한 번에 준다(날짜 범위 `dates=A-B` 형식은 400으로 거절한다). 창에 걸친 달(보통 2~3달)만
   부르므로 리그당 2~3회, 9리그 20회 안쪽이면 끝난다. 오늘 경기·순위는 fetch_espn.py가
   따로 받으므로 이 파일은 '팀별 앞으로/최근'만 채우면 된다.
2. **30분 스로틀** — 이미 만든 data/next-games.json의 `updated`가 30분 안쪽이면
   아무것도 받지 않고 끝난다(파일도 그대로 둔다). 워크플로가 5분마다 돌아도 실제 수집은
   한 시간에 두 번이다(API 부하 1/6).
   - 파일이 없으면(첫 실행) 바로 만든다.
   - `--force`, 환경변수 NEXT_GAMES_FORCE=1, 또는 GitHub Actions 수동 실행
     (GITHUB_EVENT_NAME=workflow_dispatch)이면 바로 만든다.
   - GitHub Actions는 매번 새로 체크아웃해서 파일 mtime이 항상 '방금'이므로
     mtime 대신 파일 **안의 `updated`**를 본다(커밋되어 런 사이에 이어진다).

`종목|팀이름` 키로 나눈 이유: 디트로이트(NBA·NFL)·필라델피아(NBA·NFL)처럼 같은 한글
이름이 종목을 넘나들어서 이름만으로 묶으면 NBA 순위에서 NFL 일정이 섞인다. 한 묶음
(soccer) 안에서는 프리미어리그·챔피언스리그를 넘나들어도 같은 팀이다.
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import date, datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fetch_espn as f  # noqa: E402

OUT_NAME = "next-games.json"
STALE_MINUTES = 30          # 이 시간이 지나야 다시 받는다
PAST_DAYS = 30              # 최근 경기 — 3~5경기가 채워지도록
FUTURE_DAYS = 21            # 앞으로의 일정
DEADLINE = 300              # 수집 전체 상한(초) — 워크플로 8분 안에서 안전하게
START = time.time()


def log(msg: str) -> None:
    print(msg, flush=True)


def budget_ok(limit: float = DEADLINE) -> bool:
    return (time.time() - START) < limit


def forced() -> bool:
    if "--force" in sys.argv[1:]:
        return True
    if str(os.environ.get("NEXT_GAMES_FORCE") or "").strip().lower() in ("1", "true", "yes"):
        return True
    # GitHub Actions의 수동 실행 — 워크플로에 단계를 두지 않아도 바로 다시 만든다
    return str(os.environ.get("GITHUB_EVENT_NAME") or "") == "workflow_dispatch"


def existing_updated() -> datetime | None:
    try:
        with open(os.path.join(f.DATA_DIR, OUT_NAME), encoding="utf-8") as fh:
            doc = json.load(fh)
        return datetime.fromisoformat(str(doc.get("updated") or ""))
    except Exception:  # noqa: BLE001
        return None


def months_between(lo: date, hi: date) -> list[tuple[int, int]]:
    out = []
    cur = date(lo.year, lo.month, 1)
    end = date(hi.year, hi.month, 1)
    while cur <= end:
        out.append((cur.year, cur.month))
        cur = date(cur.year + (cur.month // 12), (cur.month % 12) + 1, 1)
    return out


# ══ 수집 ═══════════════════════════════════════════════════
ESPN_LEAGUES = [
    {"espn": "soccer/eng.1", "sport": "해외축구", "name": "프리미어리그", "season": "2026"},
    {"espn": "soccer/esp.1", "sport": "해외축구", "name": "라리가", "season": "2026"},
    {"espn": "soccer/ger.1", "sport": "해외축구", "name": "분데스리가", "season": "2026"},
    {"espn": "soccer/ita.1", "sport": "해외축구", "name": "세리에A", "season": "2026"},
    {"espn": "soccer/tur.1", "sport": "해외축구", "name": "튀르키예 쉬페르리그", "season": "2026"},
    {"espn": "soccer/uefa.champions", "sport": "해외축구", "name": "챔피언스리그", "season": "2026"},
    {"espn": "basketball/nba", "sport": "해외농구", "name": "NBA", "season": "2026"},
    {"espn": "football/nfl", "sport": "미식축구", "name": "NFL", "season": "2026"},
    # MLB는 비시즌이라 다음 경기가 없지만, 넣어 두어야 MLB 팀 창에서
    # '2026 시즌이 끝났어요 · 다음 시즌은 2027년 3월' 안내가 뜬다.
    {"espn": "baseball/mlb", "sport": "해외야구", "name": "MLB", "season": "2026"},
]

FAMILY = {"축구": "soccer", "해외축구": "soccer", "국제대회": "soccer",
          "농구": "basketball", "해외농구": "basketball", "미식축구": "football",
          "야구": "baseball", "해외야구": "baseball", "배구": "volleyball"}

LEAGUE_META = {lg["espn"]: lg for lg in ESPN_LEAGUES}
LEAGUE_META.update({
    "kleague.1": {"espn": "kleague.1", "sport": "축구", "name": "K리그1", "season": "2026"},
    "kleague.2": {"espn": "kleague.2", "sport": "축구", "name": "K리그2", "season": "2026"},
    "kbl": {"espn": "kbl", "sport": "농구", "name": "KBL", "season": "2026-27"},
    "kovo.m": {"espn": "kovo.m", "sport": "배구", "name": "V리그 남자부", "season": "2026-27"},
    "kovo.w": {"espn": "kovo.w", "sport": "배구", "name": "V리그 여자부", "season": "2026-27"},
})

games: list[dict] = []
seen: set[str] = set()


def add(g: dict | None) -> None:
    if not g or not (g.get("home") or {}).get("name") or not (g.get("away") or {}).get("name"):
        return
    key = g.get("id") or f'{g.get("date")}-{g["home"]["name"]}-{g["away"]["name"]}'
    if key in seen:
        return
    seen.add(key)
    games.append(g)


def collect_espn(lo: date, hi: date) -> None:
    """ESPN 리그 — 월 단위 scoreboard로 창 안의 경기만 남긴다."""
    lo_s, hi_s = lo.strftime("%Y-%m-%d"), hi.strftime("%Y-%m-%d")
    months = months_between(lo - timedelta(days=1), hi)   # KST 자정 경계(UTC 전날) 대비
    for lg in ESPN_LEAGUES:
        n0 = len(games)
        for (y, m) in months:
            if not budget_ok():
                log("  시간 상한 — ESPN 수집 중단")
                return
            ym = f"{y}{m:02d}"
            try:
                payload = f.get_json(f"{f.SITE}/{lg['espn']}/scoreboard?dates={ym}&limit=1000")
            except Exception as exc:  # noqa: BLE001
                log(f"  {lg['espn']} {ym} 실패: {exc}")
                continue
            for ev in payload.get("events") or []:
                try:
                    g = f.to_game(ev, lg)
                except Exception:  # noqa: BLE001
                    continue
                if not g or not g.get("date"):
                    continue
                if lo_s <= g["date"] <= hi_s:
                    add(g)
        log(f"  {lg['name']}: +{len(games) - n0}")


def collect_kleague(lo: date, hi: date) -> None:
    """K리그1·2 — 월 단위 일정(공식 JSON). 창 밖 경기는 버린다."""
    lo_s, hi_s = lo.strftime("%Y-%m-%d"), hi.strftime("%Y-%m-%d")
    months = months_between(lo - timedelta(days=1), hi)
    for (y, m) in months:
        for lid, lname in ((1, "K리그1"), (2, "K리그2")):
            if not budget_ok():
                log("  시간 상한 — K리그 수집 중단")
                return
            try:
                data = f.kr_post_json(f"{f.KLEAGUE}/getScheduleList.do",
                                      {"year": y, "month": m, "leagueId": lid})
            except Exception as exc:  # noqa: BLE001
                log(f"  {lname} {y}-{m} 실패: {exc}")
                continue
            for mm in ((data or {}).get("data") or {}).get("scheduleList") or []:
                day = (mm.get("gameDate") or "").replace(".", "-")
                if not (lo_s <= day <= hi_s):
                    continue
                raw = (mm.get("gameStatus") or "").strip().upper()
                if raw.startswith("F"):
                    state, status = "done", "종료"
                elif raw in ("P", "POSTPONED"):
                    state, status = "cancel", "연기"
                elif raw in ("C", "CANCEL", "CANCELED", "CANCELLED"):
                    state, status = "cancel", "취소"
                else:
                    state, status = "upcoming", ""
                hg, ag = mm.get("homeGoal"), mm.get("awayGoal")
                add(f.kr_game(
                    f"kleague-{mm.get('gameId')}", "축구", f"kleague.{lid}", lname,
                    day, (mm.get("gameTime") or "").strip(), state, status,
                    (mm.get("homeTeamName") or "").strip(), hg if state == "done" else None,
                    (mm.get("awayTeamName") or "").strip(), ag if state == "done" else None,
                    (mm.get("fieldName") or "").strip(),
                    f.kleague_logo(mm.get("homeTeam")), f.kleague_logo(mm.get("awayTeam")),
                ))


def collect_kbl(lo: date, hi: date) -> None:
    """KBL — match/list 한 번에 기간을 넓혀 받는다(1군 경기만)."""
    data = f.kr_get_json(
        f"{f.KBL_API}/match/list?fromDate={lo.strftime('%Y%m%d')}"
        f"&toDate={hi.strftime('%Y%m%d')}&tcodeList=all", f.KBL_HEADERS)
    now_text = datetime.now(f.KST).strftime("%Y-%m-%d %H:%M")
    for m in data or []:
        raw_date = str(m.get("gameDate") or "")
        if len(raw_date) != 8 or not f.kbl_is_pro(m):
            continue
        tn_h, tn_a = m.get("tnameH"), m.get("tnameA")
        if not (tn_h and tn_a):
            continue
        day = f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:]}"
        start = str(m.get("gameStart") or "")
        time_text = f"{start[:2]}:{start[2:4]}" if len(start) == 4 else ""
        ended = int(m.get("isEnded") or 0) == 1
        started = int(m.get("isStarted") or 0) == 1
        by_clock = bool(time_text) and f"{day} {time_text}" <= now_text
        if ended:
            state, status = "done", "종료"
        elif started or by_clock:
            state, status = "live", "진행 중"
        else:
            state, status = "upcoming", ""
        add(f.kr_game(
            f"kbl-{m.get('gmkey')}", "농구", "kbl", "KBL", day, time_text, state, status,
            f.kbl_name(tn_h), m.get("scoreH") if state != "upcoming" else None,
            f.kbl_name(tn_a), m.get("scoreA") if state != "upcoming" else None,
            (m.get("stadiumname") or "").strip() if isinstance(m.get("stadiumname"), str) else "",
            f.kbl_logo(m.get("logoH")), f.kbl_logo(m.get("logoA")),
        ))


def collect_kovo(lo: date, hi: date) -> None:
    """V리그 — 시즌 전체 일정을 받아 오므로 창 밖을 버리지 않고 그대로 고른다."""
    wide = {(lo + timedelta(days=d)).strftime("%Y-%m-%d") for d in range((hi - lo).days + 1)}
    original = f.game_window
    f.game_window = lambda _now: wide
    try:
        for g in f.kovo_games(datetime.now(f.KST)):
            add(g)
    finally:
        f.game_window = original


# ══ 팀별로 묶기 ════════════════════════════════════════════
def build_teams(today: date) -> dict:
    teams: dict[str, dict] = {}

    def entry(name: str, emblem: str, lg: dict, fam: str) -> dict:
        key = f"{fam}|{name}"
        t = teams.get(key)
        if not t:
            t = teams[key] = {
                "name": name, "family": fam, "league": lg["espn"], "leagueName": lg["name"],
                "sport": lg["sport"], "season": lg["season"], "emblem": emblem,
                "next": [], "recent": [],
            }
        if not t["emblem"] and emblem:
            t["emblem"] = emblem
        return t

    today_s = today.strftime("%Y-%m-%d")
    games.sort(key=lambda g: (g.get("date") or "", g.get("time") or ""))
    for g in games:
        lg = LEAGUE_META.get(g.get("league"), {
            "espn": g.get("league"), "sport": g.get("sport"),
            "name": g.get("leagueName"), "season": ""})
        fam = FAMILY.get(g.get("sport"), g.get("sport") or "")
        for side, other in (("home", "away"), ("away", "home")):
            me, you = g[side], g[other]
            t = entry(me["name"], me.get("emblem") or "", lg, fam)
            row = {
                "date": g["date"], "time": g.get("time") or "", "home": side == "home",
                "opp": you["name"], "oppEmblem": you.get("emblem") or "",
                "comp": g.get("leagueName") or lg["name"], "compId": g.get("league") or lg["espn"],
                "emoji": g.get("emoji") or "🏅", "stadium": g.get("stadium") or "",
            }
            if g["date"] >= today_s and g.get("state") in ("upcoming", "live"):
                t["next"].append(row)
            elif g.get("state") == "done":
                hs, as_ = me.get("score"), you.get("score")
                row["score"] = {"me": hs, "opp": as_}
                if hs is not None and as_ is not None:
                    row["result"] = "W" if hs > as_ else ("L" if hs < as_ else "D")
                t["recent"].append(row)

    # 대표 리그 — 순위표에 있는 팀은 그 리그(헤더의 '리그명 · 시즌')
    std = {}
    try:
        standings = f.read_json("standings.json", {}) or {}
        for lg in standings.get("leagues") or []:
            fam = FAMILY.get(lg.get("sport", ""), "")
            for r in lg.get("rows") or []:
                std[(fam, r["team"])] = {"league": lg["id"], "leagueName": lg["name"],
                                         "season": lg.get("season") or ""}
    except Exception as exc:  # noqa: BLE001
        log(f"  순위표 참고 실패: {exc}")

    for t in teams.values():
        t["next"].sort(key=lambda r: (r["date"], r["time"]))
        t["next"] = t["next"][:6]
        t["recent"].sort(key=lambda r: (r["date"], r["time"]), reverse=True)
        t["recent"] = t["recent"][:5]
        hit = std.get((t["family"], t["name"]))
        if hit:
            t["league"] = hit["league"]
            t["leagueName"] = hit["leagueName"]
            t["season"] = hit["season"] or t["season"]
        else:
            count: dict[str, int] = {}
            for r in t["next"] + t["recent"]:
                count[r["compId"]] = count.get(r["compId"], 0) + 1
            if count:
                cid = max(count, key=count.get)
                meta = LEAGUE_META.get(cid)
                if meta:
                    t["league"], t["leagueName"] = cid, meta["name"]
    return dict(sorted(teams.items()))


def main() -> int:
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:  # noqa: BLE001
        pass
    now = datetime.now(f.KST)
    prev = existing_updated()
    if not forced() and prev is not None:
        age = (now - prev).total_seconds() / 60
        if 0 <= age < STALE_MINUTES:
            log(f"다음 경기 일정: {age:.0f}분 전에 갱신 — 아직 {STALE_MINUTES}분이 안 되어 건너뜀")
            return 0
    log(f"[{now.isoformat(timespec='seconds')}] 팀별 다음 경기 일정 수집 시작"
        f"{' (강제)' if forced() else ''}")

    # 팀 이름 사전 — data/teams-ko.json을 얹어 두면 번역 호출 없이 바로 한글 이름이 나온다
    cached = f.read_json("teams-ko.json", {}) or {}
    for k, v in cached.items():
        if f.good_cached_name(v):
            f.TEAMS_KO.setdefault(k, v)

    today = now.date()
    lo, hi = today - timedelta(days=PAST_DAYS), today + timedelta(days=FUTURE_DAYS)
    n0 = 0
    collect_espn(lo, hi)
    log(f"ESPN: {len(games) - n0}경기")
    for name, fn in (("K리그", collect_kleague), ("KBL", collect_kbl), ("V리그", collect_kovo)):
        n1 = len(games)
        try:
            fn(lo, hi)
            log(f"{name}: +{len(games) - n1}")
        except Exception as exc:  # noqa: BLE001
            log(f"!! {name} 실패: {exc}")

    if not games:
        log("!! 모은 경기가 없어 파일을 그대로 둡니다")
        return 1

    teams = build_teams(today)
    doc = {
        "updated": now.isoformat(timespec="seconds"),
        "source": "ESPN scoreboard · kleague.com · KBL · KOVO",
        "window": {"from": lo.strftime("%Y-%m-%d"), "to": hi.strftime("%Y-%m-%d")},
        "games": len(games),
        "teams": teams,
    }
    path = os.path.join(f.DATA_DIR, OUT_NAME)
    os.makedirs(f.DATA_DIR, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, separators=(",", ":"))
        fh.write("\n")
    os.replace(tmp, path)
    withnext = sum(1 for t in teams.values() if t["next"])
    log(f"→ {path}  games={len(games)} teams={len(teams)} (다음 경기 있는 팀 {withnext}) "
        f"{os.path.getsize(path) / 1024:.0f}KB · {time.time() - START:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
