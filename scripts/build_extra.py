#!/usr/bin/env python3
"""K리그1 선수 명단을 K리그 공식 사이트에서 받아 scripts/players_extra.json 으로 만든다.

왜 이 파일이 따로 있나
  · ESPN 공개 API 에는 K리그가 없다. build_players.py 의 ESPN 구단 명단만으로는
    K리그 선수가 기록 상위 몇 명뿐이라, 감독실에서 좋아하는 선수를 못 찾는다.
  · K리그 공식 사이트는 구단별 '이번 시즌 출전 선수'를 돌려주고
    (/record/selectPersonalRecordByClub.do), 선수 상세(/record/playerDetail.do)에
    포지션·배번·키·몸무게·국적이 있다. 사진은 구단·선수 번호로 주소가 정해진다.
  · 결과는 저장소에 커밋해 두고 build_players.py 가 소스로 읽는다. 사이트가
    막히는 날에도 명단이 사라지지 않고, 하루 한 번 도는 자동 갱신에서도 유지된다.

선수 번호(playerId) 찾기
  구단 명단에는 번호가 없어서, 통합검색(/search.do?searchWord=이름)으로 후보를 찾고
  상세 페이지의 이름·소속구단이 맞는 후보만 쓴다. 한 번 찾은 번호는 결과 파일에
  남겨 두므로(--force 없이 다시 돌리면) 다음부터는 검색하지 않는다.

실행
  python3 scripts/build_extra.py            # 없는 선수만 번호를 찾는다
  python3 scripts/build_extra.py --force    # 전부 다시 찾는다
"""
from __future__ import annotations

import argparse
import json
import os
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "scripts", "players_extra.json")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
KLEAGUE = "https://www.kleague.com"
CDN = "https://d2tfp74nsbbrkr.cloudfront.net"
YEAR = "2026"
POS_KO = {"GK": "골키퍼", "DF": "수비수", "MF": "미드필더", "FW": "공격수"}


def http_text(url: str, timeout: int = 30) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "ko-KR"})
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return res.read().decode("utf-8", "replace")


def http_json_post(url: str, data: dict, timeout: int = 30):
    body = json.dumps(data).encode()
    req = urllib.request.Request(url, data=body, headers={
        "User-Agent": UA, "Accept-Language": "ko-KR",
        "X-Requested-With": "XMLHttpRequest",
        "Content-Type": "application/json; charset=UTF-8",
    })
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return json.loads(res.read().decode("utf-8", "replace"))


def club_names() -> dict[str, str]:
    """/player.do 의 구단 <option> 목록에서 teamId → 구단 이름."""
    html = http_text(f"{KLEAGUE}/player.do")
    return {tid: re.sub(r"\s+", " ", name).strip()
            for tid, name in re.findall(r'<option value="(K\d+)">([^<]+)</option>', html)}


def squad(team_id: str) -> list[dict]:
    try:
        d = http_json_post(f"{KLEAGUE}/record/selectPersonalRecordByClub.do",
                           {"teamId": team_id, "year": YEAR, "leagueId": "1"})
    except Exception:  # noqa: BLE001
        return []
    return ((d.get("data") or {}).get("list") or [])


def short_team_names() -> list[str]:
    """data/leaders.json 이 쓰는 K리그 구단 짧은 이름(울산·전북·서울…).
    같은 선수가 두 줄로 들어가지 않도록 구단 이름을 이 표기에 맞춘다."""
    try:
        with open(os.path.join(ROOT, "data", "leaders.json"), encoding="utf-8") as f:
            d = json.load(f)
    except Exception:  # noqa: BLE001
        return []
    out, seen = [], set()
    for lg in d.get("leagues") or []:
        if lg.get("id") not in ("kleague.1", "kleague.2"):
            continue
        for cat in lg.get("categories") or []:
            for row in cat.get("rows") or []:
                t = (row.get("team") or "").strip()
                if t and t not in seen:
                    seen.add(t)
                    out.append(t)
    return out


def short_team(official: str, known: list[str]) -> str:
    for t in sorted(known, key=len, reverse=True):
        if t and t in official:
            return t
    return official


def search_ids(name: str) -> list[str]:
    try:
        html = http_text(f"{KLEAGUE}/search.do?searchWord={urllib.parse.quote(name)}")
    except Exception:  # noqa: BLE001
        return []
    return list(dict.fromkeys(re.findall(r"playerDetail\.do\?playerId=(\d+)", html)))[:6]


def detail(pid: str) -> dict:
    """상세 페이지의 이름·영문명·소속구단·포지션·배번·국적·키·몸무게."""
    try:
        html = http_text(f"{KLEAGUE}/record/playerDetail.do?playerId={pid}", timeout=25)
    except Exception:  # noqa: BLE001
        return {}
    def cell(label: str) -> str:
        m = re.search(rf"<th>{label}</th>\s*<td>([^<]*)</td>", html)
        return re.sub(r"\s+", " ", m.group(1)).strip() if m else ""
    return {
        "name": cell("이름"), "en": cell("영문명"), "team": cell("소속구단"),
        "pos": cell("포지션"), "jersey": cell("배번"), "nation": cell("국적"),
        "height": cell("키"), "weight": cell("몸무게"),
    }


def resolve(name: str, team: str) -> dict:
    """이름+구단이 맞는 선수 번호를 찾는다."""
    for pid in search_ids(name):
        d = detail(pid)
        if d.get("name") == name and (team in (d.get("team") or "") or (d.get("team") or "") in team):
            return {"id": pid, **d}
    return {}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    cached: dict[str, dict] = {}
    try:
        with open(OUT, encoding="utf-8") as f:
            for p in (json.load(f) or {}).get("players") or []:
                if p.get("a"):
                    cached[p["a"]] = p
    except Exception:  # noqa: BLE001
        pass

    names = club_names()
    if not names:
        raise SystemExit("구단 목록을 받지 못했어요")
    known = short_team_names()

    tables: list[tuple[str, list[dict]]] = []
    for tid in sorted(names):
        rows = [r for r in squad(tid) if (r.get("gameQty") or 0) > 0 and (r.get("name") or "").strip()]
        if rows:
            tables.append((tid, rows))

    jobs = [(tid, r["name"]) for tid, rows in tables for r in rows]
    print(f"구단 {len(tables)}개 · 선수 {len(jobs)}명 — 번호 찾는 중…", flush=True)

    def work(job):
        tid, name = job
        team = short_team(names[tid], known)
        for p in cached.values():
            if p.get("n") == name and p.get("t") == team and p.get("a") and not args.force:
                return tid, name, {"id": p["a"], "name": name, "team": team,
                                   "pos": p.get("pdk", ""), "en": p.get("e", ""),
                                   "jersey": p.get("j", ""), "nation": p.get("c", ""),
                                   "height": p.get("ht", "").replace("cm", ""),
                                   "weight": p.get("w", "").replace("kg", "")}
        return tid, name, resolve(name, team)

    found: dict[tuple[str, str], dict] = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for i, (tid, name, d) in enumerate(pool.map(work, jobs), 1):
            if d.get("id"):
                found[(tid, name)] = d
            if i % 50 == 0:
                print(f"  {i}/{len(jobs)} … 찾음 {len(found)}", flush=True)

    players = []
    for tid, rows in tables:
        team = short_team(names[tid], known)
        for r in rows:
            name = re.sub(r"\s+", " ", r["name"]).strip()
            d = found.get((tid, name)) or {}
            pos = POS_KO.get((d.get("pos") or "").strip().upper(), "")
            e = {
                "n": name, "t": team, "l": "K리그1", "s": "축구",
                "p": pos or "선수", "pdk": (d.get("pos") or "").strip().upper(),
                "e": d.get("en", ""), "j": d.get("jersey", ""),
                "c": d.get("nation", ""),
                "ht": f'{d["height"]}cm' if d.get("height") else "",
                "w": f'{d["weight"]}kg' if d.get("weight") else "",
                "a": d.get("id", ""),
            }
            if d.get("id"):
                e["h"] = f"{CDN}/v1/player/{YEAR}/{tid}/player_{d['id']}.png"
            players.append({k: v for k, v in e.items() if v})

    data = {
        "updated": YEAR,
        "source": "K리그 공식 사이트 (구단별 출전 선수 · 선수 상세)",
        "note": "K리그1 구단별 이번 시즌 출전 선수. 포지션·배번·키·몸무게는 선수 상세 페이지.",
        "players": players,
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    withpos = sum(1 for p in players if p.get("p") != "선수")
    print(f"{len(players)}명 (포지션 확인 {withpos}명) → {OUT}")


if __name__ == "__main__":
    main()
