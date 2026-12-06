#!/usr/bin/env python3
"""수집 진입점 — 실제 수집은 같은 폴더의 fetch_espn.py가 한다.

예전에는 네이버 스포츠 API(api-gw.sports.naver.com)를 직접 불렀는데,
해외 데이터센터 IP를 막아 GitHub Actions에서 매번 Read timeout(약 264초)으로
끝났고 data/도 갱신되지 않았다. 그래서 수집기를 ESPN 공개 API 기반
fetch_espn.py로 바꾸고, 워크플로(.github/workflows/update-sports.yml)는
그대로 `python3 scripts/fetch_sports.py`를 부르도록 이 파일만 얇게 남긴다.

🗓 팀별 다음 경기 일정(fetch_next_games.py)도 이 진입점에서 함께 돈다.
워크플로가 부르는 명령이 이 파일 하나라서, 워크플로에 따로 단계를 두지 않아도
5분마다 같은 자리에서 이어진다. fetch_next_games.py는 파일 안 `updated`를 보고
30분에 한 번만 실제 수집을 하고, 파일이 없거나 NEXT_GAMES_FORCE=1이면 바로 만든다.

옛 네이버 구현은 scripts/fetch_naver.py에 그대로 남겨 두었다(참고·복구용).
"""
from __future__ import annotations

import os
import runpy
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TARGET = os.path.join(HERE, "fetch_espn.py")
NEXT_GAMES_BUDGET = 320          # 앞 수집이 이만큼 걸렸으면 다음 경기는 다음 회차로 (워크플로 8분)


def run_next_games(started: float) -> None:
    """🗓 팀별 다음 경기 일정 — 실패해도 오늘 경기·순위 갱신은 그대로 끝난다."""
    if time.time() - started > NEXT_GAMES_BUDGET:
        print("  다음 경기 일정: 이번 회차 시간이 모자라 건너뜀(다음 5분 실행에서)", flush=True)
        return
    try:
        sys.path.insert(0, HERE)
        import fetch_next_games  # noqa: PLC0415
        fetch_next_games.main()
    except Exception as exc:  # noqa: BLE001
        print(f"!! 다음 경기 일정 실패: {type(exc).__name__}: {exc}", flush=True)


if __name__ == "__main__":
    started = time.time()
    sys.argv[0] = TARGET
    # fetch_espn.py는 마지막에 sys.exit(main())을 부른다 — 그 SystemExit을 그대로 두면
    # 다음 경기 수집까지 가지 못하고 여기서 끝난다. 코드만 받아 두고 이어서 실행한다.
    code = 0
    try:
        runpy.run_path(TARGET, run_name="__main__")
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
    run_next_games(started)
    sys.exit(code)
