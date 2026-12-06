#!/usr/bin/env python3
"""LUKA 스포츠 데이터 수집기 — ESPN 공개 API 기반 (네이버 대체).

네이버 스포츠 API는 해외 데이터센터 IP를 막아 GitHub Actions에서 쓸 수 없었다.
ESPN 공개 API는 Actions에서도 열리고, 브라우저에는 CORS(`access-control-allow-origin: *`)를
열어 주므로 앱이 실시간으로 직접 호출할 수도 있다.

만드는 파일
  data/today.json      오늘(±하루) 경기 — 상태·스코어·로고
  data/standings.json  리그별 순위
  data/news.json       주요 소식 (한국어 제목·3줄 요약·원문 링크)
  data/teams-ko.json   팀 약어 → 한국어 이름 (앱이 직접 호출할 때도 사용)

원칙
  * 기사 전문은 저장하지 않는다. 제목·요약·링크만.
  * 어린이에게 부적절한 기사는 버린다.
  * 영어는 한국어로 옮긴다(팀 사전 + MyMemory 번역, 실패하면 영어 그대로).
"""
from __future__ import annotations

import html
import json
import os
import re
import sys
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data")
SITE = "https://site.api.espn.com/apis/site/v2/sports"
CORE = "https://site.api.espn.com/apis/v2/sports"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"

SPORT_ORDER = ["야구", "해외야구", "축구", "해외축구", "미식축구", "농구", "해외농구", "배구", "국제대회", "기타"]
SPORT_EMOJI = {"야구": "⚾", "해외야구": "⚾", "축구": "⚽", "해외축구": "⚽", "국제대회": "🌍",
               "농구": "🏀", "해외농구": "🏀", "미식축구": "🏈", "배구": "🏐", "기타": "🏅"}

LEAGUES = [
    {"espn": "baseball/mlb", "sport": "해외야구", "name": "MLB", "season": "2026"},
    {"espn": "basketball/nba", "sport": "해외농구", "name": "NBA", "season": "2026"},
    {"espn": "football/nfl", "sport": "미식축구", "name": "NFL", "season": "2026"},
    {"espn": "soccer/eng.1", "sport": "해외축구", "name": "프리미어리그", "season": "2026"},
    {"espn": "soccer/esp.1", "sport": "해외축구", "name": "라리가", "season": "2026"},
    {"espn": "soccer/ger.1", "sport": "해외축구", "name": "분데스리가", "season": "2026"},
    {"espn": "soccer/ita.1", "sport": "해외축구", "name": "세리에A", "season": "2026"},
    {"espn": "soccer/tur.1", "sport": "해외축구", "name": "튀르키예 쉬페르리그", "season": "2026"},
    {"espn": "soccer/uefa.champions", "sport": "해외축구", "name": "챔피언스리그", "season": "2026"},
    # ── 국제 대회 (나라 대 나라) ──
    # ESPN에서 soccer/afc.cup 은 'AFC 챔피언스리그2'(클럽 대회)라서, 아시안컵은 afc.asian.cup 을 쓴다.
    {"espn": "soccer/fifa.world", "sport": "국제대회", "name": "월드컵", "season": "2026", "intl": True},
    {"espn": "soccer/fifa.worldq.afc", "sport": "국제대회", "name": "월드컵 아시아 예선", "season": "2026", "intl": True},
    {"espn": "soccer/afc.asian.cup", "sport": "국제대회", "name": "아시안컵", "season": "2026", "intl": True},
    {"espn": "soccer/uefa.nations", "sport": "국제대회", "name": "네이션스리그", "season": "2026", "intl": True},
    {"espn": "soccer/uefa.euro", "sport": "국제대회", "name": "유로", "season": "2026", "intl": True},
    {"espn": "soccer/caf.nations", "sport": "국제대회", "name": "아프리카 네이션스컵", "season": "2026", "intl": True},
    {"espn": "soccer/conmebol.america", "sport": "국제대회", "name": "코파 아메리카", "season": "2026", "intl": True},
    # 친선경기(A매치) — ESPN은 그날 열리는 전 세계 친선경기를 다 주므로
    # koreaOnly 로 대한민국이 뛰는 경기만 남긴다(사용자 요청: "친선경기는 대한민국과 다른 나라의 경기").
    # 여자 친선경기(soccer/fifa.friendly.w)는 사용자 요청으로 뺐다(2026-11-25 "여자 친선 경기는 우선 빼").
    {"espn": "soccer/fifa.friendly", "sport": "국제대회", "name": "친선경기", "season": "2026", "intl": True, "koreaOnly": True},
]
INTL_KEYS = {l["espn"] for l in LEAGUES if l.get("intl")}

# 대한민국 국가대표 — ESPN은 'South Korea'(약어 KOR)로 준다. 예전 표기(Korea Republic)도 함께 본다.
KOREA_ABBRS = {"KOR"}
KOREA_NAMES = {"south korea", "korea republic", "korea rep.", "korea rep", "republic of korea"}

TEAMS_KO = {
    # NBA
    "ATL": "애틀랜타", "BOS": "보스턴", "BKN": "브루클린", "CHA": "샬럿", "CHI": "시카고",
    "CLE": "클리블랜드", "DAL": "댈러스", "DEN": "덴버", "DET": "디트로이트",
    "GS": "골든스테이트", "HOU": "휴스턴", "IND": "인디애나", "LAC": "LA클리퍼스",
    "LAL": "LA레이커스", "MEM": "멤피스", "MIA": "마이애미", "MIL": "밀워키",
    "MIN": "미네소타", "NO": "뉴올리언스", "NOP": "뉴올리언스", "NY": "뉴욕", "NYK": "뉴욕",
    "OKC": "오클라호마", "ORL": "올랜도", "PHI": "필라델피아", "PHX": "피닉스",
    "POR": "포틀랜드", "SAC": "새크라멘토", "SA": "샌안토니오", "SAS": "샌안토니오",
    "TOR": "토론토", "UTA": "유타", "WAS": "워싱턴", "WSH": "워싱턴",
    # MLB
    "ARI": "애리조나", "BAL": "볼티모어", "CHC": "시카고컵스", "CWS": "시카고화이트삭스",
    "CHW": "시카고화이트삭스", "CIN": "신시내티", "COL": "콜로라도", "KC": "캔자스시티",
    "KCR": "캔자스시티", "LAA": "LA에인절스", "LAD": "LA다저스", "MIA": "마이애미",
    "MIL": "밀워키", "MIN": "미네소타", "NYM": "뉴욕메츠", "NYY": "뉴욕양키스",
    "ATH": "애슬레틱스", "OAK": "애슬레틱스", "PHI": "필라델피아", "PIT": "피츠버그",
    "SD": "샌디에이고", "SDP": "샌디에이고", "SF": "샌프란시스코", "SFG": "샌프란시스코",
    "SEA": "시애틀", "STL": "세인트루이스", "TB": "탬파베이", "TBR": "탬파베이",
    "TEX": "텍사스", "TOR": "토론토", "WSH": "워싱턴",
    # 프리미어리그
    "ARS": "아스널", "AVL": "애스턴빌라", "BOU": "본머스", "BRE": "브렌트퍼드",
    "BHA": "브라이턴", "CHE": "첼시", "CRY": "크리스털팰리스", "EVE": "에버턴",
    "FUL": "풀럼", "IPS": "입스위치", "LEI": "레스터", "LIV": "리버풀",
    "MCI": "맨시티", "MUN": "맨유", "NEW": "뉴캐슬",
    "NFO": "노팅엄", "SOU": "사우샘프턴", "TOT": "토트넘", "WHU": "웨스트햄",
    "WOL": "울버햄프턴", "BUR": "번리", "SHU": "셰필드", "LUT": "루턴",
    # 라리가
    "RMA": "레알마드리드", "BAR": "바르셀로나", "ATM": "아틀레티코", "SEV": "세비야",
    "ATH": "아틀레틱", "RSO": "레알소시에다드", "VIL": "비야레알", "BET": "베티스",
    "VAL": "발렌시아", "GIR": "지로나", "CEL": "셀타", "OSA": "오사수나",
    "RAY": "라요", "MLL": "마요르카", "GET": "헤타페", "ALV": "알라베스",
    # 튀르키예 — 챔피언스리그 등 다른 대회에서도 같은 이름이 나오게 통일
    "FEN": "페네르바흐체",
    # 세리에A
    "JUV": "유벤투스", "INT": "인터밀란", "ACM": "AC밀란", "NAP": "나폴리",
    "ROM": "로마", "LAZ": "라치오", "ATA": "아탈란타", "FIO": "피오렌티나",
    "BOL": "볼로냐", "UDI": "우디네세", "GEN": "제노아",
    # 분데스리가
    "BAY": "바이에른", "BVB": "도르트문트", "LEV": "레버쿠젠", "RBL": "라이프치히",
    "SGE": "프랑크푸르트", "VFB": "슈투트가르트", "WOB": "볼프스부르크",
    "BMG": "묀헨글라트바흐", "SCF": "프라이부르크", "M05": "마인츠",
    "B04": "레버쿠젠", "FCA": "아우크스부르크", "HSV": "함부르크", "KOE": "쾰른",
    "FCU": "우니온 베를린", "S04": "샬케", "SVW": "브레멘", "TSG": "호펜하임",
    "ELV": "엘버스베르크",
}

# NFL 32팀 — 약어가 NBA·MLB와 겹쳐서(CHI·DEN·LAC·SF) 리그별 사전으로 따로 쓴다
NFL_TEAMS_KO = {
    "BUF": "버팔로", "MIA": "마이애미", "NE": "뉴잉글랜드", "NYJ": "뉴욕제츠",
    "BAL": "볼티모어", "CIN": "신시내티", "CLE": "클리블랜드", "PIT": "피츠버그",
    "HOU": "휴스턴", "IND": "인디애나폴리스", "JAX": "잭슨빌", "TEN": "테네시",
    "DEN": "덴버", "KC": "캔자스시티", "LV": "라스베이거스", "LAC": "LA차저스",
    "DAL": "댈러스", "NYG": "뉴욕자이언츠", "PHI": "필라델피아", "WAS": "워싱턴",
    "CHI": "시카고", "DET": "디트로이트", "GB": "그린베이", "MIN": "미네소타",
    "ATL": "애틀랜타", "CAR": "캐롤라이나", "NO": "뉴올리언스", "TB": "탬파베이",
    "ARI": "애리조나", "LAR": "LA램스", "SF": "샌프란시스코", "SEA": "시애틀",
}

# 튀르키예 쉬페르리그 18팀 (GEN은 세리에A 제노아와 겹침)
TUR_TEAMS_KO = {
    "GAL": "갈라타사라이", "FEN": "페네르바흐체", "BES": "베식타스", "TRAB": "트라브존스포르",
    "IBFK": "바샥셰히르", "KAS": "카슴파샤", "KOC": "코자엘리스포르", "AMED": "아메드스포르",
    "COR": "초룸", "GOZ": "괴즈테페", "CAY": "차이쿠르리제스포르", "ERZ": "에르주룸",
    "ALA": "알라냐스포르", "GEN": "겐츨레르비를리이", "KNY": "코니아스포르", "GAZ": "가즈안테프",
    "SAM": "삼순스포르", "EYU": "아이윕스포르",
}

# 국가대표 — CHI(칠레)·DEN(덴마크)·COL(콜롬비아)처럼 클럽 약어와 겹치는 게 많아 리그별 사전으로 쓴다
INT_TEAMS_KO = {
    "KOR": "대한민국", "PRK": "북한", "JPN": "일본", "CHN": "중국", "AUS": "호주",
    "IRN": "이란", "IRQ": "이라크", "KSA": "사우디아라비아", "QAT": "카타르", "UAE": "아랍에미리트",
    "UZB": "우즈베키스탄", "JOR": "요르단", "SYR": "시리아", "LIB": "레바논", "KUW": "쿠웨이트",
    "BHR": "바레인", "PLE": "팔레스타인", "YEM": "예멘", "OMA": "오만", "THA": "태국",
    "VIE": "베트남", "IDN": "인도네시아", "MAS": "말레이시아", "SIN": "싱가포르", "IND": "인도",
    "KGZ": "키르기스스탄", "KAZ": "카자흐스탄", "TAJ": "타지키스탄", "TKM": "투르크메니스탄", "HKG": "홍콩",
    "BRA": "브라질", "ARG": "아르헨티나", "URU": "우루과이", "COL": "콜롬비아", "ECU": "에콰도르",
    "PER": "페루", "CHI": "칠레", "PAR": "파라과이", "BOL": "볼리비아", "VEN": "베네수엘라",
    "MEX": "멕시코", "USA": "미국", "CAN": "캐나다", "CRC": "코스타리카", "HON": "온두라스",
    "PAN": "파나마", "JAM": "자메이카", "DOM": "도미니카공화국", "HAI": "아이티", "SLV": "엘살바도르",
    "GER": "독일", "FRA": "프랑스", "ESP": "스페인", "ENG": "잉글랜드", "ITA": "이탈리아",
    "POR": "포르투갈", "NED": "네덜란드", "BEL": "벨기에", "CRO": "크로아티아", "SUI": "스위스",
    "DEN": "덴마크", "SWE": "스웨덴", "NOR": "노르웨이", "FIN": "핀란드", "ISL": "아이슬란드",
    "POL": "폴란드", "CZE": "체코", "SVK": "슬로바키아", "SVN": "슬로베니아", "HUN": "헝가리",
    "AUT": "오스트리아", "GRE": "그리스", "TUR": "튀르키예", "SRB": "세르비아", "ROU": "루마니아",
    "BUL": "불가리아", "UKR": "우크라이나", "RUS": "러시아", "SCO": "스코틀랜드", "WAL": "웨일스",
    "NIR": "북아일랜드", "IRL": "아일랜드", "ALB": "알바니아", "MKD": "북마케도니아", "BIH": "보스니아",
    "GEO": "조지아", "ISR": "이스라엘", "AZE": "아제르바이잔", "ARM": "아르메니아", "EST": "에스토니아",
    "LVA": "라트비아", "LTU": "리투아니아", "BLR": "벨라루스", "MDA": "몰도바", "LUX": "룩셈부르크",
    "AND": "안도라", "GIB": "지브롤터", "LIE": "리히텐슈타인", "MLT": "몰타", "FRO": "페로제도",
    "KOS": "코소보", "CYP": "키프로스", "MNE": "몬테네그로",
    "MAR": "모로코", "SEN": "세네갈", "NGA": "나이지리아", "EGY": "이집트", "ALG": "알제리",
    "TUN": "튀니지", "CMR": "카메룬", "GHA": "가나", "CIV": "코트디부아르", "MLI": "말리",
    "BFA": "부르키나파소", "RSA": "남아프리카공화국", "COD": "콩고민주공화국", "ZAM": "잠비아", "ANG": "앙골라",
    "ETH": "에티오피아", "KEN": "케냐", "UGA": "우간다", "TAN": "탄자니아", "MOZ": "모잠비크",
    "GAB": "가봉", "GUI": "기니", "GAM": "감비아", "BEN": "베냉", "TOG": "토고",
    "NIG": "니제르", "CPV": "카보베르데", "EQG": "적도기니", "SUD": "수단", "LBY": "리비아",
    "NZL": "뉴질랜드", "TAH": "타히티", "FIJ": "피지", "SOL": "솔로몬제도", "VAN": "바누아투",
    "COK": "쿡제도", "PNG": "파푸아뉴기니", "NCL": "뉴칼레도니아",
    "TRI": "트리니다드 토바고",  # ESPN은 Trinidad and Tobago 를 TRI 로 준다
    "TJK": "타지키스탄",          # ESPN은 Tajikistan 을 TJK 로 준다(위 TAJ 와 함께 둔다)
}

STATE_KO = {"pre": "예정", "in": "진행 중", "post": "종료"}
GROUP_KO = {
    "American League": "아메리칸리그", "National League": "내셔널리그",
    "Eastern Conference": "동부", "Western Conference": "서부",
    "Eastern": "동부", "Western": "서부",
    "AFC": "AFC", "NFC": "NFC",
    "American Football Conference": "AFC", "National Football Conference": "NFC",
}
DIRTY: set[str] = set()

# 아이 화면에 올리지 않는 주제
BANNED = [
    "sex", "porn", "nude", "rape", "murder", "killed", "dead", "death", "suicide",
    "drug", "cocaine", "arrest", "arrested", "jail", "prison", "lawsuit", "court",
    "gambling", "betting", "scandal", "affair", "divorce", "dating", "rumor",
    "politics", "president", "election", "war", "shooting", "crash", "disaster",
    "성폭력", "성추행", "성희롱", "음란", "도박", "마약", "사망", "숨진", "살해", "자살",
    "구속", "기소", "재판", "소송", "고소", "경찰", "검찰", "압수수색", "논란", "스캔들",
    "이혼", "열애", "정치", "대통령", "음주", "폭행", "폭력", "시위", "강제철거", "징계",
    "사고사", "변사", "시신", "성매매", "불법", "마약류", "협박", "공갈",
    "시의원", "구의원", "도의원", "국회의원", "지원금", "감액", "예산",
]


def budget_ok(start, limit=420):
    return (time.time() - start) < limit


def http_get(url: str, timeout: int = 15, retries: int = 1) -> bytes:
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json,*/*"})
            with urllib.request.urlopen(req, timeout=timeout) as res:
                return res.read()
        except Exception as exc:  # noqa: BLE001
            last = exc
            if attempt < retries:
                time.sleep(1.0)
    raise RuntimeError(f"{type(last).__name__}: {last} @ {url[:80]}")


def get_json(url: str) -> dict:
    return json.loads(http_get(url).decode("utf-8", "replace"))


def write_json(name: str, obj) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    path = os.path.join(DATA_DIR, name)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, separators=(",", ":"))
        fh.write("\n")
    print(f"  → {name} ({os.path.getsize(path) / 1024:.1f} KB)", flush=True)


def read_json(name: str, default=None):
    try:
        with open(os.path.join(DATA_DIR, name), encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:  # noqa: BLE001
        return default


# 약어가 리그마다 겹치는 경우(예: MIL = 밀워키 벅스 / AC밀란) 리그별로 먼저 본다
# ESPN은 분데스리가 바이에른을 MUN, 프리미어리그 맨유도 MUN으로 준다 → 리그별 사전이 없으면
# '바이에른'이 '맨유'로 나온다. 라리가 레반테(LEV)도 분데스리가 레버쿠젠과 겹친다.
GER_TEAMS_KO = {
    "B04": "레버쿠젠", "BMG": "묀헨글라트바흐", "DOR": "도르트문트", "ELV": "엘버스베르크",
    "FCA": "아우크스부르크", "FCU": "우니온 베를린", "HSV": "함부르크", "KOE": "쾰른",
    "M05": "마인츠", "MUN": "바이에른", "RBL": "라이프치히", "S04": "샬케",
    "SCF": "프라이부르크", "SCP": "파더보른", "SGE": "프랑크푸르트", "SVW": "브레멘",
    "TSG": "호펜하임", "VFB": "슈투트가르트",
}
ESP_TEAMS_KO = {
    "ALA": "알라베스", "ATH": "아틀레틱", "ATM": "아틀레티코", "BAR": "바르셀로나",
    "BET": "베티스", "CEL": "셀타", "DEP": "데포르티보", "ELC": "엘체", "ESP": "에스파뇰",
    "GET": "헤타페", "LEV": "레반테", "MCF": "말라가", "OSA": "오사수나", "RAC": "라싱",
    "RAY": "라요", "RMA": "레알마드리드", "RSO": "레알소시에다드", "SEV": "세비야",
    "VAL": "발렌시아", "VIL": "비야레알",
}
ENG_TEAMS_KO = {
    "ARS": "아스널", "AVL": "애스턴빌라", "BHA": "브라이턴", "BOU": "본머스",
    "BRE": "브렌트퍼드", "CHE": "첼시", "COV": "코번트리", "CRY": "크리스털팰리스",
    "EVE": "에버턴", "FUL": "풀럼", "HUL": "헐", "IPS": "입스위치", "LEE": "리즈",
    "LIV": "리버풀", "MAN": "맨체스터 유나이티드", "MNC": "맨체스터 시티", "NEW": "뉴캐슬",
    "NFO": "노팅엄", "SUN": "선덜랜드", "TOT": "토트넘",
}
FRA_TEAMS_KO = {   # 리그1 (프랑스)
    "PSG": "파리 생제르맹", "LILL": "릴", "LYON": "리옹", "REN": "렌", "TRY": "트루아",
    "AUX": "오세르", "MON": "모나코", "RCL": "랑스", "OLM": "마르세유", "TOU": "툴루즈",
    "STR": "스트라스부르", "LOR": "로리앙", "NICE": "니스", "MNS": "르망", "HAC": "르아브르",
    "PAR": "파리 FC", "BRE": "브레스트", "ANG": "앙제",
}
UCL_TEAMS_KO = {
    "MIL": "AC밀란", "TOR": "토리노", "ROM": "로마", "ROMA": "로마", "INT": "인터밀란", "JUV": "유벤투스",
    "NAP": "나폴리", "LAZ": "라치오", "ATA": "아탈란타", "MUN": "바이에른", "SCP": "스포르팅",
    "PSG": "파리 생제르맹", "PSV": "PSV 에인트호번", "DOR": "도르트문트", "VFB": "슈투트가르트",
    "RBL": "라이프치히", "FEN": "페네르바흐체",
}
KO_BY_LEAGUE = {
    "soccer/ger.1": GER_TEAMS_KO,
    "soccer/esp.1": ESP_TEAMS_KO,
    "soccer/eng.1": ENG_TEAMS_KO,
    "soccer/ita.1": {"MIL": "AC밀란", "TOR": "토리노", "ROM": "로마", "ROMA": "로마", "INT": "인터밀란",
                     "JUV": "유벤투스", "NAP": "나폴리", "LAZ": "라치오", "ATA": "아탈란타",
                     "FIO": "피오렌티나", "BOL": "볼로냐", "UDI": "우디네세", "GEN": "제노아",
                     "SAS": "사수올로", "LEC": "레체", "PAR": "파르마", "COMO": "코모",
                     "CAG": "칼리아리", "MON": "몬차", "FRO": "프로시논", "VEN": "베네치아"},
    "soccer/fra.1": FRA_TEAMS_KO,
    "soccer/uefa.champions": UCL_TEAMS_KO,
    "football/nfl": NFL_TEAMS_KO,
    "soccer/tur.1": TUR_TEAMS_KO,
}
for _intl in INTL_KEYS:
    KO_BY_LEAGUE[_intl] = INT_TEAMS_KO


def team_ko(team: dict, league_key: str = "") -> str:
    abbr = (team.get("abbreviation") or "").upper()
    override = (KO_BY_LEAGUE.get(league_key) or {}).get(abbr)
    if override:
        return override
    if abbr and abbr in TEAMS_KO:
        return TEAMS_KO[abbr]
    name = team.get("shortDisplayName") or team.get("name") or team.get("displayName") or ""
    if not name:
        return ""
    # 모르는 팀은 한 번만 번역해서 사전에 저장한다 (다음 실행부터는 바로 사용)
    ko = translate(name)
    if ko and ko != name and abbr:
        TEAMS_KO[abbr] = ko
        DIRTY.add(abbr)
    return ko


def logo_of(team: dict) -> str:
    logos = team.get("logos") or []
    if logos:
        return logos[0].get("href") or ""
    if team.get("logo"):
        return team["logo"]
    return ""


def status_ko(comp: dict, sport: str) -> tuple[str, str]:
    st = comp.get("status") or {}
    stype = (st.get("type") or {})
    name = str(stype.get("name") or "").upper()
    # 연기·취소·중단된 경기는 ESPN 이 state='post'(또는 pre)로 내려 주기도 한다.
    # 그대로 두면 '종료 0:0' 또는 '예정'으로 앱에 남아 일정에 없는 경기가 계속 보인다.
    if "POSTPONED" in name or "SUSPENDED" in name or "CANCEL" in name:
        return "cancel", ("연기" if "POSTPONED" in name else "중단" if "SUSPENDED" in name else "취소")
    state = stype.get("state") or "pre"
    period = st.get("period") or 0
    clock = (st.get("displayClock") or "").strip()
    detail = stype.get("shortDetail") or stype.get("detail") or ""
    if state == "pre":
        return "upcoming", ""
    if state == "post":
        return "done", "종료"
    # 진행 중
    if sport == "농구":
        label = f"{period}쿼터" if period else "진행 중"
    elif sport == "야구":
        label = f"{period}회" if period else "진행 중"
    elif sport in ("해외축구", "축구", "국제대회"):
        label = "후반" if period >= 2 else "전반"
        if clock:
            label += f" {clock}"
    elif sport == "미식축구":
        words = f"{stype.get('description') or ''} {detail}".lower()
        if "half" in words:
            label = "하프타임"
        elif period and period > 4:
            label = "연장"
        elif period:
            label = f"{period}쿼터" + (f" {clock}" if clock else "")
        else:
            label = "진행 중"
    else:
        label = "진행 중"
    return "live", label


def to_game(event: dict, league: dict) -> dict | None:
    comps = event.get("competitions") or []
    if not comps:
        # 골프처럼 대회 하나가 이벤트인 경우
        name = event.get("name") or event.get("shortName") or ""
        if not name:
            return None
        st = event.get("status") or {}
        state = ((st.get("type") or {}).get("state")) or "pre"
        return {
            "id": event.get("id") or name,
            "sport": league["sport"], "emoji": SPORT_EMOJI[league["sport"]],
            "league": league["espn"], "leagueName": league["name"],
            "time": "", "date": "", "state": {"pre": "upcoming", "in": "live", "post": "done"}.get(state, "upcoming"),
            "status": "", "home": {"name": name, "code": "", "emblem": "", "score": None},
            "away": {"name": "", "code": "", "emblem": "", "score": None},
            "winner": "DRAW", "stadium": "", "channel": "", "onAir": False,
        }
    comp = comps[0]
    competitors = comp.get("competitors") or []
    home = next((c for c in competitors if c.get("homeAway") == "home"), None)
    away = next((c for c in competitors if c.get("homeAway") == "away"), None)
    if not home or not away:
        return None
    state, status_text = status_ko(comp, league["sport"])
    dt_raw = event.get("date") or comp.get("date") or ""
    time_text = ""
    date_text = ""
    if dt_raw:
        try:
            dt = datetime.fromisoformat(dt_raw.replace("Z", "+00:00")).astimezone(KST)
            time_text = dt.strftime("%H:%M")
            date_text = dt.strftime("%Y-%m-%d")
        except Exception:  # noqa: BLE001
            pass
    home_team = home.get("team") or {}
    away_team = away.get("team") or {}
    home_score = home.get("score")
    away_score = away.get("score")
    try:
        home_score = int(float(home_score)) if home_score not in (None, "") else None
        away_score = int(float(away_score)) if away_score not in (None, "") else None
    except Exception:  # noqa: BLE001
        pass
    venue = ((comp.get("venue") or {}).get("fullName")) or ""
    return {
        "id": str(event.get("id") or comp.get("id") or ""),
        "sport": league["sport"], "emoji": SPORT_EMOJI[league["sport"]],
        "league": league["espn"], "leagueName": league["name"],
        "time": time_text, "date": date_text, "state": state, "status": status_text,
        # 전후반·쿼터·이닝 점수 — 요약 팝업의 점수표에 그대로 쓴다(요약 파일이 없어도 보인다)
        "ph": _linescores(home), "pa": _linescores(away),
        "home": {"name": team_ko(home_team, league["espn"]), "code": home_team.get("abbreviation") or "",
                 "emblem": logo_of(home_team), "score": home_score},
        "away": {"name": team_ko(away_team, league["espn"]), "code": away_team.get("abbreviation") or "",
                 "emblem": logo_of(away_team), "score": away_score},
        "winner": "HOME" if home.get("winner") else ("AWAY" if away.get("winner") else "DRAW"),
        "stadium": venue, "channel": "", "onAir": state == "live",
    }


def is_korea_team(team: dict) -> bool:
    """대한민국 국가대표인지 — 약어(KOR)를 먼저 보고, 없으면 영문 표기를 본다."""
    if (team.get("abbreviation") or "").upper() in KOREA_ABBRS:
        return True
    if str(team.get("id") or "") == "451":   # ESPN 축구 국가대표 'South Korea' id
        return True
    name = (team.get("displayName") or team.get("shortDisplayName") or team.get("name") or "").strip().lower()
    return name in KOREA_NAMES


def event_has_korea(event: dict) -> bool:
    for comp in event.get("competitions") or []:
        for side in comp.get("competitors") or []:
            if is_korea_team(side.get("team") or {}):
                return True
    return False


def fetch_scoreboard(league: dict, date_str: str) -> list[dict]:
    url = f"{SITE}/{league['espn']}/scoreboard?dates={date_str}&limit=50"
    payload = get_json(url)
    out = []
    for ev in payload.get("events") or []:
        # 친선경기는 대한민국 경기만 (다른 나라끼리의 평가전은 앱에 올리지 않는다)
        if league.get("koreaOnly") and not event_has_korea(ev):
            continue
        game = to_game(ev, league)
        if game:
            out.append(game)
    return out


# ══ 한국 리그 (K리그·KBO·KBL·V리그) ═════════════════════════╗
# ESPN에는 KBO·KBL·V리그가 없고, K리그는 코드가 없어서(400) 공식 사이트 JSON을 직접 받는다.
# KBO는 경기 API가 막혀 있어(비시즌이라 지금은 경기가 없다) 순위·소식만 담는다.
KLEAGUE = "https://www.kleague.com"
KBL_API = "https://api.kbl.or.kr"
# KBL 선수 신상(키·몸무게·생년월일·국적) — 시즌 선수 명단이 통째로 오는 스탯 서버
KBL_STATS = "https://api-stats.kbl.or.kr"
KOVO_API = "https://user-api.kovo.co.kr"
KBO_RANK = "https://www.koreabaseball.com/Record/TeamRank/TeamRankDaily.aspx"

# ══ 국내 팀 로고 — 앱과 같은 곳(sports/assets/logos/)에 내려둔 파일 ══════════
# 외부 CDN 핫링크가 느리거나 막혀도 깨지지 않게 로컬 SVG·PNG 를 상대경로로 연결한다.
LOGO_BASE = "./assets/logos"
KBO_LOGO = {   # KBO 구단 약칭 → 엠블럼 (koreabaseball.com 공식)
    "KIA": "kbo-HT.png", "KT": "kbo-KT.png", "LG": "kbo-LG.png", "롯데": "kbo-LT.png",
    "NC": "kbo-NC.png", "삼성": "kbo-SS.png", "키움": "kbo-WO.png", "SSG": "kbo-SK.png",
    "한화": "kbo-HH.png", "두산": "kbo-OB.png",
}


def kbo_logo(name: str) -> str:
    f = KBO_LOGO.get((name or "").strip())
    return f"{LOGO_BASE}/{f}" if f else ""


def kbl_logo(logo_class: str) -> str:
    """KBL 경기·순위의 teamLogoClass(kgc, kcc …) → 로컬 엠블럼"""
    c = (logo_class or "").strip()
    return f"{LOGO_BASE}/kbl-{c}.svg" if c and c != "kbl" else ""


def kleague_logo(team_id: str) -> str:
    """kleague.com 구단 코드(K01 …) → 로컬 엠블럼"""
    t = (team_id or "").strip().upper()
    return f"{LOGO_BASE}/kleague-{t}.png" if t.startswith("K") else ""


def kovo_logo(url: str) -> str:
    """cdn.kovo.co.kr/emblems/xxx.svg → 로컬 ./assets/logos/kovo-xxx.svg"""
    base = os.path.basename(str(url or "").split("?")[0])
    return f"{LOGO_BASE}/kovo-{base}" if base else ""


KR_HEADERS = {
    "User-Agent": UA,
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "ko-KR,ko;q=0.9",
}
KBL_HEADERS = {"Channel": "WEB", "TeamCode": "", "lang": "ko", "X-Requested-With": "XMLHttpRequest"}
# KBL 스탯 서버(kbl-api·api-stats)는 Referer 가 없으면 401·403 으로 막는다(공식 사이트에서 부르는 주소).
KBL_STATS_HEADERS = {"Referer": "https://www.kbl.or.kr/"}

V_TEAMS_KO = {
    "1001": "대한항공", "1002": "삼성화재", "1004": "KB손해보험", "1005": "현대캐피탈",
    "1006": "한국전력", "1008": "OK저축은행", "1009": "우리카드",
    "2001": "현대건설", "2002": "한국도로공사", "2003": "정관장", "2004": "흥국생명",
    "2005": "GS칼텍스", "2006": "IBK기업은행", "2008": "SOOP",
}

# KBL 구단 이름 — 1군 순위표는 정식명('원주 DB')인데, D리그·EASL 경기 목록은 약칭('DB')이나
# 붙여 쓴 이름('고양소노')으로 줘서 앱의 '우리 팀' 목록에 같은 구단이 두 번 나왔다.
# 수집 단계에서 정식명으로 맞춰 data/*.json 에 한 이름만 남긴다. (앱 쪽 이름표와 같은 내용)
KBL_TEAMS_KO = {
    "DB": "원주 DB", "원주DB": "원주 DB", "원주 DB 프로미": "원주 DB",
    "KCC": "부산 KCC", "부산KCC": "부산 KCC", "부산 KCC 이지스": "부산 KCC",
    "소노": "고양 소노", "고양소노": "고양 소노", "고양 소노 스카이거너스": "고양 소노",
    "한국가스공사": "대구 한국가스공사", "대구한국가스공사": "대구 한국가스공사",
    "대구 한국가스공사 페가수스": "대구 한국가스공사",
    "삼성": "서울 삼성", "서울삼성": "서울 삼성", "서울 삼성 썬더스": "서울 삼성",
    "현대모비스": "울산 현대모비스", "울산현대모비스": "울산 현대모비스",
    "울산 현대모비스 피버스": "울산 현대모비스",
    "KT": "수원 KT", "수원KT": "수원 KT", "수원 KT 소닉붐": "수원 KT",
    "LG": "창원 LG", "창원LG": "창원 LG", "창원 LG 세이커스": "창원 LG",
    "SK": "서울 SK", "서울SK": "서울 SK", "서울 SK 나이츠": "서울 SK",
    "정관장": "안양 정관장", "안양정관장": "안양 정관장", "안양 정관장 레드부스터스": "안양 정관장",
}


def kbl_name(raw: str) -> str:
    """KBL 팀 이름을 정식명으로 — 약칭·붙여 쓴 이름·풀네임 모두 같은 구단으로 모은다.
    D리그 전용 팀('상무')과 EASL 초청팀은 사전에 없으니 그대로 둔다."""
    n = (raw or "").strip()
    if not n:
        return n
    return KBL_TEAMS_KO.get(n) or KBL_TEAMS_KO.get(n.replace(" ", "")) or n


# ── KBL 연봉 (KBL 공시 보수) ────────────────────────────────
# KBL 스탯 서버의 시즌 선수 명단(/api/players)에는 basePay·yearPay 칸이 있지만
# 2026-27(시즌코드 49) 624명 전원이 0.0 이다 — 개인 연봉을 API로는 주지 않는다.
# 그래서 KBL이 선수 등록을 마감하며 공시한 2026-27 보수(연봉+인센티브) 중
# **공개된 값**(리그 TOP5 + 10개 구단 TOP3)만 표로 둔다. 외국 선수는 공시 대상이 아니라 없다.
# 출처: KBL 「2026-2027 KBL 선수등록 마감 결과 안내」(2026-06-30) —
#       서울신문·스포츠조선·톱스타뉴스·바스켓코리아 보도로 교차 확인.
# 다음 시즌 공시가 나오면 이 표를 갈아 끼운다(표에 없는 선수는 null → 카드에서 줄을 숨긴다).
KBL_SALARY_SEASON = "2026-27"
KBL_SALARY = {
    ("고양 소노", "이정현"): 720_000_000, ("고양 소노", "최승욱"): 420_000_000,
    ("고양 소노", "이재도"): 400_000_000,
    ("서울 SK", "안영준"): 750_000_000, ("서울 SK", "김낙현"): 470_000_000,
    ("서울 SK", "오재현"): 290_000_000,
    ("수원 KT", "김선형"): 600_000_000, ("수원 KT", "하윤기"): 500_000_000,
    ("수원 KT", "한희원"): 270_000_000,
    ("부산 KCC", "허훈"): 800_000_000, ("부산 KCC", "허웅"): 550_000_000,
    ("부산 KCC", "최준용"): 450_000_000,
    ("안양 정관장", "변준형"): 800_000_000, ("안양 정관장", "박지훈"): 500_000_000,
    ("안양 정관장", "김종규"): 400_000_000,
    ("창원 LG", "양홍석"): 750_000_000, ("창원 LG", "양준석"): 400_000_000,
    ("창원 LG", "정인덕"): 350_000_000, ("창원 LG", "유기상"): 350_000_000,
    ("원주 DB", "강상재"): 650_000_000, ("원주 DB", "이정현"): 400_000_000,
    ("원주 DB", "정효근"): 360_000_000,
    ("울산 현대모비스", "이승현"): 650_000_000, ("울산 현대모비스", "서명진"): 450_000_000,
    ("울산 현대모비스", "조한진"): 300_000_000,
    ("대구 한국가스공사", "정성우"): 400_000_000, ("대구 한국가스공사", "박준영"): 400_000_000,
    ("대구 한국가스공사", "김국찬"): 370_000_000,
    ("서울 삼성", "이대성"): 300_000_000, ("서울 삼성", "한호빈"): 250_000_000,
    ("서울 삼성", "이근휘"): 230_000_000,
}


def kbl_salary(team: str, name: str) -> dict | None:
    """KBL 공시 보수 — 같은 이름이 두 구단에 있어 팀까지 함께 본다."""
    amount = KBL_SALARY.get((team, (name or "").strip()))
    if not amount:
        return None
    return {"amount": amount, "currency": "KRW", "kind": "comp", "season": KBL_SALARY_SEASON}


def kr_get_json(url: str, extra_headers: dict | None = None) -> dict | list:
    headers = dict(KR_HEADERS)
    headers.update(extra_headers or {})
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=20) as res:
        return json.loads(res.read().decode("utf-8", "replace"))


def kr_post_json(url: str, payload: dict) -> dict | list:
    headers = dict(KR_HEADERS)
    headers["Content-Type"] = "application/json"
    headers["Referer"] = KLEAGUE + "/schedule.do"
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers)
    with urllib.request.urlopen(req, timeout=20) as res:
        return json.loads(res.read().decode("utf-8", "replace"))


def kr_game(gid, sport, league, league_name, date, time, state, status,
            home, hscore, away, ascore, stadium="", hemblem="", aemblem="") -> dict:
    return {
        "id": gid, "sport": sport, "emoji": SPORT_EMOJI.get(sport, "🏅"),
        "league": league, "leagueName": league_name, "time": time, "date": date,
        "state": state, "status": status,
        "home": {"name": home, "code": "", "emblem": hemblem, "score": hscore},
        "away": {"name": away, "code": "", "emblem": aemblem, "score": ascore},
        "winner": ("HOME" if (hscore or 0) > (ascore or 0) else "AWAY" if (ascore or 0) > (hscore or 0) else "DRAW"),
        "stadium": stadium, "channel": "", "onAir": state == "live",
    }


# ── 상태 안전장치 ────────────────────────────────────────────────
# 아직 시작 전인데 LIVE, 끝났는데 LIVE 로 남는 일을 종목별 최대 경기 시간으로 한 번 더 막는다.
# 수집처(KBL·KOVO·K리그·ESPN)가 상태를 잘못 주거나 늦게 고쳐도 앱에는 맞는 상태만 간다.
MAX_LIVE_HOURS = {
    "농구": 3.0, "해외농구": 3.0, "배구": 4.0, "축구": 3.0, "해외축구": 3.0,
    "국제대회": 3.0, "미식축구": 4.5, "야구": 5.5, "해외야구": 5.5,
}
EARLY_LIVE_MARGIN = timedelta(minutes=20)      # 시작 20분 전부터는 LIVE 허용(지연 시작·준비 시간)


def guard_states(games: list[dict], now: datetime) -> list[dict]:
    """시작 시각과 종목별 경기 길이로 LIVE 를 한 번 더 검증한다.

    - 시작 20분 넘게 남았는데 LIVE → 예정
    - 시작하고 종목 최대 시간을 넘겼는데 LIVE → 점수가 있으면 종료, 없으면 연기(취소) 표시
    """
    for g in games:
        start_text = f"{g.get('date') or ''} {g.get('time') or ''}".strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", start_text):
            continue
        try:
            start = datetime.strptime(start_text, "%Y-%m-%d %H:%M").replace(tzinfo=KST)
        except ValueError:
            continue
        if g.get("state") != "live":
            continue
        maxh = MAX_LIVE_HOURS.get(str(g.get("sport") or ""), 4.0)
        if start - now > EARLY_LIVE_MARGIN:
            g.update({"state": "upcoming", "status": "", "onAir": False,
                      "home": {**g["home"], "score": None}, "away": {**g["away"], "score": None},
                      "winner": "DRAW"})
        elif now - start > timedelta(hours=maxh):
            has_score = g["home"].get("score") is not None or g["away"].get("score") is not None
            g.update({"state": "done" if has_score else "cancel",
                      "status": "종료" if has_score else "연기", "onAir": False})
    return games


def game_window(now: datetime) -> set[str]:
    return {(now + timedelta(days=d)).strftime("%Y-%m-%d") for d in (-1, 0, 1)}


def kleague_games(now: datetime) -> list[dict]:
    """K리그1·2 — kleague.com 공식 JSON."""
    out: list[dict] = []
    months = set()
    for d in (-1, 0, 1):
        day = now + timedelta(days=d)
        months.add((day.year, day.month))
    window = game_window(now)
    for (year, month) in sorted(months):
        for lid, lname in ((1, "K리그1"), (2, "K리그2")):
            try:
                data = kr_post_json(f"{KLEAGUE}/getScheduleList.do", {"year": year, "month": month, "leagueId": lid})
            except Exception as exc:  # noqa: BLE001
                print(f"  {lname} 일정 실패: {exc}", flush=True)
                continue
            for m in ((data or {}).get("data") or {}).get("scheduleList") or []:
                date = (m.get("gameDate") or "").replace(".", "-")
                if date not in window:
                    continue
                raw = (m.get("gameStatus") or "").strip().upper()
                if raw.startswith("F"):
                    state, status = "done", "종료"
                elif raw == "HF":
                    state, status = "live", "하프타임"
                elif raw in ("1H", "2H"):
                    state, status = "live", ("전반" if raw == "1H" else "후반")
                elif raw in ("P", "POSTPONED"):
                    state, status = "cancel", "연기"
                elif raw in ("C", "CANCEL", "CANCELED", "CANCELLED"):
                    state, status = "cancel", "취소"
                else:
                    # 모르는 코드는 LIVE 로 단정하지 않는다 — 일정에 없는 경기가 '경기 중'으로
                    # 보이던 문제(KBL D리그, 11-26 제보)를 다른 종목으로 넓히지 않기 위해서다.
                    state, status = "upcoming", ""
                hg = m.get("homeGoal")
                ag = m.get("awayGoal")
                hscore = hg if state != "upcoming" else None
                ascore = ag if state != "upcoming" else None
                out.append(kr_game(
                    f"kleague-{m.get('gameId')}", "축구", f"kleague.{lid}", lname,
                    date, (m.get("gameTime") or "").strip(), state, status,
                    (m.get("homeTeamName") or "").strip(), hscore,
                    (m.get("awayTeamName") or "").strip(), ascore,
                    (m.get("fieldName") or "").strip(),
                    kleague_logo(m.get("homeTeam")), kleague_logo(m.get("awayTeam")),
                ))
    return out


def kleague_standings() -> list[dict]:
    data = kr_post_json(f"{KLEAGUE}/api/clubRank.do", {"year": datetime.now(KST).year})
    body = (data or {}).get("data") or {}
    out = []
    for lid, key, name in ((1, "league1", "K리그1"), (2, "league2", "K리그2")):
        rows = []
        for r in body.get(key) or []:
            rows.append({
                "rank": int(r.get("rank") or len(rows) + 1),
                "team": (r.get("teamName") or "").strip(),
                "emblem": kleague_logo(r.get("teamId")),
                "games": r.get("gameCount"),
                "w": r.get("winCnt"), "d": r.get("tieCnt"), "l": r.get("lossCnt"),
                "rate": None, "points": r.get("gainPoint"), "last5": "", "group": "",
            })
        if not rows:
            continue
        rows.sort(key=lambda x: (-float(x.get("points") or 0), -float(x.get("w") or 0)))
        for i, r in enumerate(rows, start=1):
            r["rank"] = i
        out.append({"id": f"kleague.{lid}", "sport": "축구", "name": name,
                    "season": str(datetime.now(KST).year), "metric": "pts",
                    "teamCount": len(rows), "rows": rows})
    return out


def kbo_standings() -> list[dict]:
    """KBO — 공식 기록 페이지 HTML 표 파싱 (경기 API는 막혀 있음)."""
    raw = http_get(KBO_RANK).decode("utf-8", "replace")
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", raw, re.S):
        cells = [html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", c))).strip()
                 for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S)]
        if len(cells) < 7 or not cells[0].isdigit():
            continue
        try:
            games, w, l, d = int(cells[2]), int(cells[3]), int(cells[4]), int(cells[5])
        except Exception:  # noqa: BLE001
            continue
        rate = (w / (w + l)) if (w + l) else 0.0
        rows.append({
            "rank": 0, "team": cells[1], "emblem": kbo_logo(cells[1]), "games": games, "w": w, "d": d, "l": l,
            "rate": f"{rate:.3f}", "points": None, "last5": "", "group": "",
        })
    if not rows:
        return []
    rows.sort(key=lambda x: (-float(x["rate"]), -float(x["w"])))
    for i, r in enumerate(rows, start=1):
        r["rank"] = i
    return [{"id": "kbo", "sport": "야구", "name": "KBO 리그", "season": str(datetime.now(KST).year),
             "metric": "pct", "teamCount": len(rows), "rows": rows}]


# KBL 공식 API(match/list?tcodeList=all)는 1군 정규시즌만 주지 않는다. 2군 D리그(D1)·
# EASL(EA)·올스타게임(AS)을 한 목록에 섞어서 준다. 1군/2군은 seasonGrade(1/2)로,
# 어느 대회인지는 seasonCategory·seasonName1 로 갈린다.
# D리그는 경희대 선승관에서 11:00~16:00 낮 시간에 열려서, 1군 일정이 없는 날(대표팀 휴식기)에
# '프로농구 KBL 경기'처럼 앱에 올라가고 시작 시각만 지나면 LIVE 로 표시됐다(2026-11-26 제보:
# "어제 프로농구 경기 중 아닌데 경기 중인 것처럼 나왔어. 한국가스공사 경기").
KBL_PRO_CATEGORIES = {"R", "PO", "CP", "OM"}    # 정규시즌·플레이오프·챔피언결정전·OPEN MATCH DAY
KBL_NOT_PRO_WORDS = ("D리그", "EASL", "올스타")


def kbl_is_pro(m: dict) -> bool:
    """KBL API 한 줄이 1군 프로 경기인가 — 2군 D리그·EASL·올스타게임은 앱에 올리지 않는다."""
    if str(m.get("seasonGrade") or "").strip() == "2":
        return False
    if "D리그" in str(m.get("seasonName1") or ""):
        return False
    cat = str(m.get("seasonCategory") or "").strip().upper()
    if cat and cat not in KBL_PRO_CATEGORIES:
        return False
    if any(word in str(m.get("seasonCategoryName") or "") for word in KBL_NOT_PRO_WORDS):
        return False
    return True


def kbl_games(now: datetime) -> list[dict]:
    lo = (now - timedelta(days=1)).strftime("%Y%m%d")
    hi = (now + timedelta(days=1)).strftime("%Y%m%d")
    data = kr_get_json(f"{KBL_API}/match/list?fromDate={lo}&toDate={hi}&tcodeList=all", KBL_HEADERS)
    out = []
    for m in data or []:
        date_raw = str(m.get("gameDate") or "")
        if len(date_raw) != 8:
            continue
        if not kbl_is_pro(m):
            continue                      # 2군 D리그·EASL·올스타게임은 1군 일정이 아니다
        tname_h, tname_a = m.get("tnameH"), m.get("tnameA")
        if not (tname_h and tname_a):
            continue                      # 한쪽 이름이 비면 카드에 '팀 vs' 로 깨진다 (EASL 초청팀 등)
        date = f"{date_raw[:4]}-{date_raw[4:6]}-{date_raw[6:]}"
        start = str(m.get("gameStart") or "")
        time_text = f"{start[:2]}:{start[2:4]}" if len(start) == 4 else ""
        # 상태는 KBL 이 주는 값(isEnded·isStarted)을 먼저 믿고, 시작 시각은 보조로만 쓴다.
        # KBL 은 isStarted 를 채워 주므로 "시작 시각이 지났다"만으로 LIVE 를 만들지 않는다.
        ended = int(m.get("isEnded") or 0) == 1
        started = int(m.get("isStarted") or 0) == 1
        by_clock = bool(time_text) and f"{date} {time_text}" <= now.strftime("%Y-%m-%d %H:%M")
        if ended:
            state, status = "done", "종료"
        elif started or by_clock:
            state, status = "live", "진행 중"
        else:
            state, status = "upcoming", ""
        hscore = m.get("scoreH") if state != "upcoming" else None
        ascore = m.get("scoreA") if state != "upcoming" else None
        out.append(kr_game(
            f"kbl-{m.get('gmkey')}", "농구", "kbl", "KBL", date, time_text, state, status,
            kbl_name(tname_h), hscore, kbl_name(tname_a), ascore,
            (m.get("stadiumname") or m.get("place") or "").strip() if isinstance(m.get("stadiumname"), str) else "",
            kbl_logo(m.get("logoH")), kbl_logo(m.get("logoA")),
        ))
    return out


def kbl_standings() -> list[dict]:
    data = kr_get_json(f"{KBL_API}/league/rank/team", KBL_HEADERS)
    rows = []
    for r in data or []:
        win, loss = int(r.get("win") or 0), int(r.get("loss") or 0)
        rate = (win / (win + loss)) if (win + loss) else 0.0
        rows.append({
            "rank": int(r.get("rank") or len(rows) + 1),
            "team": kbl_name(r.get("tname") or r.get("tnameF")),
            "emblem": kbl_logo(r.get("teamLogoClass")), "games": win + loss, "w": win, "d": int(r.get("draw") or 0), "l": loss,
            "rate": f"{rate:.3f}", "points": None, "last5": "", "group": "",
        })
    if not rows:
        return []
    rows.sort(key=lambda x: (-float(x["rate"]), -float(x["w"])))
    for i, r in enumerate(rows, start=1):
        r["rank"] = i
    return [{"id": "kbl", "sport": "농구", "name": "KBL", "season": "2026-27",
             "metric": "pct", "teamCount": len(rows), "rows": rows}]


def kovo_season() -> str:
    rank = kr_get_json(f"{KOVO_API}/main/game/league/team-rank", {"Referer": "https://www.kovo.co.kr/"})
    payload = (rank or {}).get("payload") or []
    return str(payload[0].get("season")) if payload else "023"


def kovo_games(now: datetime) -> list[dict]:
    season = kovo_season()
    data = kr_get_json(f"{KOVO_API}/stat/game-schedule?seasonCode={season}", {"Referer": "https://www.kovo.co.kr/"})
    content = ((data or {}).get("payload") or {}).get("content") or []
    window = game_window(now)
    out = []
    for m in content:
        date = str(m.get("gdate") or "")
        if date not in window:
            continue
        score = str(m.get("score") or "")
        nums = re.findall(r"\d+", score)
        hscore = int(nums[0]) if len(nums) >= 2 else None
        ascore = int(nums[1]) if len(nums) >= 2 else None
        time_text = str(m.get("gstime") or "")[:5]
        # 배구는 3세트를 먼저 따낸 3:0·3:1·3:2 로만 끝난다. KOVO API는 경기 중에도
        # result 를 채우고 중간 세트 스코어(0 : 1)를 주기 때문에, 그 값으로 '종료' 처리하면
        # 앱의 승부예측이 진 팀을 이긴 팀으로 채점해 버린다(11-21 삼성화재 0:1 → 3:1 사고).
        # 최종 세트 스코어 모양일 때만 종료로 본다.
        finished = len(nums) >= 2 and max(hscore, ascore) == 3 and min(hscore, ascore) <= 2
        # KOVO 는 끝난 경기에 종료 시각(getime, '21:25')과 경기 시간(sptime, '02:11')을 채우고,
        # 아직 안 열린 경기는 둘 다 빈 값·'0' 으로 준다. 세트 스코어가 3:x 모양이 아니어도
        # 이 두 값이 차 있으면 끝난 경기다 — 연기·기록 지연으로 LIVE 가 계속 붙는 일을 막는다.
        got_end = bool(str(m.get("getime") or "").strip())
        got_dur = str(m.get("sptime") or "").strip() not in ("", "0", "0:00")
        if got_end and got_dur and len(nums) >= 2:
            finished = True
        started = bool(time_text) and f"{date} {time_text}" <= now.strftime("%Y-%m-%d %H:%M")
        if finished:
            state, status = "done", "종료"
        elif started:
            state, status = "live", "진행 중"
        else:
            state, status = "upcoming", ""
        gender = str(m.get("gender") or "1")
        lname = "V리그 남자부" if gender == "1" else "V리그 여자부"
        game = kr_game(
            f"kovo-{m.get('gnum')}-{date}", "배구", "kovo.m" if gender == "1" else "kovo.w", lname,
            date, time_text, state, status,
            V_TEAMS_KO.get(str(m.get("hcode") or ""), (m.get("hname") or "").strip()), hscore,
            V_TEAMS_KO.get(str(m.get("acode") or ""), (m.get("aname") or "").strip()), ascore,
            (m.get("place") or "").strip(), kovo_logo(m.get("homeEmblemUrl")), kovo_logo(m.get("awayEmblemUrl")),
        )
        # 세트별 점수(hs1~5 / as1~5)와 경기 정보 — 예전에는 버렸는데, 요약 팝업의 세트 표에 쓴다
        hs = [int(m.get(f"hs{i}point") or 0) for i in range(1, 6)]
        as_ = [int(m.get(f"as{i}point") or 0) for i in range(1, 6)]
        while len(hs) > 1 and hs[-1] == 0 and as_[-1] == 0:
            hs.pop()
            as_.pop()
        if state != "upcoming" and any(hs):
            game["sets"] = {"h": hs, "a": as_}
        info = {}
        if str(m.get("sptime") or "0:00") not in ("", "0:00", "0"):
            info["duration"] = str(m.get("sptime"))
        if int(m.get("spectators") or 0) > 0:
            info["spectators"] = int(m.get("spectators"))
        if str(m.get("getime") or "").strip():
            info["end"] = str(m.get("getime"))[:5]
        if info:
            game["info"] = info
        out.append(game)
    return out


def kovo_standings() -> list[dict]:
    data = kr_get_json(f"{KOVO_API}/main/game/league/team-rank", {"Referer": "https://www.kovo.co.kr/"})
    payload = (data or {}).get("payload") or []
    rows = []
    for r in payload:
        win, loss = int(r.get("win") or 0), int(r.get("lost") or 0)
        rate = (win / (win + loss)) if (win + loss) else 0.0
        rows.append({
            "rank": int(r.get("rank") or len(rows) + 1),
            "team": V_TEAMS_KO.get(str(r.get("tcode") or ""), str(r.get("tsname") or "").strip()),
            "emblem": kovo_logo(r.get("emblemUrl")), "games": win + loss, "w": win, "d": 0, "l": loss,
            "rate": f"{rate:.3f}", "points": None, "last5": "", "group": "",
        })
    if not rows:
        return []
    rows.sort(key=lambda x: (-float(x["rate"]), -float(x["w"])))
    for i, r in enumerate(rows, start=1):
        r["rank"] = i
    season = str(payload[0].get("season") or "")
    # 023 같은 코드 대신 "2026-27" 처럼 보여 준다 (배구 시즌은 7월에 시작)
    now = datetime.now(KST)
    start_year = now.year if now.month >= 7 else now.year - 1
    label = f"{start_year}-{str(start_year + 1)[2:]}"
    return [{"id": "kovo", "sport": "배구", "name": "V리그 남자부", "season": label,
             "metric": "pct", "teamCount": len(rows), "rows": rows}]


# ══ 종료 경기 요약 (매치 리포트) ════════════════════════════╗
# ESPN summary?event={id} 는 축구 460KB · NBA 440KB · NFL 620KB 라서 앱이 그대로 받기 무겁다.
# 끝난 경기마다 딱 한 번만 받아 필요한 필드만 2~4KB 로 줄여 data/summaries/{id}.json 에 남기고,
# 3일이 지난 파일은 지운다. 앱은 이 작은 파일을 먼저 열고, 아직 없으면 오늘 경기 데이터만으로
# 스코어보드를 그린다(수집기가 5분마다 돌아 곧 채워진다).
SUMMARY_DIR = os.path.join(DATA_DIR, "summaries")
SUMMARY_KEEP_DAYS = 3            # 오늘 포함 3일치 보관
SUMMARY_LEAGUE_HEADS = ("soccer/", "basketball/", "football/", "baseball/")

PERIOD_NOTE = ("전반", "후반", "연장 전반", "연장 후반", "승부차기", "추가")


def _num(v):
    try:
        return float(str(v).replace(",", "").replace("%", "").strip())
    except Exception:  # noqa: BLE001
        return None


def _fmt(v, unit=""):
    """61.0 → '61', 61.5 → '61.5' (+단위)"""
    if v is None:
        return ""
    v = round(float(v), 1)
    s = str(int(v)) if v == int(v) else f"{v:g}"
    return f"{s}{unit}"


def _linescores(side: dict) -> list:
    out = []
    for x in (side or {}).get("linescores") or []:
        v = x.get("displayValue")
        if v in (None, ""):
            v = x.get("value")
        n = _num(v)
        out.append(None if n is None else int(n))
    return out


def _team_stats(block: dict) -> dict:
    """boxscore.teams[] → {homeAway: {statName: displayValue}}"""
    out: dict = {}
    for t in (block or {}).get("teams") or []:
        side = t.get("homeAway") or "home"
        out[side] = {str(s.get("name")): s.get("displayValue") for s in t.get("statistics") or []}
    return out


def _bar_rows(stats: dict, spec: list) -> list:
    """(statName, 한국어, 단위, 배수, 최소표시) 목록 → 좌우 비교 막대 줄"""
    rows = []
    for key, label, unit, mul, zero_ok in spec:
        hv = _num((stats.get("home") or {}).get(key))
        av = _num((stats.get("away") or {}).get(key))
        if hv is None or av is None:
            continue
        if not zero_ok and hv == 0 and av == 0:
            continue
        hv, av = hv * mul, av * mul
        rows.append({"k": label, "h": _fmt(hv, unit), "a": _fmt(av, unit), "hv": hv, "av": av})
    return rows


def _side_of_team(comps: list, team_id) -> str:
    for c in comps:
        if str(((c or {}).get("team") or {}).get("id")) == str(team_id):
            return c.get("homeAway") or ""
    return ""


def _heads(raw: dict, game: dict) -> tuple:
    """header 의 양팀 — {homeAway: competitor} · home/away id"""
    comp = ((raw.get("header") or {}).get("competitions") or [{}])[0]
    cs = comp.get("competitors") or []
    home = next((c for c in cs if c.get("homeAway") == "home"), {}) or {}
    away = next((c for c in cs if c.get("homeAway") == "away"), {}) or {}
    return comp, cs, home, away


def _soccer(raw: dict, game: dict) -> dict:
    comp, cs, home, away = _heads(raw, game)
    ph, pa = _linescores(home), _linescores(away)
    n = max(len(ph), len(pa))
    labels = list(PERIOD_NOTE[:max(n, 2)])
    stats = _team_stats(raw.get("boxscore") or {})
    rows = _bar_rows(stats, [
        ("possessionPct", "점유율", "%", 1, True),
        ("totalShots", "슈팅", "", 1, False),
        ("shotsOnTarget", "유효 슈팅", "", 1, False),
        ("wonCorners", "코너킥", "", 1, False),
        ("foulsCommitted", "파울", "", 1, False),
        ("passPct", "패스 성공률", "%", 100, False),
    ])
    if not rows:                       # 옛 경기처럼 boxscore 가 비면 leaders 로 대신한다
        for grp in raw.get("leaders") or []:
            pass

    home_id = ((home or {}).get("team") or {}).get("id")
    hname = (game.get("home") or {}).get("name") or ""
    aname = (game.get("away") or {}).get("name") or ""

    score = [0, 0]
    tl: list = []
    made: dict = {}
    last_period = 0
    for ev in raw.get("keyEvents") or []:
        typ = (ev.get("type") or {})
        code = f"{typ.get('type') or ''} {typ.get('text') or ''}".lower()
        period = ((ev.get("period") or {}).get("number") or 0)
        minute = str(((ev.get("clock") or {}).get("displayValue")) or "").strip()
        team_id = ((ev.get("team") or {}).get("id"))
        side = "home" if str(team_id) == str(home_id) else ("away" if team_id not in (None, "") else "")
        parts = [(p.get("athlete") or {}).get("displayName") or "" for p in ev.get("participants") or []]
        who = parts[0] if parts else ""
        assist = parts[1] if len(parts) > 1 else ""
        team_name = hname if side == "home" else aname
        if ev.get("scoringPlay"):
            pk = "penalty" in code and "shootout" not in code
            own = "own goal" in code
            shootout = period >= 5 or "shootout" in code
            if not shootout and side:
                score[0 if side == "home" else 1] += 1
            if tl and last_period != period:
                if period and labels[min(period, len(labels)) - 1]:
                    tl.append({"k": "div", "m": f"{labels[min(period, len(labels)) - 1]} 시작"})
            last_period = period
            main = who or "골"
            if pk:
                main += " · PK"
            if own:
                main += " · 자책골"
            sub = team_name if not shootout else f"{team_name} · 승부차기"
            if assist and assist != who:
                sub = f"{sub} · 도움 {assist}"
            tl.append({"k": "pk" if shootout else "goal", "t": minute, "side": side,
                       "m": main, "d": sub, "sc": f"{score[0]}:{score[1]}"})
            if who and side and not own and not shootout:
                m = made.setdefault((side, who), {"mins": [], "ast": 0, "side": side, "n": who})
                m["mins"].append(minute)
            if assist and assist != who and not own and not shootout:
                m = made.setdefault((side, assist), {"mins": [], "ast": 0, "side": side, "n": assist})
                m["ast"] += 1
        elif "red card" in code and who:
            tl.append({"k": "red", "t": minute, "side": side, "m": f"{who} · 퇴장",
                       "d": team_name, "sc": ""})
    heroes = []
    for (side, name), m in sorted(made.items(), key=lambda kv: (-len(kv[1]["mins"]), -kv[1]["ast"]))[:3]:
        tag = f"{len(m['mins'])}골" if m["mins"] else f"도움 {m['ast']}"
        bits = [str(x) for x in m["mins"][:4]]
        if m["mins"] and m["ast"]:
            bits.append(f"도움 {m['ast']}")
        heroes.append({"side": side, "tag": tag, "n": name,
                       "s": " · ".join(bits) or (hname if side == "home" else aname)})
    return {"periods": labels[:n] if n else labels[:2], "ph": ph, "pa": pa,
            "heroes": heroes, "stats": rows, "tl": _cap_tl(tl)}


def _cap_tl(tl: list, limit: int = 14) -> list:
    """타임라인이 너무 길면 골만 남기고 줄인다(카드·교체는 뒤로)."""
    if len(tl) <= limit:
        return tl
    keep = [x for x in tl if x.get("k") in ("goal", "pk", "div")]
    return keep[:limit] if keep else tl[:limit]


def _player_box(raw: dict, comps: list) -> dict:
    """boxscore.players → {side: [{n, pts, reb, ast, min}]}"""
    out: dict = {}
    side_of = {str(((c or {}).get("team") or {}).get("id")): c.get("homeAway") for c in comps}
    for block in (raw.get("boxscore") or {}).get("players") or []:
        side = side_of.get(str((block.get("team") or {}).get("id")))
        if not side:
            continue
        for group in block.get("statistics") or []:
            labels = [str(x) for x in group.get("labels") or []]
            idx = {k: i for i, k in enumerate(labels)}

            def gv(vals, key):
                i = idx.get(key)
                return _num(vals[i]) if i is not None and i < len(vals) else None

            for a in group.get("athletes") or []:
                vals = a.get("stats") or []
                name = ((a.get("athlete") or {}).get("displayName")) or ""
                if not name:
                    continue
                out.setdefault(side, []).append({
                    "n": name, "pts": gv(vals, "PTS"), "reb": gv(vals, "REB"),
                    "ast": gv(vals, "AST"), "min": gv(vals, "MIN"),
                })
    return out


def _basket(raw: dict, game: dict) -> dict:
    comp, cs, home, away = _heads(raw, game)
    ph, pa = _linescores(home), _linescores(away)
    n = max(len(ph), len(pa))
    labels = [f"{i + 1}쿼터" for i in range(min(n, 4))] + ["연장"] * max(0, n - 4)
    stats = _team_stats(raw.get("boxscore") or {})
    rows = _bar_rows(stats, [
        ("fieldGoalPct", "야투 성공률", "%", 1, False),
        ("threePointFieldGoalPct", "3점 성공률", "%", 1, False),
        ("totalRebounds", "리바운드", "", 1, False),
        ("assists", "어시스트", "", 1, False),
        ("steals", "스틸", "", 1, False),
        ("turnovers", "턴오버", "", 1, True),
    ])
    box = _player_box(raw, cs)
    hname = (game.get("home") or {}).get("name") or ""
    aname = (game.get("away") or {}).get("name") or ""
    heroes = []
    for side in ("home", "away"):
        rows_p = [p for p in box.get(side) or [] if (p.get("pts") or 0) > 0]
        if not rows_p:
            continue
        top = max(rows_p, key=lambda p: (p.get("pts") or 0, p.get("reb") or 0))
        bits = []
        if top.get("reb"):
            bits.append(f"{_fmt(top['reb'])}리바운드")
        if top.get("ast"):
            bits.append(f"{_fmt(top['ast'])}어시스트")
        heroes.append({"side": side, "tag": f"{_fmt(top.get('pts'))}점", "n": top["n"],
                       "s": " · ".join(bits) or (hname if side == "home" else aname)})
    tl = _basket_runs(raw, hname, aname)
    return {"periods": labels, "ph": ph, "pa": pa, "heroes": heroes, "stats": rows, "tl": tl}


def _bball_clock(v) -> str:
    """NBA 플레이 시계는 '11:14' 또는 '28.7'(초) 로 온다 — 'm:ss' 로 맞춘다."""
    s = str(v or "").strip()
    if re.fullmatch(r"\d+(\.\d+)?", s):
        sec = int(float(s))
        return f"{sec // 60}:{sec % 60:02d}"
    return s


def _basket_runs(raw: dict, hname: str, aname: str, limit: int = 6) -> list:
    """한 팀이 연달아 넣은 점수(8점 이상)만 추린다 — 117개 득점을 다 나열하면 읽을 수 없다."""
    out: list = []
    cur = None
    prev_h = prev_a = 0
    for p in raw.get("plays") or []:
        if not p.get("scoringPlay"):
            continue
        h, a = p.get("homeScore"), p.get("awayScore")
        if h is None or a is None:
            continue
        dh, da = h - prev_h, a - prev_a
        prev_h, prev_a = h, a
        if dh <= 0 and da <= 0:
            continue
        side = "home" if dh > 0 else "away"
        pts = dh if side == "home" else da
        period = ((p.get("period") or {}).get("number")) or 0
        clock = _bball_clock(((p.get("clock") or {}).get("displayValue")))
        if cur and cur["side"] == side:
            cur["pts"] += pts
        else:
            if cur:
                out.append(cur)
            cur = {"side": side, "pts": pts, "h": h, "a": a, "period": period, "clock": clock}
        cur.update({"h": h, "a": a, "period": period, "clock": clock})
    if cur:
        out.append(cur)
    keep = [r for r in out if r["pts"] >= 8][-limit:]
    items = []
    for r in keep:
        label = f"{r['period']}쿼터" if 0 < r["period"] <= 4 else ("연장" if r["period"] else "")
        team = hname if r["side"] == "home" else aname
        items.append({"k": "run", "t": r["clock"], "side": r["side"],
                      "m": f"{team} {r['pts']}점 연속", "d": label, "sc": f"{r['h']}:{r['a']}"})
    return items


def _football(raw: dict, game: dict) -> dict:
    comp, cs, home, away = _heads(raw, game)
    ph, pa = _linescores(home), _linescores(away)
    n = max(len(ph), len(pa))
    labels = [f"{i + 1}쿼터" for i in range(min(n, 4))] + ["연장"] * max(0, n - 4)
    stats = _team_stats(raw.get("boxscore") or {})
    rows = _bar_rows(stats, [
        ("totalYards", "총 야드", "", 1, False),
        ("netPassingYards", "패싱 야드", "", 1, False),
        ("rushingYards", "러싱 야드", "", 1, False),
        ("firstDowns", "퍼스트다운", "", 1, False),
        ("turnovers", "턴오버", "", 1, True),
    ])
    abbr_side = {}
    for c in cs:
        t = (c or {}).get("team") or {}
        if t.get("abbreviation"):
            abbr_side[str(t["abbreviation"]).upper()] = c.get("homeAway")
    heroes = []
    for grp in raw.get("leaders") or []:
        ts = (grp.get("team") or {})
        side = abbr_side.get(str(ts.get("abbreviation") or "").upper()) or ""
        cat = next((c for c in grp.get("leaders") or [] if c.get("name") == "passingYards"), None)
        if not side or not cat or not cat.get("leaders"):
            continue
        top = cat["leaders"][0]
        athlete = top.get("athlete") or {}
        detail = str(top.get("displayValue") or "")
        detail = (detail.replace(" YDS", "야드").replace(" TD", "TD")
                        .replace(" CAR", " 캐리").replace(" REC", " 리시브"))
        heroes.append({"side": side, "tag": ((athlete.get("position") or {}).get("abbreviation") or "QB"),
                       "n": athlete.get("displayName") or "", "s": detail})
    hname = (game.get("home") or {}).get("name") or ""
    aname = (game.get("away") or {}).get("name") or ""
    tl = []
    for p in raw.get("scoringPlays") or []:
        typ = p.get("type") or {}
        period = ((p.get("period") or {}).get("number")) or 0
        clock = str(((p.get("clock") or {}).get("displayValue")) or "")
        team = (p.get("team") or {})
        side = abbr_side.get(str(team.get("abbreviation") or "").upper()) or ""
        team_name = (team.get("displayName") or "").strip()
        team_name = hname if side == "home" else (aname if side == "away" else team_name)
        text = str(p.get("text") or "")
        main = _nfl_play_kr(text) or str(typ.get("text") or "득점")
        label = f"{period}쿼터" if 0 < period <= 4 else ("연장" if period else "")
        tl.append({"k": "goal", "t": clock, "side": side, "m": main,
                   "d": f"{team_name} · {label}".strip(" ·"), "sc": f"{p.get('homeScore')}:{p.get('awayScore')}"})
    return {"periods": labels, "ph": ph, "pa": pa, "heroes": heroes, "stats": rows, "tl": _cap_tl(tl, 12)}


def _nfl_play_kr(text: str) -> str:
    """'Tee Higgins 31 Yd pass from Joe Burrow (Evan McPherson Kick)' → 'Tee Higgins 31야드 패스 터치다운'"""
    t = text.strip()
    m = re.match(r"^(.+?) (\d+) Yd pass from (.+?)(?: \(.+\))?$", t)
    if m:
        return f"{m.group(1)} {m.group(2)}야드 패스 터치다운"
    m = re.match(r"^(.+?) (\d+) Yd Rush(?: \(.+\))?$", t)
    if m:
        return f"{m.group(1)} {m.group(2)}야드 러싱 터치다운"
    m = re.match(r"^(.+?) (\d+) Yd Field Goal$", t)
    if m:
        return f"{m.group(1)} {m.group(2)}야드 필드골"
    m = re.match(r"^(.+?) (\d+) Yd (?:Interception|Fumble) Return(?: Touchdown)?(?: \(.+\))?$", t)
    if m:
        return f"{m.group(1)} {m.group(2)}야드 리턴 터치다운"
    low = t.lower()
    if "two-point" in low:
        return "2점 컨버전 성공"
    if "extra point" in low:
        return "추가 득점(PAT)"
    if "touchdown" in low:
        return "터치다운"
    if "field goal" in low:
        return "필드골"
    if "safety" in low:
        return "세이프티"
    return ""


def _baseball(raw: dict, game: dict) -> dict:
    comp, cs, home, away = _heads(raw, game)
    ph, pa = _linescores(home), _linescores(away)
    n = max(len(ph), len(pa))
    labels = [f"{i + 1}회" for i in range(n)]
    def _sum(side):
        return sum(x.get("hits") or 0 for x in (side or {}).get("linescores") or [])
    rows = []
    hh, ah = _sum(home), _sum(away)
    if hh or ah:
        rows.append({"k": "안타", "h": _fmt(hh), "a": _fmt(ah), "hv": hh, "av": ah})
    he = sum(x.get("errors") or 0 for x in (home or {}).get("linescores") or [])
    ae = sum(x.get("errors") or 0 for x in (away or {}).get("linescores") or [])
    if he or ae:
        rows.append({"k": "실책", "h": _fmt(he), "a": _fmt(ae), "hv": he, "av": ae})
    tl = []
    for p in raw.get("plays") or []:
        if not p.get("scoringPlay"):
            continue
        period = p.get("period") or {}
        inn = period.get("number") or 0
        half = "초" if str(period.get("type") or "").lower().startswith("top") else "말"
        text = str(p.get("text") or "")
        low = text.lower()
        if "homered" in low or "home run" in low:
            main = "홈런"
        elif "sacrifice" in low:
            main = "희생플라이 득점"
        elif "scored" in low:
            main = "적시타 득점"
        else:
            main = "득점"
        tl.append({"k": "goal", "t": f"{inn}회{half}", "side": "",
                   "m": main, "d": "", "sc": f"{p.get('homeScore')}:{p.get('awayScore')}"})
    return {"periods": labels, "ph": ph, "pa": pa, "heroes": [], "stats": rows, "tl": _cap_tl(tl, 10)}


def summarize(raw: dict, game: dict) -> dict | None:
    sport = game.get("sport") or ""
    body = None
    if sport in ("해외축구", "축구", "국제대회"):
        body = _soccer(raw, game)
    elif sport in ("농구", "해외농구"):
        body = _basket(raw, game)
    elif sport == "미식축구":
        body = _football(raw, game)
    elif sport in ("야구", "해외야구"):
        body = _baseball(raw, game)
    if not body:
        return None
    gi = raw.get("gameInfo") or {}
    venue = ((gi.get("venue") or {}).get("fullName")) or game.get("stadium") or ""
    att = gi.get("attendance")
    out = {
        "id": str(game.get("id") or ""), "d": game.get("date") or "", "lg": game.get("league") or "",
        "name": game.get("leagueName") or "", "sport": sport, "emoji": game.get("emoji") or "",
        "time": game.get("time") or "", "venue": venue,
        "home": {"n": (game.get("home") or {}).get("name") or "", "a": ((game.get("home") or {}).get("code") or ""),
                 "l": (game.get("home") or {}).get("emblem") or "", "s": (game.get("home") or {}).get("score")},
        "away": {"n": (game.get("away") or {}).get("name") or "", "a": ((game.get("away") or {}).get("code") or ""),
                 "l": (game.get("away") or {}).get("emblem") or "", "s": (game.get("away") or {}).get("score")},
    }
    if att:
        out["att"] = att
    out.update(body)
    return out


def build_summaries(games: list, now: datetime) -> None:
    """끝난 경기의 ESPN 요약을 경기당 한 번만 받아 data/summaries/ 에 작게 남긴다."""
    os.makedirs(SUMMARY_DIR, exist_ok=True)
    idx_path = os.path.join(SUMMARY_DIR, "index.json")
    try:
        with open(idx_path, encoding="utf-8") as fh:
            files = (json.load(fh) or {}).get("files") or {}
    except Exception:  # noqa: BLE001
        files = {}
    made = 0
    for g in games:
        if g.get("state") != "done":
            continue
        lg = str(g.get("league") or "")
        gid = str(g.get("id") or "")
        if not lg.startswith(SUMMARY_LEAGUE_HEADS) or not gid.isdigit():
            continue                      # 국내 리그(KOVO·KBL·K리그)는 오늘 경기 데이터로 그린다
        if files.get(gid) and os.path.exists(os.path.join(SUMMARY_DIR, f"{gid}.json")):
            continue                      # 이미 받아 둔 경기 — 다시 조회하지 않는다
        try:
            raw = get_json(f"{SITE}/{lg}/summary?event={gid}")
            summ = summarize(raw, g)
        except Exception as exc:  # noqa: BLE001
            print(f"  요약 실패 {gid}: {exc}", flush=True)
            continue
        if not summ:
            continue
        with open(os.path.join(SUMMARY_DIR, f"{gid}.json"), "w", encoding="utf-8") as fh:
            json.dump(summ, fh, ensure_ascii=False, separators=(",", ":"))
            fh.write("\n")
        files[gid] = {"f": f"{gid}.json", "d": g.get("date") or now.strftime("%Y-%m-%d"), "lg": lg}
        made += 1
    keep_from = (now - timedelta(days=SUMMARY_KEEP_DAYS - 1)).strftime("%Y-%m-%d")
    for gid, e in list(files.items()):
        if str(e.get("d") or "") < keep_from:
            try:
                os.remove(os.path.join(SUMMARY_DIR, e.get("f") or f"{gid}.json"))
            except Exception:  # noqa: BLE001
                pass
            files.pop(gid, None)
    with open(idx_path, "w", encoding="utf-8") as fh:
        json.dump({"updated": now.isoformat(timespec="seconds"), "files": files},
                  fh, ensure_ascii=False, separators=(",", ":"))
        fh.write("\n")
    if made:
        print(f"  경기 요약 {made}건 새로 저장 (모두 {len(files)}건)", flush=True)


def build_today(now: datetime) -> None:
    games, seen = [], set()
    for offset in (0, -1, 1):
        date_str = (now + timedelta(days=offset)).strftime("%Y%m%d")
        for league in LEAGUES:
            try:
                for game in fetch_scoreboard(league, date_str):
                    if offset == -1 and game["state"] != "done":
                        continue
                    if offset == 1 and game["state"] != "upcoming":
                        continue
                    key = game["id"] or f"{game['home']['name']}-{game['away']['name']}"
                    if key in seen:
                        continue
                    seen.add(key)
                    if offset == -1:
                        game["yesterday"] = True
                    elif offset == 1:
                        game["tomorrow"] = True
                    games.append(game)
            except Exception as exc:  # noqa: BLE001
                print(f"  {league['name']} {date_str} 실패: {exc}", flush=True)

    # 한국 리그 경기 (K리그·KBL·V리그) — ESPN에 없어서 한국 공식 사이트에서 직접 받는다
    for fn in (kleague_games, kbl_games, kovo_games):
        try:
            for game in fn(now):
                key = game["id"]
                if key in seen:
                    continue
                seen.add(key)
                games.append(game)
        except Exception as exc:  # noqa: BLE001
            print(f"  {fn.__name__} 실패: {exc}", flush=True)

    # 상태 한 번 더 검증 — 시작 전·끝난 경기가 LIVE 로 남지 않게 한다(모든 종목 공통)
    guard_states(games, now)

    order = {"live": 0, "upcoming": 1, "done": 2, "cancel": 3}
    games.sort(key=lambda g: (order.get(g["state"], 4), g.get("date") or "", g.get("time") or ""))
    counts = {}
    for g in games:
        counts[g["sport"]] = counts.get(g["sport"], 0) + 1
    if not games:
        print("  경기 0건 — today.json 은 그대로 둡니다", flush=True)
        return
    write_json("today.json", {
        "updated": now.isoformat(timespec="seconds"),
        "date": now.strftime("%Y-%m-%d"),
        "total": len(games),
        "counts": counts,
        "sports": SPORT_ORDER,
        "source": "ESPN",
        "games": games,
    })
    print(f"  경기 {len(games)}건 {counts}", flush=True)
    # 끝난 경기 요약(매치 리포트) — 경기마다 한 번만 받아 data/summaries/ 에 남긴다
    try:
        build_summaries(games, now)
    except Exception as exc:  # noqa: BLE001
        print(f"  !! 요약 실패: {exc}", flush=True)


def stat_value(entry: dict, *names):
    for s in entry.get("stats") or []:
        if s.get("name") in names:
            return s.get("displayValue") or s.get("value")
    return None


def build_standings(now: datetime) -> None:
    leagues = []
    for league in LEAGUES:
        if league.get("intl"):
            # 국제 대회는 조별리그 표가 대회마다 달라서 순위는 넣지 않는다(경기·소식만)
            continue
        url = f"{CORE}/{league['espn']}/standings?season={league['season']}"
        try:
            payload = get_json(url)
        except Exception as exc:  # noqa: BLE001
            print(f"  {league['name']} 순위 실패: {exc}", flush=True)
            continue
        groups = payload.get("children") or []
        rows = []
        for group in groups:
            group_name = (group.get("name") or "").replace("2026-27 ", "").replace("2026 ", "")
            entries = ((group.get("standings") or {}).get("entries")) or []
            for entry in entries:
                team = entry.get("team") or {}
                rank = stat_value(entry, "rank") or entry.get("rank")
                if rank is None:
                    rank = len(rows) + 1
                points = stat_value(entry, "points")
                win_pct = stat_value(entry, "winPercent") or stat_value(entry, "percentage")
                wins = stat_value(entry, "wins")
                draws = stat_value(entry, "ties")
                losses = stat_value(entry, "losses")
                played = stat_value(entry, "gamesPlayed")
                if played in (None, ""):
                    try:
                        played = str(int(float(str(wins or 0))) + int(float(str(draws or 0))) + int(float(str(losses or 0))))
                    except Exception:  # noqa: BLE001
                        played = None
                rows.append({
                    "rank": int(float(rank)) if str(rank).replace(".", "").isdigit() else len(rows) + 1,
                    "team": team_ko(team, league["espn"]),
                    "emblem": logo_of(team),
                    "games": played,
                    "w": wins,
                    "d": draws,
                    "l": losses,
                    "rate": win_pct,
                    "points": points if points not in ("", None) else None,
                    "last5": "",
                    "group": GROUP_KO.get(group_name, group_name) if len(groups) > 1 else "",
                })
        if not rows:
            print(f"  {league['name']} 순위 없음", flush=True)
            continue
        soccer = league["espn"].startswith("soccer")
        metric = "pts" if soccer and all(r["points"] not in (None, "") for r in rows[:3]) else "pct"
        for r in rows:
            if metric == "pct":
                r["points"] = None
        # ESPN이 주는 rank는 그룹·리그 기준이 뒤섞여 있어, 성적순으로 직접 매긴다
        def perf(r):
            if metric == "pts":
                return (-float(str(r["points"] or 0).replace("+", "")), -float(str(r["w"] or 0)))
            rate = r.get("rate")
            try:
                rate = float(str(rate))
            except Exception:  # noqa: BLE001
                w = float(str(r["w"] or 0)); l = float(str(r["l"] or 0))
                rate = w / (w + l) if (w + l) else 0.0
            return (-rate, -float(str(r["w"] or 0)))
        buckets: dict[str, list] = {}
        for r in rows:
            buckets.setdefault(r["group"] or "", []).append(r)
        ordered = []
        for key in buckets:
            group_rows = sorted(buckets[key], key=perf)
            for i, r in enumerate(group_rows, start=1):
                r["rank"] = i
            ordered.extend(group_rows)
        rows = ordered
        # 승률 문자열 정리
        for r in rows:
            if metric == "pct" and isinstance(r["rate"], str) and r["rate"].startswith("."):
                r["rate"] = "0" + r["rate"]
        leagues.append({
            "id": league["espn"].split("/")[-1], "sport": league["sport"], "name": league["name"],
            "season": str(league["season"]), "metric": metric, "teamCount": len(rows), "rows": rows,
        })
        print(f"  {league['name']}: {len(rows)}팀 ({metric})", flush=True)

    for fn in (kleague_standings, kbo_standings, kbl_standings, kovo_standings):
        try:
            for lg in fn():
                leagues.append(lg)
                print(f"  {lg['name']}: {lg['teamCount']}팀 ({lg['metric']})", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"  {fn.__name__} 실패: {exc}", flush=True)

    if not leagues:
        print("  순위 0개 — 그대로 둡니다", flush=True)
        return
    order = {s: i for i, s in enumerate(SPORT_ORDER)}
    leagues.sort(key=lambda l: (order.get(l["sport"], 9), l["name"]))
    write_json("standings.json", {
        "updated": now.isoformat(timespec="seconds"),
        "sports": SPORT_ORDER, "source": "ESPN", "leagues": leagues,
    })



# ══ 선수 개인 순위 (leaders) ═════════════════════════════════
# 리그별 개인 기록 순위를 모아 data/leaders.json 으로 저장한다.
#  · ESPN (MLB·NBA·NFL)       — statistics/byathlete
#  · ESPN (해외축구 7개 리그) — core /leaders + 선수·팀 참조
#  · K리그1·2                 — kleague.com /record/rankSort.do
#  · KBL                      — api.kbl.or.kr /league/season-leader
# 자료가 없는 리그(KBO·V리그 등)는 아무 것도 만들지 않는다. 앱이 안내 문구를 보여 준다.
# ══ 선수 개인 순위 (leaders) ═════════════════════════════════
# 리그별 개인 기록 순위를 모아 data/leaders.json 으로 저장한다.
#  · ESPN (MLB·NBA·NFL)       — statistics/byathlete
#  · ESPN (해외축구 7개 리그) — core /leaders + 선수·팀 참조
#  · K리그1·2                 — kleague.com /record/rankSort.do
#  · KBL                      — api.kbl.or.kr /league/season-leader
# 자료가 없는 리그(KBO·V리그 등)는 아무 것도 만들지 않는다. 앱이 안내 문구를 보여 준다.
#
# 2026-11-21 — 선수 카드 팝업(1안 트레이딩 카드)용 값 추가.
#   행 하나에 rank/player/team/emblem/value 에 더해
#   id·photo·jersey·position·posShort·height·weight·age·citizenship·flag·color·stats4 를 넣는다.
#   카드에 쓰는 신상 정보는 leaders-cache.json(profiles / teams / sstats / photos / kleague)에
#   남겨 두어 5분마다 도는 수집기가 매번 다시 받지 않게 한다.
LEADER_CACHE = "leaders-cache.json"

CORE_SEASON = "https://sports.core.api.espn.com/v2/sports"
CARD_TTL = 14 * 86400          # 등번호·키·몸무게·나이·국적
KBL_BIO_TTL = 24 * 3600        # KBL 선수 신상(시즌 명단 1회 요청 → 하루 보관)
SALARY_TTL = 7 * 86400         # 선수 연봉(계약은 시즌 중 거의 바뀌지 않는다)
SALARY_MISS_TTL = 24 * 3600    # 연봉이 없는 선수는 하루에 한 번만 다시 본다
FX_USD_KRW = 1400              # 카드의 '약 ○○억원' 환산에 쓰는 대략 환율(정확한 환율이 아니라 어림값)
STATS_TTL = 24 * 3600          # 시즌 기록(해외축구 선수 상세)
PHOTO_TTL = 30 * 86400         # 유럽축구 위키백과 사진 매칭 결과 (실패도 30일 기억)
TEAM_TTL = 30 * 86400          # 팀 이름·엠블럼·팀 색
KLEAGUE_CDN = "https://d2tfp74nsbbrkr.cloudfront.net"
KLEAGUE_IMG_DIR = os.path.join(DATA_DIR, "img", "kleague")

WIKI_API = "https://en.wikipedia.org/w/api.php"
WIKIDATA_API = "https://www.wikidata.org/w/api.php"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
WIKI_UA = ("LUKA-sports-dashboard/1.0 (personal kids sports page; "
           "https://github.com/yuuunjk/clean-sports) python-urllib")
WIKI_GAP = 0.7                 # 위키미디어 API 요청 간 최소 간격(초) — 429 예방
WIKI_MAX_SEARCH = 30           # 한 실행에서 이름 검색으로 넘길 최대 인원(예산 보호)
FOOTBALLER_QID = "Q937857"     # 위키데이터 P106 = association football player
HUMAN_QID = "Q5"

_wiki_lock = threading.Lock()
_wiki_last = [0.0]

# 이름 비교용 — NFKD 로 안 풀리는 글자(ø·æ·그리스 동형 문자)를 라틴 문자로
_TRANSLIT = str.maketrans({
    "ø": "o", "Ø": "o", "æ": "ae", "Æ": "ae", "œ": "oe", "Œ": "oe",
    "å": "a", "Å": "a", "đ": "d", "Đ": "d", "ð": "d", "Ð": "d",
    "ł": "l", "Ł": "l", "ß": "ss", "þ": "th", "ı": "i", "İ": "i",
    "α": "a", "Α": "a", "β": "b", "Β": "b", "ε": "e", "Ε": "e",
    "ζ": "z", "Ζ": "z", "η": "i", "Η": "i", "ι": "i", "Ι": "i",
    "κ": "k", "Κ": "k", "μ": "m", "Μ": "m", "ν": "n", "Ν": "n",
    "ο": "o", "Ο": "o", "ρ": "p", "Ρ": "p", "τ": "t", "Τ": "t",
    "υ": "u", "Υ": "u", "χ": "x", "Χ": "x",
})

BYATHLETE_CFG = [
    {"id": "mlb", "espn": "baseball/mlb", "sport": "해외야구", "name": "MLB",
     "cats": [("batting.avg", "타율", "avg3"), ("batting.homeRuns", "홈런", "int"),
              ("batting.RBIs", "타점", "int"), ("pitching.ERA", "평균자책", "avg2"),
              ("pitching.wins", "다승", "int"), ("pitching.strikeouts", "탈삼진", "int")]},
    {"id": "nba", "espn": "basketball/nba", "sport": "해외농구", "name": "NBA",
     "cats": [("offensive.avgPoints", "득점", "avg1"), ("general.avgRebounds", "리바운드", "avg1"),
              ("offensive.avgAssists", "어시스트", "avg1"), ("defensive.avgSteals", "스틸", "avg1")]},
    {"id": "nfl", "espn": "football/nfl", "sport": "미식축구", "name": "NFL",
     "cats": [("passing.passingYards", "패싱야드", "int"), ("rushing.rushingYards", "러싱야드", "int"),
              ("receiving.receivingYards", "리시빙야드", "int")]},
]

SOCCER_CFG = [
    ("eng.1", "프리미어리그"), ("esp.1", "라리가"), ("ger.1", "분데스리가"),
    ("ita.1", "세리에A"), ("fra.1", "리그1"), ("tur.1", "튀르키예 쉬페르리그"),
    ("uefa.champions", "챔피언스리그"),
]
SOCCER_CATS = [("goals", "득점"), ("assists", "도움"), ("saves", "세이브")]

# 카드 하단 스탯 3칸에 쓸 기록 — 리그(그리고 MLB·NFL은 부문)별로 고른다.
STAT4_CFG = {
    "mlb": {
        "batting": [("avg", "타율"), ("homeRuns", "홈런"), ("RBIs", "타점"), ("OPS", "OPS")],
        "pitching": [("ERA", "평균자책"), ("strikeouts", "탈삼진"), ("wins", "다승"), ("WHIP", "WHIP")],
    },
    "nba": {"*": [("avgPoints", "득점"), ("avgRebounds", "리바운드"),
                  ("avgAssists", "어시스트"), ("avgSteals", "스틸")]},
    "nfl": {
        "passing": [("passingYards", "패싱야드"), ("passingTouchdowns", "터치다운"),
                    ("QBRating", "패서평점"), ("passing.interceptions", "인터셉트")],
        "rushing": [("rushingYards", "러싱야드"), ("rushingTouchdowns", "터치다운"),
                    ("rushingAttempts", "시도"), ("yardsPerRushAttempt", "평균야드")],
        "receiving": [("receivingYards", "리시빙야드"), ("receptions", "리셉션"),
                      ("receivingTouchdowns", "터치다운"), ("yardsPerReception", "평균야드")],
    },
}

# ESPN 포지션 약어 → 한국어 (종목마다 같은 약어가 다른 뜻이라 종목별로 둔다)
POS_KO = {
    "baseball": {"SP": "선발투수", "RP": "구원투수", "P": "투수", "CP": "마무리", "C": "포수",
                 "1B": "1루수", "2B": "2루수", "3B": "3루수", "SS": "유격수", "LF": "좌익수",
                 "CF": "중견수", "RF": "우익수", "OF": "외야수", "IF": "내야수", "DH": "지명타자",
                 "EH": "지명타자", "TWP": "투타겸업", "UT": "유틸리티"},
    "basketball": {"PG": "포인트가드", "SG": "슈팅가드", "SF": "스몰포워드", "PF": "파워포워드",
                   "C": "센터", "G": "가드", "F": "포워드", "GF": "가드·포워드", "FC": "포워드·센터",
                   "FD": "포워드", "GD": "가드", "SG-PG": "가드", "GF-SF": "포워드"},
    "football": {"QB": "쿼터백", "RB": "러닝백", "FB": "풀백", "WR": "와이드리시버", "TE": "타이트엔드",
                 "OT": "오펜시브태클", "OG": "오펜시브가드", "C": "센터", "DE": "디펜시브엔드",
                 "DT": "디펜시브태클", "NT": "노즈태클", "LB": "라인배커", "ILB": "인사이드라인배커",
                 "OLB": "아웃사이드라인배커", "CB": "코너백", "S": "세이프티", "FS": "프리세이프티",
                 "SS": "스트롱세이프티", "K": "킥커", "P": "펀터", "LS": "롱스내퍼",
                 "KR": "킥리터너", "PR": "펀트리터너", "DB": "디펜시브백", "OL": "오펜시브라인",
                 "DL": "디펜시브라인"},
    "soccer": {"F": "공격수", "FW": "공격수", "ST": "스트라이커", "CF": "센터포워드",
               "W": "윙어", "LW": "레프트윙", "RW": "라이트윙", "M": "미드필더", "MF": "미드필더",
               "CM": "중앙 미드필더", "DM": "수비형 미드필더", "AM": "공격형 미드필더",
               "LM": "레프트 미드필더", "RM": "라이트 미드필더", "D": "수비수", "DF": "수비수",
               "CB": "센터백", "LB": "레프트백", "RB": "라이트백", "WB": "윙백",
               "GK": "골키퍼", "G": "골키퍼"},
}

# 국가 이름 → ESPN 국기 코드 (a.espncdn.com/i/teamlogos/countries/500/{코드}.png)
COUNTRY_CODE = {
    "대한민국": "kor", "한국": "kor", "South Korea": "kor", "Korea Republic": "kor", "Korea": "kor",
    "일본": "jpn", "Japan": "jpn", "중국": "chn", "China": "chn", "대만": "tpe", "Taiwan": "tpe",
    "미국": "usa", "USA": "usa", "United States": "usa", "캐나다": "can", "Canada": "can",
    "멕시코": "mex", "Mexico": "mex", "쿠바": "cub", "Cuba": "cub",
    "도미니카공화국": "dom", "Dominican Republic": "dom", "푸에르토리코": "pur", "Puerto Rico": "pur",
    "베네수엘라": "ven", "Venezuela": "ven", "콜롬비아": "col", "Colombia": "col",
    "파나마": "pan", "Panama": "pan", "니카라과": "nic", "Nicaragua": "nic",
    "브라질": "bra", "Brazil": "bra", "아르헨티나": "arg", "Argentina": "arg",
    "우루과이": "uru", "Uruguay": "uru", "페루": "per", "Peru": "per",
    "에콰도르": "ecu", "Ecuador": "ecu", "파라과이": "par", "Paraguay": "par",
    "볼리비아": "bol", "Bolivia": "bol", "칠레": "chi", "Chile": "chi",
    "호주": "aus", "Australia": "aus", "뉴질랜드": "nzl", "New Zealand": "nzl",
    "독일": "ger", "Germany": "ger", "프랑스": "fra", "France": "fra",
    "스페인": "esp", "Spain": "esp", "이탈리아": "ita", "Italy": "ita",
    "잉글랜드": "eng", "England": "eng", "스코틀랜드": "sco", "Scotland": "sco",
    "웨일스": "wal", "Wales": "wal", "아일랜드": "irl", "Ireland": "irl",
    "포르투갈": "por", "Portugal": "por", "네덜란드": "ned", "Netherlands": "ned",
    "벨기에": "bel", "Belgium": "bel", "크로아티아": "cro", "Croatia": "cro",
    "스위스": "sui", "Switzerland": "sui", "덴마크": "den", "Denmark": "den",
    "스웨덴": "swe", "Sweden": "swe", "노르웨이": "nor", "Norway": "nor",
    "핀란드": "fin", "Finland": "fin", "아이슬란드": "isl", "Iceland": "isl",
    "폴란드": "pol", "Poland": "pol", "체코": "cze", "Czechia": "cze", "Czech Republic": "cze",
    "슬로바키아": "svk", "Slovakia": "svk", "슬로베니아": "svn", "Slovenia": "svn",
    "세르비아": "srb", "Serbia": "srb", "그리스": "gre", "Greece": "gre",
    "튀르키예": "tur", "Turkey": "tur", "Türkiye": "tur", "우크라이나": "ukr", "Ukraine": "ukr",
    "러시아": "rus", "Russia": "rus", "오스트리아": "aut", "Austria": "aut",
    "헝가리": "hun", "Hungary": "hun", "루마니아": "rou", "Romania": "rou",
    "불가리아": "bul", "Bulgaria": "bul", "이스라엘": "isr", "Israel": "isr",
    "모로코": "mar", "Morocco": "mar", "세네갈": "sen", "Senegal": "sen",
    "나이지리아": "nga", "Nigeria": "nga", "가나": "gha", "Ghana": "gha",
    "카메룬": "cmr", "Cameroon": "cmr", "코트디부아르": "civ", "Ivory Coast": "civ",
    "알제리": "alg", "Algeria": "alg", "이집트": "egy", "Egypt": "egy",
    "튀니지": "tun", "Tunisia": "tun", "남아프리카공화국": "rsa", "South Africa": "rsa",
    "콩고민주공화국": "cod", "DR Congo": "cod", "앙골라": "ang", "Angola": "ang",
    "말리": "mli", "Mali": "mli", "부르키나파소": "bfa", "Burkina Faso": "bfa",
    "가봉": "gab", "Gabon": "gab", "기니": "gui", "Guinea": "gui",
    "감비아": "gam", "Gambia": "gam", "베냉": "ben", "Benin": "ben",
    "토고": "tog", "Togo": "tog", "니제르": "nig", "Niger": "nig",
    "카보베르데": "cpv", "Cape Verde": "cpv", "적도기니": "eqg", "Equatorial Guinea": "eqg",
    "수단": "sud", "Sudan": "sud", "리비아": "lby", "Libya": "lby",
    "에티오피아": "eth", "Ethiopia": "eth", "케냐": "ken", "Kenya": "ken",
    "우간다": "uga", "Uganda": "uga", "탄자니아": "tan", "Tanzania": "tan",
    "모잠비크": "moz", "Mozambique": "moz", "잠비아": "zmb", "Zambia": "zmb",
    "이란": "irn", "Iran": "irn", "이라크": "irq", "Iraq": "irq",
    "사우디아라비아": "ksa", "Saudi Arabia": "ksa", "카타르": "qat", "Qatar": "qat",
    "아랍에미리트": "uae", "United Arab Emirates": "uae", "우즈베키스탄": "uzb", "Uzbekistan": "uzb",
    "요르단": "jor", "Jordan": "jor", "시리아": "syr", "Syria": "syr",
    "레바논": "lib", "Lebanon": "lib", "쿠웨이트": "kuw", "Kuwait": "kuw",
    "바레인": "bhr", "Bahrain": "bhr", "팔레스타인": "ple", "Palestine": "ple",
    "예멘": "yem", "Yemen": "yem", "오만": "oma", "Oman": "oma",
    "태국": "tha", "Thailand": "tha", "베트남": "vie", "Vietnam": "vie",
    "인도네시아": "idn", "Indonesia": "idn", "말레이시아": "mas", "Malaysia": "mas",
    "싱가포르": "sin", "Singapore": "sin", "인도": "ind", "India": "ind",
    "키르기스스탄": "kgz", "Kyrgyzstan": "kgz", "카자흐스탄": "kaz", "Kazakhstan": "kaz",
    "타지키스탄": "taj", "Tajikistan": "taj", "투르크메니스탄": "tkm", "Turkmenistan": "tkm",
    "홍콩": "hkg", "Hong Kong": "hkg", "북한": "prk", "North Korea": "prk",
    # KBL 명단에서 오는 표기 — '필리핀'·'터키'가 빠져 있어 카드 국기가 비어 있었다
    "필리핀": "phi", "Philippines": "phi", "터키": "tur",
    "북마케도니아": "mkd", "North Macedonia": "mkd", "보스니아": "bih", "Bosnia": "bih",
    "알바니아": "alb", "Albania": "alb", "몬테네그로": "mne", "Montenegro": "mne",
    "조지아": "geo", "Georgia": "geo", "아제르바이잔": "aze", "Azerbaijan": "aze",
    "아르메니아": "arm", "Armenia": "arm", "에스토니아": "est", "Estonia": "est",
    "라트비아": "lva", "Latvia": "lva", "리투아니아": "ltu", "Lithuania": "ltu",
    "벨라루스": "blr", "Belarus": "blr", "몰도바": "mda", "Moldova": "mda",
    "룩셈부르크": "lux", "Luxembourg": "lux", "안도라": "and", "Andorra": "and",
    "지브롤터": "gib", "Gibraltar": "gib", "리히텐슈타인": "lie", "Liechtenstein": "lie",
    "몰타": "mlt", "Malta": "mlt", "페로제도": "fro", "Faroe Islands": "fro",
    "코소보": "kos", "Kosovo": "kos", "키프로스": "cyp", "Cyprus": "cyp",
    "피지": "fij", "Fiji": "fij", "솔로몬제도": "sol", "Solomon Islands": "sol",
    "바누아투": "van", "Vanuatu": "van", "타히티": "tah", "Tahiti": "tah",
}

# 국내 리그 팀 색 — 카드 배경 그라데이션에 쓴다 (ESPN 이 팀 색을 주지 않는 리그)
KLEAGUE_COLOR = {
    "K01": "0B4EA2", "K02": "1E3A8A", "K03": "C8102E", "K04": "F26522", "K05": "0B6E4F",
    "K06": "C8102E", "K07": "F2A900", "K08": "0E4C92", "K09": "C8102E", "K10": "0F7B3C",
    "K17": "0B4EA2", "K18": "0B4EA2", "K20": "1D4E89", "K21": "E03A2F", "K22": "F5C518",
    "K26": "1D4E89", "K27": "B31B34", "K29": "0B4EA2", "K31": "C8102E", "K32": "1B5E20",
    "K35": "C8102E",
}
KBL_COLOR = {
    "서울 SK": "E1002A", "수원 KT": "1A1A1A", "울산 현대모비스": "E4002B",
    "안양 정관장": "C8102E", "창원 LG": "A6192E", "원주 DB": "00A651",
    "대구 한국가스공사": "F5A623", "고양 소노": "E8B00F", "서울 삼성": "00A0E9",
    "부산 KCC": "0B3C8C",
}


def _ts() -> int:
    return int(time.time())


def _fresh(entry, ttl: int) -> bool:
    return isinstance(entry, dict) and (_ts() - int(entry.get("t") or 0)) < ttl


def _inch_cm(value):
    try:
        return int(round(float(value) * 2.54))
    except Exception:  # noqa: BLE001
        return None


def _lb_kg(value):
    try:
        return int(round(float(value) * 0.4536))
    except Exception:  # noqa: BLE001
        return None


def pos_ko(sport_type: str, abbr: str, name: str = "") -> str:
    table = POS_KO.get(sport_type) or {}
    key = (abbr or "").upper()
    if key in table:
        return table[key]
    return (name or abbr or "").strip()


def flag_url(country: str) -> str:
    code = COUNTRY_CODE.get((country or "").strip())
    return f"https://a.espncdn.com/i/teamlogos/countries/500/{code}.png" if code else ""


def country_ko(name: str) -> str:
    """국가 이름을 한국어로 (COUNTRY_CODE 안의 한국어 표기를 재사용)."""
    raw = (name or "").strip()
    code = COUNTRY_CODE.get(raw)
    if code:
        for key, val in COUNTRY_CODE.items():
            if val == code and not key.isascii():
                return key
    return raw


def team_ko_cached(team: dict, league_key: str = "") -> str:
    """팀 이름을 사전에서만 찾는다 (번역 호출 없음 — leaders 수집용)."""
    abbr = (team.get("abbreviation") or "").upper()
    override = (KO_BY_LEAGUE.get(league_key) or {}).get(abbr)
    if override:
        return override
    if abbr and abbr in TEAMS_KO:
        return TEAMS_KO[abbr]
    return (team.get("shortDisplayName") or team.get("displayName") or team.get("name") or "").strip()


def stat_text(value, kind="int"):
    if value in (None, "", "-"):
        return "-"
    try:
        num = float(str(value).replace(",", ""))
    except Exception:  # noqa: BLE001
        return str(value)
    if kind == "avg3":
        return f"{num:.3f}"
    if kind == "avg2":
        return f"{num:.2f}"
    if kind == "avg1":
        return f"{num:.1f}"
    if kind == "pct":                 # 0~1 비율 → 61.0%
        return f"{num * 100:.1f}%" if num <= 1 else f"{num:.1f}%"
    return str(int(round(num)))


def espn_byathlete(sport_path: str, sort: str, season: int, limit: int = 10):
    """ESPN byathlete — 한 번의 호출로 선수·팀·기록을 모두 준다.

    카드용으로 id·등번호·포지션·팀 id·머리 사진과, 그 선수의 모든 부문 기록(totals)을 함께 담는다.
    totals 는 "2,838" 같은 표시용 문자열이라 그대로 카드에 쓴다.
    """
    url = (f"https://site.web.api.espn.com/apis/common/v3/sports/{sport_path}/statistics/byathlete"
           f"?region=us&lang=en&contentorigin=espn&isqualified=true&page=1&limit={limit}"
           f"&sort={urllib.parse.quote(sort + ':desc')}&season={season}&seasontype=2")
    payload = get_json(url)
    names = {(c.get("name") or ""): (c.get("names") or []) for c in payload.get("categories") or []}
    group, _, stat = sort.partition(".")
    keys = names.get(group) or []
    idx = keys.index(stat) if stat in keys else None
    out = []
    for pos, entry in enumerate(payload.get("athletes") or [], start=1):
        athlete = entry.get("athlete") or {}
        value = None
        if idx is not None:
            for cat in entry.get("categories") or []:
                if cat.get("name") == group:
                    totals = cat.get("totals") or []
                    if idx < len(totals):
                        value = totals[idx]
        stats = {}
        for cat in entry.get("categories") or []:
            cname = cat.get("name") or ""
            cnames = names.get(cname) or []
            for i, total in enumerate(cat.get("totals") or []):
                if i >= len(cnames):
                    break
                stats[f"{cname}.{cnames[i]}"] = total
                stats.setdefault(cnames[i], total)
        team = {"abbreviation": athlete.get("teamShortName") or "",
                "displayName": athlete.get("teamName") or "",
                "name": athlete.get("teamName") or ""}
        logos = athlete.get("teamLogos") or []
        position = athlete.get("position") or {}
        out.append({
            "rank": pos,
            "player": athlete.get("displayName") or "",
            "team": team_ko_cached(team, sport_path) if athlete.get("teamName") else "",
            "emblem": (logos[0].get("href") if logos else ""),
            "value": value,
            "id": str(athlete.get("id") or ""),
            "teamId": str(athlete.get("teamId") or ""),
            "jersey": str(athlete.get("jersey") or ""),
            "posShort": position.get("abbreviation") or "",
            "position": position.get("displayName") or "",
            "photo": ((athlete.get("headshot") or {}).get("href") or ""),
            "stats": stats,
        })
    return out


def _core_ref(url: str):
    try:
        return get_json(url)
    except Exception:  # noqa: BLE001
        return {}


def espn_core_leaders(sport: str, league: str, season: int, stype: int, limit: int = 12):
    """ESPN core /leaders — 해외축구는 byathlete 가 비어 있어 이 경로를 쓴다."""
    url = (f"{CORE_SEASON}/{sport}/leagues/{league}"
           f"/seasons/{season}/types/{stype}/leaders?limit={limit}")
    payload = get_json(url)
    return {c.get("name"): c.get("leaders") or [] for c in payload.get("categories") or []}


def _ref_id(ref: str):
    match = re.search(r"/(\d+)(?:\?|$)", ref or "")
    return match.group(1) if match else ""


# ── 선수 신상 (ESPN core athlete) ─────────────────────────────
def _athlete_profile(sport: str, league: str, season: int, aid: str, profiles: dict) -> dict:
    key = f"{sport}:{league}:{aid}"
    hit = profiles.get(key)
    if _fresh(hit, CARD_TTL):
        return hit
    data = _core_ref(f"{CORE_SEASON}/{sport}/leagues/{league}/seasons/{season}/athletes/{aid}")
    prof = hit if isinstance(hit, dict) else {}
    if data.get("displayName"):
        position = data.get("position") or {}
        birth = data.get("birthPlace") or {}
        country = (data.get("citizenship") or birth.get("country") or "").strip()
        prof = {
            "name": data.get("displayName") or "",
            "jersey": str(data.get("jersey") or ""),
            "posShort": position.get("abbreviation") or "",
            "pos": pos_ko(sport, position.get("abbreviation"), position.get("displayName")),
            "height": _inch_cm(data.get("height")),
            "weight": _lb_kg(data.get("weight")),
            "age": data.get("age"),
            "citizenship": country_ko(country),
            "flag": ((data.get("flag") or {}).get("href") or flag_url(country)),
            "photo": ((data.get("headshot") or {}).get("href") or ""),
            "t": _ts(),
        }
    else:
        prof = dict(prof, t=_ts(), miss=True)   # 없는 선수 — 14일 동안 다시 부르지 않는다
    profiles[key] = prof
    return prof


def _fetch_profiles(sport: str, league: str, season: int, aids: list[str], profiles: dict, workers: int = 8):
    need = [a for a in aids if a and not _fresh(profiles.get(f"{sport}:{league}:{a}"), CARD_TTL)]
    if not need or not budget_ok(START, 250):
        return
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(lambda a: _athlete_profile(sport, league, season, a, profiles), need))


# ── 팀 정보 (ESPN core team — 이름·엠블럼·팀 색) ──────────────
def _team_card(sport: str, league: str, season: int, tid: str, teams: dict) -> dict:
    key = f"{sport}:{league}:{tid}"
    hit = teams.get(key)
    if _fresh(hit, TEAM_TTL) and hit.get("color"):
        return hit
    data = _core_ref(f"{CORE_SEASON}/{sport}/leagues/{league}/seasons/{season}/teams/{tid}")
    logos = data.get("logos") or []
    info = {
        "name": data.get("displayName") or "",
        "abbr": data.get("abbreviation") or "",
        "logo": (logos[0].get("href") if logos else ""),
        "color": (data.get("color") or "").lstrip("#"),
        "alt": (data.get("alternateColor") or "").lstrip("#"),
        "t": _ts(),
    }
    if not info["name"]:
        info = dict(hit or {}, t=_ts(), miss=True)
    teams[key] = info
    return info


def _enrich_byathlete(sport: str, league: str, season: int, rows: list[dict],
                      profiles: dict, teams: dict) -> None:
    _fetch_profiles(sport, league, season, [r.get("id") for r in rows], profiles)
    tids = [t for t in {r.get("teamId") for r in rows} if t and not (
        _fresh(teams.get(f"{sport}:{league}:{t}"), TEAM_TTL) and (teams.get(f"{sport}:{league}:{t}") or {}).get("color"))]
    if tids and budget_ok(START, 250):
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda t: _team_card(sport, league, season, t, teams), tids))


def _card_row(row: dict, profile: dict, team: dict, stats4: list) -> dict:
    """지금까지 모은 값으로 카드용 필드를 채운 행을 만든다."""
    out = dict(row)
    out["id"] = str(row.get("id") or "")
    out["photo"] = profile.get("photo") or row.get("photo") or ""
    out["jersey"] = str(profile.get("jersey") or row.get("jersey") or "")
    out["posShort"] = profile.get("posShort") or row.get("posShort") or ""
    out["position"] = profile.get("pos") or pos_ko("soccer" if row.get("_soccer") else "", row.get("posShort"), row.get("position") or "") or ""
    out["height"] = profile.get("height")
    out["weight"] = profile.get("weight")
    out["age"] = profile.get("age")
    out["citizenship"] = profile.get("citizenship") or row.get("citizenship") or ""
    out["flag"] = profile.get("flag") or row.get("flag") or ""
    out["color"] = (team.get("color") or row.get("color") or "").lstrip("#")
    out["altColor"] = (team.get("alt") or row.get("altColor") or "").lstrip("#")
    tiles = []
    for s in stats4 or []:
        if not s:
            continue
        val = s.get("v")
        if val in (None, "", "-"):
            continue
        tiles.append({"k": s.get("k") or "", "v": str(val)})
    out["stats4"] = tiles[:4]
    out.pop("_soccer", None)
    out.pop("stats", None)
    return out


# ── 선수 연봉 (ESPN 계약) ──────────────────────────────────
# ESPN core athlete 의 `contracts` 는 시즌별 계약 $ref 목록이고, 각 계약
# (`/athletes/{id}/contracts/{연도}`)에 그 시즌 salary(USD)가 들어 있다. NBA 는 전 선수가 채워져 있고,
# MLB·NFL 은 옛 계약만 있거나 아예 없어서 대부분 null 이 된다. 해외축구·K리그·KBL 은 ESPN 에
# 계약 자료가 없다(KBL 은 아래 KBL_SALARY 표를 쓴다).
#   · 연도는 그 시즌의 마지막 해다(2026-27 시즌 → 2027). 지금 시즌 계약이 없으면 1년 전 계약까지 본다.
#   · 그보다 오래된 계약(예: MLB 2017)은 '최근 연봉'이 아니라서 버린다.
def _salary_season(sport_path: str, year: int) -> str:
    return f"{year - 1}-{str(year)[2:]}" if sport_path == "basketball/nba" else str(year)


def _salary_field(entry, sport_path: str) -> dict | None:
    """캐시 한 줄 → 카드에 싣는 salary 필드(연봉이 없으면 None)."""
    if not isinstance(entry, dict) or not entry.get("amount"):
        return None
    year = entry.get("year")
    out = {"amount": int(entry["amount"]), "currency": "USD", "kind": "salary"}
    if year:
        out["season"] = _salary_season(sport_path, int(year))
    return out


def espn_salary(sport_path: str, aid: str, season_year: int, cache: dict) -> dict | None:
    """선수의 지금 시즌 연봉(USD) — leaders-cache.json 의 `salaries` 에 7일 보관한다."""
    if not aid:
        return None
    store = cache.get("salaries")
    if not isinstance(store, dict):
        store = cache["salaries"] = {}
    key = f"{sport_path}:{aid}"
    hit = store.get(key)
    if isinstance(hit, dict):
        if _fresh(hit, SALARY_TTL if hit.get("amount") else SALARY_MISS_TTL):
            return _salary_field(hit, sport_path)
        if not budget_ok(START, 240):
            return _salary_field(hit, sport_path)   # 예산이 바닥나면 지난 값을 그대로 쓴다
    entry: dict = {"t": _ts()}
    sport, _, league = sport_path.partition("/")
    base = f"{CORE_SEASON}/{sport}/leagues/{league}/athletes/{aid}/contracts"
    try:
        listing = _core_ref(f"{base}?lang=en&region=us")
        years = []
        for item in listing.get("items") or []:
            match = re.search(r"/contracts/(\d{4})", item.get("$ref") or "")
            if match:
                years.append(int(match.group(1)))
        years = [y for y in sorted(set(years), reverse=True) if y <= season_year]
        if years and season_year - years[0] <= 1:
            data = _core_ref(f"{base}/{years[0]}?lang=en&region=us")
            salary = data.get("salary")
            if isinstance(salary, (int, float)) and salary > 0 and salary < 1_000_000_000:
                entry.update({"amount": int(salary), "year": years[0]})
            else:
                entry["miss"] = True
        else:
            entry["miss"] = True      # 지금 시즌 계약이 없거나 너무 옛 계약뿐이다
    except Exception as exc:  # noqa: BLE001
        print(f"  연봉 조회 실패 {key}: {str(exc)[:40]}", flush=True)
        entry["miss"] = True
    store[key] = entry
    return _salary_field(entry, sport_path)


# ── 해외축구 시즌 기록 ──────────────────────────────────────
def _soccer_stats(league: str, season: int, aid: str, sstats: dict) -> dict:
    key = f"{league}:{aid}"
    hit = sstats.get(key)
    if _fresh(hit, STATS_TTL):
        return hit.get("v") or {}
    data = _core_ref(f"{CORE_SEASON}/soccer/leagues/{league}/seasons/{season}"
                     f"/types/1/athletes/{aid}/statistics")
    ref = data.get("$ref") or ""
    if ref and "/statistics/" not in ref:
        ref += "/0"
    split = _core_ref(ref) if ref else {}
    values = {}
    for cat in ((split.get("splits") or {}).get("categories") or []):
        for st in cat.get("stats") or []:
            if st.get("name"):
                values[st["name"]] = st.get("displayValue")
    sstats[key] = {"v": values, "t": _ts()}
    return values


# ── 유럽축구 사진: Wikipedia / Wikimedia Commons ────────────
def _wiki_call(host: str, params: dict, tries: int = 3) -> dict:
    """위키미디어 API POST — 요청 간 최소 간격을 지키고 429 면 쉬었다 다시 한다."""
    body = urllib.parse.urlencode(params).encode()
    for attempt in range(tries):
        with _wiki_lock:
            wait = WIKI_GAP - (time.time() - _wiki_last[0])
            if wait > 0:
                time.sleep(wait)
            _wiki_last[0] = time.time()
        try:
            req = urllib.request.Request(host, data=body, headers={
                "User-Agent": WIKI_UA, "Accept": "application/json",
                "Content-Type": "application/x-www-form-urlencoded"})
            with urllib.request.urlopen(req, timeout=25) as res:
                return json.loads(res.read().decode("utf-8", "replace"))
        except Exception as exc:  # noqa: BLE001
            code = getattr(exc, "code", 0)
            if code == 429 or code >= 500:
                time.sleep(6 * (attempt + 1))
                continue
            return {}
    return {}


def _norm_name(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.translate(_TRANSLIT)
    return re.sub(r"[^a-z0-9 ]+", " ", text.lower()).strip()


def _wiki_pages(titles: list[str]) -> dict:
    """문서 제목 후보 → {요청 제목: page}. 넘겨주기(redirect)·표제어 정규화를 따라간다."""
    out = {}
    for i in range(0, len(titles), 40):
        chunk = [t for t in titles[i:i + 40] if t]
        if not chunk:
            continue
        data = _wiki_call(WIKI_API, {
            "action": "query", "titles": "|".join(chunk), "redirects": "1",
            "prop": "pageprops", "ppprop": "wikibase_item", "format": "json", "formatversion": "2"})
        query = data.get("query") or {}
        pages = {p.get("title"): p for p in (query.get("pages") or []) if p.get("title")}
        alias = {}
        for n in query.get("normalized") or []:
            alias[n.get("from")] = n.get("to")
        for r in query.get("redirects") or []:
            alias[r.get("from")] = r.get("to")
        for title in chunk:
            cur = title
            for _ in range(3):
                cur = alias.get(cur, cur)
            page = pages.get(cur)
            if page is not None:
                out[title] = page
    return out


def _wiki_search(name: str, limit: int = 4) -> list[str]:
    """이름으로 문서 찾기 — 'footballer' 를 붙여 동명이인(정치인·배우)을 피한다."""
    data = _wiki_call(WIKI_API, {
        "action": "query", "list": "search", "srsearch": f"{name} footballer",
        "srlimit": str(limit), "format": "json"})
    return [h.get("title") for h in ((data.get("query") or {}).get("search") or []) if h.get("title")]


def _wd_entities(qids: list[str]) -> dict:
    out = {}
    for i in range(0, len(qids), 40):
        chunk = [q for q in qids[i:i + 40] if q]
        if not chunk:
            continue
        data = _wiki_call(WIKIDATA_API, {
            "action": "wbgetentities", "ids": "|".join(chunk),
            "props": "claims|labels|aliases|descriptions", "languages": "en", "format": "json"})
        out.update(data.get("entities") or {})
    return out


def _claim_values(entity: dict, prop: str) -> list:
    vals = []
    for claim in ((entity.get("claims") or {}).get(prop) or []):
        value = ((claim.get("mainsnak") or {}).get("datavalue") or {}).get("value")
        if isinstance(value, dict) and value.get("id"):
            vals.append(value["id"])
        elif isinstance(value, str):
            vals.append(value)
        elif isinstance(value, dict) and value.get("time"):
            vals.append(value["time"])
    return vals


def _commons_thumbs(files: list[str], width: int = 500) -> dict:
    out = {}
    for i in range(0, len(files), 40):
        chunk = [f for f in files[i:i + 40] if f]
        if not chunk:
            continue
        data = _wiki_call(COMMONS_API, {
            "action": "query", "titles": "|".join(f"File:{f}" for f in chunk),
            "prop": "imageinfo", "iiprop": "url|mime|size", "iiurlwidth": str(width),
            "format": "json", "formatversion": "2"})
        for page in ((data.get("query") or {}).get("pages") or []):
            title = (page.get("title") or "").replace("File:", "")
            infos = page.get("imageinfo") or []
            if infos:
                out[title] = infos[0].get("thumburl") or infos[0].get("url") or ""
    return out


def resolve_soccer_photos(players: list[dict], cache: dict) -> dict:
    """유럽축구 선수 사진 찾기.

    영문 이름 → enwiki 문서 → 위키데이터 항목이 '축구선수(P106)'·'사람(P31)'인지 확인 →
    이름·출생연도가 맞는지 확인 → P18(사진) → Commons 500px 썸네일.
    확인이 안 되면 사진을 넣지 않는다(null → 앱이 유니폼 카드로 그린다).
    결과는 30일 동안 leaders-cache.json 에 남긴다.
    """
    photos = cache.get("photos")
    if not isinstance(photos, dict):
        photos = cache["photos"] = {}
    todo = [p for p in players if p.get("id") and not _fresh(photos.get(p["id"]), PHOTO_TTL)]
    if not todo:
        return photos
    names = {p["id"]: (p.get("name") or "").strip() for p in todo}

    def put(pid, **kw):
        entry = {"t": _ts(), "photo": None}
        entry.update(kw)
        photos[pid] = entry

    def _judge(ent: dict, wanted: set[str], age) -> tuple[bool, str]:
        """위키데이터 항목이 이 선수가 맞는지 확인한다."""
        inst = _claim_values(ent, "P31")
        occ = _claim_values(ent, "P106")
        if "Q4167410" in inst or "Q22808320" in inst:   # 동음이의 문서
            return False, "disambig"
        if FOOTBALLER_QID not in occ:
            return False, "not_footballer"
        if inst and HUMAN_QID not in inst:
            return False, "not_human"
        label = _norm_name((((ent.get("labels") or {}).get("en") or {}).get("value")) or "")
        aliases = {_norm_name(a.get("value")) for a in (((ent.get("aliases") or {}).get("en")) or [])}
        if not (wanted & ({label} | aliases)):
            return False, "name_mismatch"
        births = _claim_values(ent, "P569")
        if age and births:
            try:
                year = int(births[0][1:5])
                if abs(int(age) - (datetime.now(KST).year - year)) > 1:
                    return False, "age_mismatch"
            except Exception:  # noqa: BLE001
                pass
        return True, "ok"

    ages = {p["id"]: p.get("age") for p in todo}
    accepted: dict[str, tuple] = {}   # aid -> (qid, P18 파일명)
    reasons: dict[str, str] = {}

    def judge_candidates(cands: dict):
        """{aid: [(title, qid), ...]} → 통과한 것만 accepted 에."""
        all_qids = [q for lst in cands.values() for _, q in lst]
        ents = _wd_entities(all_qids) if all_qids else {}
        for pid, lst in cands.items():
            if pid in accepted:
                continue
            wanted = {_norm_name(names.get(pid) or "")}
            for title, qid in lst:
                ent = ents.get(qid) or {}
                if not ent:
                    reasons.setdefault(pid, "no_entity")
                    continue
                ok, why = _judge(ent, wanted | {_norm_name(title)}, ages.get(pid))
                if not ok:
                    reasons[pid] = why
                    continue
                files = _claim_values(ent, "P18")
                if not files:
                    reasons[pid] = "no_image"
                    continue
                accepted[pid] = (qid, files[0])
                reasons.pop(pid, None)
                break

    # 1) 이름 그대로 문서 찾기
    pages = _wiki_pages([n for n in names.values() if n])
    exact = {}
    for pid, name in names.items():
        page = pages.get(name) or {}
        qid = (page.get("pageprops") or {}).get("wikibase_item") or ""
        if qid:
            exact[pid] = [(page.get("title") or name, qid)]
    judge_candidates(exact)

    # 2) 확인이 안 된 선수는 '이름 + footballer' 검색 결과로 (한 실행에 정해 둔 인원까지)
    rest = [p for p in todo if p["id"] not in accepted]
    searched = {}
    for p in rest[:WIKI_MAX_SEARCH]:
        if not budget_ok(START, 240):
            break
        name = names.get(p["id"]) or ""
        if not name:
            continue
        titles = _wiki_search(name, limit=4)
        if titles:
            searched[p["id"]] = titles
    if searched:
        found = _wiki_pages([t for lst in searched.values() for t in lst])
        cands = {}
        for pid, titles in searched.items():
            lst = []
            for title in titles:
                page = found.get(title) or {}
                qid = (page.get("pageprops") or {}).get("wikibase_item") or ""
                if qid:
                    lst.append((page.get("title") or title, qid))
            if lst:
                cands[pid] = lst
        judge_candidates(cands)

    # 3) Commons 썸네일
    thumbs = _commons_thumbs([f for _, f in accepted.values()])
    checked = set(exact) | set(searched)
    for pid in {p["id"] for p in todo}:
        if pid in accepted:
            qid, fname = accepted[pid]
            url = thumbs.get(fname) or ""
            put(pid, photo=url or None, reason="ok" if url else "no_thumb", qid=qid)
        elif pid in checked:
            put(pid, reason=reasons.get(pid) or "no_match")
        # 검색 차례가 오지 않은 선수는 기록을 남기지 않는다 → 다음 실행에서 이어서 본다
    return photos


# ── K리그 상세 (키·몸무게·생일·국적) ────────────────────────
def _kleague_detail(pid: str, kleague_cache: dict) -> dict:
    hit = kleague_cache.get(pid)
    if _fresh(hit, CARD_TTL):
        return hit
    info = {"t": _ts()}
    try:
        req = urllib.request.Request(f"{KLEAGUE}/record/playerDetail.do?playerId={pid}",
                                     headers={"User-Agent": UA, "Accept-Language": "ko-KR",
                                              "Accept": "text/html,*/*"})
        with urllib.request.urlopen(req, timeout=25) as res:
            html_text = res.read().decode("utf-8", "replace")
        info["html"] = html_text
        table = {}
        for th, td in re.findall(r"<th>(.*?)</th>\s*<td[^>]*>(.*?)</td>", html_text, re.S):
            key = re.sub(r"<[^>]+>", "", th).strip()
            val = re.sub(r"<[^>]+>", "", td).replace("&nbsp;", " ").strip()
            if key and val:
                table[key] = val
        info.update({
            "name": table.get("이름", ""),
            "en": table.get("영문명", ""),
            "team": table.get("소속구단", ""),
            "posShort": table.get("포지션", ""),
            "num": table.get("배번", ""),
            "country": table.get("국적", ""),
            "height": int(table["키"]) if table.get("키", "").isdigit() else None,
            "weight": int(table["몸무게"]) if table.get("몸무게", "").isdigit() else None,
            "birth": table.get("생년월일", ""),
        })
        birth = table.get("생년월일", "")
        if re.match(r"^\d{4}/\d{2}/\d{2}$", birth):
            y, m, d = (int(x) for x in birth.split("/"))
            today = datetime.now(KST).date()
            age = today.year - y - ((today.month, today.day) < (m, d))
            info["age"] = age
    except Exception as exc:  # noqa: BLE001
        print(f"  K리그 선수 상세 실패 {pid}: {exc}", flush=True)
        info["miss"] = True
    info.pop("html", None)
    kleague_cache[pid] = info
    return info


def _kleague_photo(img1: str, pid: str, photo_cache: dict | None = None) -> str:
    """K리그 공식 사진(4~5MB PNG)을 카드용 560px WebP 로 줄여 data/img/kleague 에 둔다.

    K리그 공식 사진은 **투명 배경 PNG** 다(구단 배경 위에 얹어 쓰는 누끼 원본).
    그래서 배경을 지우거나 다른 색으로 채우지 않고 **투명도까지 원본 그대로** 줄여 저장한다.
    예전에는 `.convert("RGB")` 로 알파를 버렸는데, 투명 영역의 RGB 에 남아 있던 회색
    스튜디오 배경이 그대로 드러나 사진 안에 회색 사각형이 겹쳐 보였다(하정우 카드).
    Pillow 가 없는 환경에서는 원본 URL 을 쓰되, 7일 동안은 다시 받지 않는다(4~5MB).
    """
    rel = f"img/kleague/{pid}.webp"
    path = os.path.join(DATA_DIR, rel)
    if os.path.exists(path) and os.path.getsize(path) > 2000:
        return "./data/" + rel
    src = f"{KLEAGUE_CDN}{img1}" if img1.startswith("/") else img1
    if not src:
        return ""
    if photo_cache is not None:
        hit = photo_cache.get(pid)
        if _fresh(hit, 7 * 86400) and hit.get("src"):
            return hit["src"]
    try:
        raw = http_get(src, timeout=40)
        from PIL import Image  # noqa: PLC0415 — Pillow 가 없으면 원본 URL 로 넘어간다
        import io  # noqa: PLC0415
        image = Image.open(io.BytesIO(raw))
        image = image.convert("RGBA")      # 알파 보존 — 원본 배경을 건드리지 않는다
        width, height = image.size
        if width > 560:
            image = image.resize((560, max(1, int(height * 560 / width))), Image.LANCZOS)
        os.makedirs(KLEAGUE_IMG_DIR, exist_ok=True)
        image.save(path, "WEBP", quality=82, method=4)
        return "./data/" + rel
    except Exception as exc:  # noqa: BLE001
        print(f"  K리그 사진 압축 불가 {pid}: {str(exc)[:50]}", flush=True)
        if photo_cache is not None:
            photo_cache[pid] = {"src": src, "t": _ts()}
        return src


def _kbl_num(value) -> float | int | None:
    """KBL 키·몸무게 값 → 카드용 숫자. 200.0 은 200 으로, 188.8 은 소수 한 자리로."""
    try:
        num = float(value)
    except Exception:  # noqa: BLE001
        return None
    if num <= 0:
        return None
    return int(round(num)) if abs(num - round(num)) < 0.05 else round(num, 1)


def _kbl_age(birthday: str) -> int | None:
    """'19950829' → 만 나이 (K리그 생년월일과 같은 셈)."""
    raw = re.sub(r"[^0-9]", "", str(birthday or ""))
    if len(raw) != 8:
        return None
    try:
        born = datetime.strptime(raw, "%Y%m%d").date()
    except ValueError:
        return None
    today = datetime.now(KST).date()
    age = today.year - born.year - ((today.month, today.day) < (born.month, born.day))
    return age if 0 < age < 100 else None


def kbl_profiles(pcodes: list[str], cache: dict) -> dict:
    """KBL 선수 신상(키·몸무게·생년월일·국적) — 시즌 명단을 통째로 받아 캐시에 남긴다.

    KBL 공식 선수 상세 페이지(/player/player/{pcode})는 신장·생년월일·국적만 주고
    **몸무게가 없다**(공식 페이지에 항목 자체가 없음). 몸무게까지 있는 곳은 시즌 선수 명단
    (`api-stats.kbl.or.kr/api/players?seasonCode=`) 이고, 한 번의 요청으로 시즌 전원(600여 명)을
    준다. 5분마다 도는 수집기가 매번 520KB 를 받지 않도록 결과를 leaders-cache.json 의
    `kblbio` 에 24시간 남긴다. 하루에 명단을 한 번만 받고, 그날 순위에 없는 선수는 다음 날 채운다.

    명단에는 주소·연락처·연봉 같은 값도 함께 오지만 카드에 쓰는 몇 가지만 남긴다
    (11-28 부터 등번호·포지션도 함께 — KBL 순위를 10위까지 넓히면서 카드 스탯을 채운다).
    """
    store = cache.get("kblbio") or {}
    players = {k: v for k, v in (store.get("players") or {}).items() if isinstance(v, dict)}
    # v2 — 등번호·포지션까지 담는다(11-28, KBL 순위 10위 확장과 함께). 예전 캐시는 한 번 다시 받는다.
    if _fresh(store, KBL_BIO_TTL) and int(store.get("v") or 0) >= 2:
        return players          # 오늘 이미 명단을 받았다 — 없는 선수는 내일 다시 본다
    try:
        season = str(store.get("season") or "")
        if not season:
            recent = kr_get_json("https://kbl-api.sports2i.com/api/v1/Common/recent-seasons?seriesCd=1",
                                 KBL_STATS_HEADERS)
            rows = (recent or {}).get("data") if isinstance(recent, dict) else recent
            season = str((rows or [{}])[0].get("seasonCode") or "")
        if not season:
            raise ValueError("시즌 코드를 받지 못했습니다")
        data = kr_get_json(f"{KBL_STATS}/api/players?seasonCode={season}", KBL_STATS_HEADERS)
        roster = (data or {}).get("data") if isinstance(data, dict) else data
        by_no = {str(r.get("playerNo") or ""): r for r in (roster or []) if r.get("playerNo")}
        stamp = _ts()
        got = 0
        for pcode in pcodes:
            row = by_no.get(pcode)
            if not row:
                continue
            players[pcode] = {
                "height": _kbl_num(row.get("pHeight")), "weight": _kbl_num(row.get("pWeight")),
                "age": _kbl_age(row.get("birthday")),
                "country": (row.get("country") or "").strip(),
                "jersey": str(row.get("backNum") or "").strip(),
                "pos": (row.get("pos") or "").strip(),
                "t": stamp,
            }
            got += 1
        cache["kblbio"] = {"t": stamp, "season": season, "v": 2, "players": players}
        print(f"  KBL 선수 신상 {got}/{len(pcodes)}명 (시즌 {season} 명단 {len(by_no)}명)", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"  KBL 선수 신상 실패: {exc}", flush=True)
        # 실패는 5분마다 다시 조르지 않고 한 시간 뒤에 다시 본다(명단이 520KB라서).
        cache["kblbio"] = {"t": _ts() - KBL_BIO_TTL + 3600, "v": 2,
                           "season": store.get("season") or "", "players": players}
    return players


# KBL 공식 기록 서버의 부문별 순위 — 앱에 보이는 다섯 부문과 정렬 키(sortDataSc)
KBL_RECORDS_API = f"{KBL_STATS}/api/records/player/general/traditional"
KBL_PARTS = [
    ("score", "득점", "SCORE", "score"),
    ("rb", "리바운드", "RB", "rb"),
    ("ast", "어시스트", "A_S", "aS"),
    ("bs", "블록", "B_S", "bS"),
    ("stl", "스틸", "S_T", "sT"),
]


def kbl_season_code(cache: dict) -> str:
    """지금 시즌 코드(49 = 2026-27) — 선수 명단 캐시에 있으면 그대로 쓴다."""
    season = str(((cache.get("kblbio") or {}).get("season")) or "")
    if season:
        return season
    try:
        recent = kr_get_json("https://kbl-api.sports2i.com/api/v1/Common/recent-seasons?seriesCd=1",
                             KBL_STATS_HEADERS)
        rows = (recent or {}).get("data") if isinstance(recent, dict) else recent
        return str((rows or [{}])[0].get("seasonCode") or "")
    except Exception as exc:  # noqa: BLE001
        print(f"  KBL 시즌 코드 실패: {exc}", flush=True)
        return ""


def kbl_rank_rows(season: str, sort_key: str, limit: int = 10) -> list[dict]:
    """KBL 정규시즌 한 부문 1~limit위 — 공식 홈페이지 '선수기록 > 규정 순위'와 같은 값.

    api.kbl.or.kr/league/season-leader 는 부문마다 5명만 주고 쿼리로 늘릴 수 없다.
    KBL 공식 홈페이지가 쓰는 기록 엔드포인트는 sortDataSc 로 부문을, listCn 으로 행 수를
    정할 수 있고, ruleCk=1 이면 앱에 보이는 '규정 순위'(최소 경기수 규정 적용) 그대로 준다.
    한 행에 다섯 부문의 경기당 기록이 모두 실려 와 카드 스탯도 이걸로 채운다.
    """
    url = (f"{KBL_RECORDS_API}?seasonCode={season}&gameCode=01&sortDataSc={sort_key}"
           f"&sortOrderSc=desc&listCn={limit}&pageNo=1&ruleCk=1&perCn=1&lastCn=0"
           f"&partIfList=0&draftNo=0")
    data = kr_get_json(url, KBL_STATS_HEADERS)
    rows = (data or {}).get("data") if isinstance(data, dict) else data
    return [r for r in (rows or []) if r.get("playerNo")][:limit]


def kbl_leaders(cache: dict) -> dict | None:
    """KBL 선수 순위 1~10위(다섯 부문) → leaders.json 의 KBL 리그 한 덩어리."""
    season = kbl_season_code(cache)
    if not season:
        return None
    tops = []
    for key, label, sort_key, field in KBL_PARTS:
        tops.append((key, label, field, kbl_rank_rows(season, sort_key)))
    if not any(rows for _, _, _, rows in tops):
        return None
    pcodes: list[str] = []
    for _, _, _, rows in tops:
        for item in rows:
            pcode = str(item.get("playerNo") or "")
            if pcode and pcode not in pcodes:
                pcodes.append(pcode)
    bios = kbl_profiles(pcodes, cache) if pcodes else {}
    emblem_by_team = {}
    try:
        for row in kbl_standings()[0]["rows"]:
            emblem_by_team[row["team"]] = row["emblem"]
    except Exception:  # noqa: BLE001
        pass
    cats = []
    for key, label, field, rows in tops:
        out = []
        for item in rows:
            pcode = str(item.get("playerNo") or "")
            bio = bios.get(pcode) or {}
            team_name = kbl_name((item.get("teamName1") or "").strip())
            tiles = [{"k": lbl, "v": stat_text(item.get(src), "avg1")}
                     for _, lbl, _, src in KBL_PARTS]
            tiles = [t for t in tiles if t["v"] not in (None, "", "-")]
            if len(tiles) < 3 and item.get("gameCount"):
                tiles.append({"k": "경기", "v": str(item.get("gameCount"))})
            out.append({
                "rank": item.get("rankNo") or (len(out) + 1),
                "player": (item.get("kname") or "").strip(),
                "team": team_name, "emblem": emblem_by_team.get(team_name, ""),
                "value": stat_text(item.get(field), "avg1"),
                "id": pcode,
                "photo": f"https://kbl.or.kr/files/kbl/players-photo/{pcode}.png",
                "jersey": str(bio.get("jersey") or ""),
                "position": pos_ko("basketball", bio.get("pos") or "", ""),
                "posShort": bio.get("pos") or "",
                "height": bio.get("height"), "weight": bio.get("weight"), "age": bio.get("age"),
                "citizenship": bio.get("country") or "", "flag": flag_url(bio.get("country") or ""),
                "color": KBL_COLOR.get(team_name, ""), "altColor": "",
                "en": item.get("ename") or "",
                "stats4": tiles[:4],
                "salary": kbl_salary(team_name, item.get("kname") or ""),
            })
        if out:
            cats.append({"key": key, "name": label, "rows": out})
    if not cats:
        return None
    print(f"  KBL 선수 순위 {len(cats)}부문 " +
          "/".join(f"{c['name']} {len(c['rows'])}" for c in cats), flush=True)
    return {"id": "kbl", "sport": "농구", "name": "KBL",
            "season": "2026-27", "source": "KBL", "categories": cats}


def kbl_leaders_legacy(leagues: list, cache: dict) -> None:
    """예전 길 — api.kbl.or.kr/league/season-leader(부문당 5명).

    규정 순위 엔드포인트가 막혔을 때만 부른다. 빈 KBL 순위보다 5명이라도 있는 게 낫다.
    """
    try:
        parts = kr_get_json(f"{KBL_API}/league/season-leader", KBL_HEADERS)
        emblem_by_team = {}
        try:
            for row in kbl_standings()[0]["rows"]:
                emblem_by_team[row["team"]] = row["emblem"]
        except Exception:  # noqa: BLE001
            pass
        labels = {"score": "득점", "rb": "리바운드", "ast": "어시스트", "bs": "블록", "stl": "스틸"}
        # 선수별로 5부문 값을 모아 카드 스탯 4칸을 만든다
        by_player: dict[str, dict] = {}
        for part in parts or []:
            key = part.get("part")
            if key not in labels:
                continue
            for item in (part.get("list") or [])[:10]:
                player = item.get("player") or {}
                pcode = str(player.get("pcode") or "")
                if not pcode:
                    continue
                slot = by_player.setdefault(pcode, {"player": player, "values": {}})
                slot["values"][key] = stat_text(item.get("value"), "avg1")
        cats = []
        # 선수 신상(키·몸무게·나이·국적) — 순위에 나온 선수만 모아 한 번에 받아 온다
        pcodes: list[str] = []
        for part in parts or []:
            for item in (part.get("list") or [])[:10]:
                pcode = str((item.get("player") or {}).get("pcode") or "")
                if pcode and pcode not in pcodes:
                    pcodes.append(pcode)
        bios = kbl_profiles(pcodes, cache) if pcodes else {}
        for part in parts or []:
            key = part.get("part")
            if key not in labels:
                continue
            rows = []
            for pos, item in enumerate((part.get("list") or [])[:10], start=1):
                player = item.get("player") or {}
                pcode = str(player.get("pcode") or "")
                team_name = kbl_name((player.get("tname") or "").strip())
                merged = (by_player.get(pcode) or {}).get("values") or {}
                bio = bios.get(pcode) or {}
                tiles = [{"k": labels[k], "v": merged.get(k)} for k in ("score", "rb", "ast", "bs", "stl")]
                tiles = [t for t in tiles if t["v"] not in (None, "", "-")]
                if len(tiles) < 3 and item.get("gameCount"):
                    tiles.append({"k": "경기", "v": str(item.get("gameCount"))})
                rows.append({
                    "rank": pos, "player": (player.get("pname") or "").strip(),
                    "team": team_name, "emblem": emblem_by_team.get(team_name, ""),
                    "value": stat_text(item.get("value"), "avg1"),
                    "id": pcode, "photo": player.get("img") or "",
                    "jersey": str(player.get("backNum") or ""),
                    "position": pos_ko("basketball", player.get("pos") or "", ""),
                    "posShort": player.get("pos") or "",
                    "height": bio.get("height"), "weight": bio.get("weight"), "age": bio.get("age"),
                    "citizenship": bio.get("country") or "", "flag": flag_url(bio.get("country") or ""),
                    "color": KBL_COLOR.get(team_name, ""), "altColor": "",
                    "en": player.get("ename") or "",
                    "stats4": tiles[:4],
                    "salary": kbl_salary(team_name, player.get("pname") or ""),
                })
            if rows:
                cats.append({"key": key, "name": labels[key], "rows": rows})
        if cats:
            leagues.append({"id": "kbl", "sport": "농구", "name": "KBL",
                            "season": "2026-27", "source": "KBL", "categories": cats})
            print(f"  KBL 선수 순위(대체) {len(cats)}부문", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"  KBL 선수 순위(대체) 실패: {exc}", flush=True)


def build_leaders(now: datetime) -> None:
    cache = read_json(LEADER_CACHE, {}) or {}
    athletes = cache.get("athletes") or {}
    teams = cache.get("teams") or {}
    profiles = cache.get("profiles") or {}
    sstats = cache.get("sstats") or {}
    kleague_cache = cache.get("kleague") or {}
    kphoto = cache.get("kphoto") or {}
    year = now.year
    nba_season = year + 1 if now.month >= 9 else year
    leagues = []
    soccer_rows: list[dict] = []
    soccer_players: dict[str, dict] = {}

    # ── ESPN byathlete: MLB · NBA · NFL ──
    for cfg in BYATHLETE_CFG:
        season = nba_season if cfg["id"] == "nba" else year
        sport_type, league_slug = cfg["espn"].split("/")
        cats = []
        for sort, label, kind in cfg["cats"]:
            rows, used_season = [], season
            for attempt_season in (season, season - 1):
                try:
                    rows = espn_byathlete(cfg["espn"], sort, attempt_season, limit=10)
                except Exception as exc:  # noqa: BLE001
                    print(f"  {cfg['name']} {label} 실패: {exc}", flush=True)
                    rows = []
                if rows:
                    used_season = attempt_season
                    break
            if not rows:
                continue
            _enrich_byathlete(sport_type, league_slug, used_season, rows, profiles, teams)
            group = sort.split(".")[0]
            table = STAT4_CFG[cfg["id"]].get(group) or STAT4_CFG[cfg["id"]].get("*") or []
            out_rows = []
            for r in rows:
                prof = profiles.get(f"{sport_type}:{league_slug}:{r['id']}") or {}
                team = teams.get(f"{sport_type}:{league_slug}:{r.get('teamId') or ''}") or {}
                stats = r.get("stats") or {}
                tiles = [{"k": k, "v": stats.get(key)} for key, k in table]
                base = {k: r[k] for k in ("rank", "player", "team", "emblem")}
                base.update({"id": r.get("id"), "photo": r.get("photo"), "jersey": r.get("jersey"),
                             "posShort": r.get("posShort"), "position": r.get("position")})
                base["value"] = stat_text(r["value"], kind)
                card = _card_row(base, dict(prof, pos=prof.get("pos") or pos_ko(
                    sport_type, r.get("posShort"), r.get("position"))), team, tiles)
                card["salary"] = espn_salary(cfg["espn"], str(r.get("id") or ""), used_season, cache)
                out_rows.append(card)
            cats.append({"key": sort, "name": label, "season": str(used_season), "rows": out_rows})
        if cats:
            label = f"{season - 1}-{str(season)[2:]}" if cfg["id"] == "nba" else str(season)
            leagues.append({"id": cfg["id"], "sport": cfg["sport"], "name": cfg["name"],
                            "season": label, "source": "ESPN", "categories": cats})
            print(f"  {cfg['name']} 선수 순위 {len(cats)}부문", flush=True)

    # ── ESPN core: 해외축구 (참조 → 이름·팀·로고·팀 색, 캐시 사용) ──
    def team_info(team_id: str, league_key: str):
        if not team_id:
            return "", "", {}
        key = f"soccer:{league_key}:{team_id}"
        hit = teams.get(key) or teams.get(team_id)
        if not _fresh(hit, TEAM_TTL) or not (hit or {}).get("color"):
            data = _core_ref(f"{CORE_SEASON}/soccer/leagues/{league_key}"
                             f"/seasons/{year}/teams/{team_id}")
            logos = data.get("logos") or []
            if data.get("displayName"):
                hit = {"name": data.get("displayName") or "",
                       "abbr": data.get("abbreviation") or "",
                       "logo": logos[0].get("href") if logos else "",
                       "color": (data.get("color") or "").lstrip("#"),
                       "alt": (data.get("alternateColor") or "").lstrip("#"),
                       "t": _ts()}
                teams[key] = hit
        hit = hit or {}
        ko = team_ko_cached({"abbreviation": hit.get("abbr", ""), "displayName": hit.get("name", ""),
                             "name": hit.get("name", "")}, f"soccer/{league_key}")
        return ko or hit.get("name", ""), hit.get("logo", ""), hit

    for slug, name in SOCCER_CFG:
        try:
            cats_raw = espn_core_leaders("soccer", slug, year, 1, limit=12)
        except Exception as exc:  # noqa: BLE001
            print(f"  {name} 선수 순위 실패: {exc}", flush=True)
            continue
        recent = {k: (cats_raw.get(k) or [])[:10] for k, _ in SOCCER_CATS}
        ids = []
        for entries in recent.values():
            for entry in entries:
                aid = _ref_id(((entry.get("athlete") or {}).get("$ref")) or "")
                if aid and aid not in ids:
                    ids.append(aid)
        _fetch_profiles("soccer", slug, year, ids, profiles)
        for aid in ids:
            prof = profiles.get(f"soccer:{slug}:{aid}") or {}
            if prof.get("name"):
                athletes[aid] = prof["name"]
                soccer_players[aid] = {"id": aid, "name": prof["name"], "age": prof.get("age")}
        # 이 리그에서 그 선수가 올린 득점·도움·세이브 (카드 스탯에 그대로 사용)
        own = {}
        for key, _ in SOCCER_CATS:
            for entry in recent.get(key) or []:
                aid = _ref_id(((entry.get("athlete") or {}).get("$ref")) or "")
                if aid:
                    own.setdefault(aid, {})[key] = stat_text(entry.get("value"), "int")
        picked = []
        for key, label in SOCCER_CATS:
            leaders = recent.get(key) or []
            rows = []
            for pos, entry in enumerate(leaders, start=1):
                aid = _ref_id(((entry.get("athlete") or {}).get("$ref")) or "")
                tid = _ref_id(((entry.get("team") or {}).get("$ref")) or "")
                team_name, logo, team = team_info(tid, slug)
                prof = profiles.get(f"soccer:{slug}:{aid}") or {}
                stats = _soccer_stats(slug, year, aid, sstats) if aid else {}
                if key == "saves":
                    # 골키퍼 카드 — 득점·도움 대신 선방 기록을 세운다
                    tiles = [
                        {"k": "세이브", "v": (own.get(aid) or {}).get("saves") or stats.get("saves")},
                        {"k": "선방률", "v": stat_text(stats.get("savePct"), "pct")},
                        {"k": "무실점", "v": stats.get("cleanSheet")},
                        {"k": "경기", "v": stats.get("appearances")},
                    ]
                else:
                    tiles = [
                        {"k": "득점", "v": (own.get(aid) or {}).get("goals") or stats.get("totalGoals")},
                        {"k": "도움", "v": (own.get(aid) or {}).get("assists") or stats.get("goalAssists")},
                        {"k": "슈팅", "v": stats.get("totalShots")},
                        {"k": "경기", "v": stats.get("appearances")},
                    ]
                row = _card_row({
                    "rank": pos, "player": prof.get("name") or athletes.get(aid, ""),
                    "team": team_name, "emblem": logo, "value": stat_text(entry.get("value"), "int"),
                    "id": aid, "_soccer": True,
                }, prof, team, tiles)
                rows.append(row)
                soccer_rows.append(row)
            rows = [r for r in rows if r["player"]]
            if rows:
                picked.append({"key": key, "name": label, "rows": rows})
        if picked:
            leagues.append({"id": slug, "sport": "해외축구", "name": name,
                            "season": f"{year}-{str(year + 1)[2:]}", "source": "ESPN",
                            "categories": picked})
            print(f"  {name} 선수 순위 {len(picked)}부문", flush=True)

    # ── K리그1·2 ──
    for lid, lname in ((1, "K리그1"), (2, "K리그2")):
        cats = []
        for code, label, field in (("GOAL", "득점", "goalQty"), ("ASSIST", "도움", "assistQty"),
                                   ("AP", "공격포인트", "apQty")):
            try:
                data = kr_post_json(f"{KLEAGUE}/record/rankSort.do",
                                    {"year": str(year), "leagueId": str(lid), "recordType": code})
            except Exception as exc:  # noqa: BLE001
                print(f"  {lname} {label} 실패: {exc}", flush=True)
                continue
            items = (((data or {}).get("data") or {}).get("list") or [])[:10]
            need = [str(it.get("playerId")) for it in items
                    if it.get("playerId") and not _fresh(kleague_cache.get(str(it.get("playerId"))), CARD_TTL)]
            if need and budget_ok(START, 240):
                with ThreadPoolExecutor(max_workers=6) as pool:
                    list(pool.map(lambda pid: _kleague_detail(pid, kleague_cache), need))
            rows = []
            for pos, item in enumerate(items, start=1):
                pid = str(item.get("playerId") or "")
                det = kleague_cache.get(pid) or {}
                team_id = (item.get("teamId") or "").strip().upper()
                team_name = (item.get("teamName") or "").strip()
                photo = _kleague_photo(item.get("img1") or "", pid, kphoto) if item.get("img1") else ""
                position = det.get("posShort") or ""
                tiles = [
                    {"k": "득점", "v": item.get("goalQty")},
                    {"k": "도움", "v": item.get("assistQty")},
                    {"k": "공격포인트", "v": item.get("apQty")},
                    {"k": "경기", "v": item.get("gameQty")},
                ]
                rows.append({
                    "rank": pos, "player": (item.get("name") or "").strip(), "team": team_name,
                    "emblem": kleague_logo(item.get("teamId")),
                    "value": str(item.get(field) if item.get(field) is not None else "-"),
                    "id": pid, "photo": photo,
                    "jersey": str(item.get("backNo") or det.get("num") or ""),
                    "position": pos_ko("soccer", position), "posShort": position,
                    "height": det.get("height"), "weight": det.get("weight"), "age": det.get("age"),
                    "citizenship": det.get("country") or "", "flag": flag_url(det.get("country") or ""),
                    "color": KLEAGUE_COLOR.get(team_id, ""), "altColor": "",
                    "en": det.get("en") or "",
                    "stats4": [t for t in tiles if t["v"] not in (None, "", "-")][:4],
                })
            if rows:
                cats.append({"key": code, "name": label, "rows": rows})
        if cats:
            leagues.append({"id": f"kleague.{lid}", "sport": "축구", "name": lname,
                            "season": str(year), "source": "K리그", "categories": cats})
            print(f"  {lname} 선수 순위 {len(cats)}부문", flush=True)

    # ── KBL ── (부문별 1~10위 · 공식 규정 순위)
    try:
        entry = kbl_leaders(cache)
        if not entry:
            raise ValueError("규정 순위 응답이 비었습니다")
        leagues.append(entry)
    except Exception as exc:  # noqa: BLE001
        print(f"  KBL 선수 순위(규정 순위) 실패 → 시즌리더 5명으로 대체: {exc}", flush=True)
        kbl_leaders_legacy(leagues, cache)

    # ── 유럽축구 사진 (위키백과·위키미디어) — 모든 리그를 모아 한 번에 ──
    if soccer_players:
        photos = {}
        try:
            photos = resolve_soccer_photos(list(soccer_players.values()), cache)
        except Exception as exc:  # noqa: BLE001
            print(f"  유럽축구 사진 매칭 실패: {exc}", flush=True)
        hit = 0
        for row in soccer_rows:
            entry = photos.get(row.get("id") or "") or {}
            row["photo"] = entry.get("photo") or ""
            if row["photo"]:
                hit += 1
        total = len({r.get("id") for r in soccer_rows if r.get("id")})
        got = len({r["id"] for r in soccer_rows if r.get("photo") and r.get("id")})
        print(f"  유럽축구 사진 {got}/{total}명 ({100 * got / total:.0f}%)" if total else "", flush=True)

    cache["athletes"] = athletes
    cache["teams"] = teams
    cache["profiles"] = profiles
    cache["sstats"] = sstats
    cache["kleague"] = kleague_cache
    cache["kphoto"] = kphoto
    write_json(LEADER_CACHE, cache)
    if not leagues:
        print("  선수 순위 0개 — 그대로 둡니다", flush=True)
        return
    order = {s: i for i, s in enumerate(SPORT_ORDER)}
    leagues.sort(key=lambda l: (order.get(l["sport"], 9), l["name"]))
    write_json("leaders.json", {
        "updated": now.isoformat(timespec="seconds"),
        "sports": SPORT_ORDER,
        "source": "ESPN · K리그 · KBL",
        "leagues": leagues,
    })


def is_safe(text: str) -> bool:
    if not text:
        return False
    low = text.lower()
    return not any(word in low for word in BANNED)


def _google_translate(text: str) -> str:
    """구글 번역(공개 엔드포인트). MyMemory보다 빠르고 하루 한도가 없다."""
    pieces, buf = [], ""
    for sentence in re.split(r"(?<=[.!?。])\s+", text):
        if len(buf) + len(sentence) > 900 and buf:
            pieces.append(buf)
            buf = sentence
        else:
            buf = (buf + " " + sentence).strip()
    if buf:
        pieces.append(buf)
    outs = []
    for piece in pieces:
        url = ("https://translate.googleapis.com/translate_a/single?client=gtx&sl=en&tl=ko&dt=t&q="
               + urllib.parse.quote(piece, safe=""))
        try:
            payload = get_json(url)
            joined = "".join((seg[0] or "") for seg in (payload[0] or []) if seg)
            if joined.strip():
                outs.append(joined.strip())
        except Exception as exc:  # noqa: BLE001
            print(f"    구글 번역 실패: {exc}", flush=True)
            return ""
    return " ".join(outs)


def translate(text: str) -> str:
    """영어 → 한국어. 구글 번역 우선, 실패하면 MyMemory, 둘 다 실패하면 원문."""
    if not text or not re.search(r"[A-Za-z]", text):
        return text
    if re.search(r"[가-힣]", text):
        return text
    out = _google_translate(text)
    if out and re.search(r"[가-힣]", out):
        return out
    if len(text) > 480:
        text = text[:480]
    url = ("https://api.mymemory.translated.net/get?q="
           + urllib.parse.quote(text, safe="") + "&langpair=en|ko")
    try:
        payload = get_json(url)
        out = ((payload.get("responseData") or {}).get("translatedText")) or ""
        if out and payload.get("responseStatus") == 200 and "MYMEMORY WARNING" not in out.upper():
            return html.unescape(out)
    except Exception as exc:  # noqa: BLE001
        print(f"    번역 실패: {exc}", flush=True)
    return text


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?。])\s+", text.strip())
    return [p.strip(" ,") for p in parts if len(p.strip()) > 8]


# ══ 기사 본문 청소 ══════════════════════════════════════
# 앱이 기사 원문 페이지로 나가지 않고 앱 안에서 읽는다(광고·댓글·추천기사 없이).
# 그래서 본문 문단을 여기서 깨끗하게 뽑아 두고, 제목·요약·본문만 저장한다.
NOISE = re.compile(
    r"무단 전재|재배포|저작권|ⓒ|©|구독|기사제보|카카오톡|텔레그램|▶|광고|사진=|자료사진|"
    r"오피니언|사설|All rights reserved|Sign up|Watch on ESPN|Advertisement|Read more|"
    r"관련기사|많이 본|추천기사|클릭|구독하기", re.I)


ESPN_STORY = "https://content.core.api.espn.com/v1/sports/news/"


def text_paragraphs(raw: str, limit: int = 8) -> list[str]:
    """HTML에서 읽을 만한 문단만 뽑는다(목록·내비·이메일·저작권 문구 제거)."""
    if not raw:
        return []
    body = re.sub(r"<(script|style|figure|picture|iframe|noscript|svg)[^>]*>.*?</\1>", " ", raw, flags=re.S | re.I)
    paras: list[str] = []
    for p in re.findall(r"<p[^>]*>(.*?)</p>", body, re.S | re.I):
        clean = html.unescape(re.sub(r"<[^>]+>", " ", p))
        clean = re.sub(r"\s+", " ", clean).strip()
        if len(clean) < 40 or NOISE.search(clean) or not is_safe(clean):
            continue
        if "@" in clean and len(clean) < 90:  # 기자 이메일 줄
            continue
        if clean not in paras:
            paras.append(clean)
    return paras[:limit]


def espn_body(article_id: str, limit: int = 6) -> list[str]:
    try:
        payload = get_json(f"{ESPN_STORY}{article_id}")
    except Exception:  # noqa: BLE001
        return []
    head = (payload.get("headlines") or [{}])[0]
    return text_paragraphs(head.get("story") or "", limit)


# ══ 해외 기사 요약 — 본문에서 맥락을 골라 2~4문장 ══════════════
# 2026-11-29 사용자 요청: "스포츠앱 주요소식에서 해외 기사는 너무 짧은 경향이 있어.
# 좀 더 자세하게 요약해 줄 수 있어?"
#
# ESPN 목록 API의 description은 한 줄(때로는 대진표뿐)이라 그대로 옮기면 카드가 한 줄로 끝난다.
# 그래서 기사 본문(story)에서 '누가·무슨 일·경기/기록 배경'이 담긴 문단 2~3개를 골라 리드와
# 함께 한 번에 번역하고, 번역문에서 문장 2~4개를 골라 요약으로 쓴다. 본문을 못 받으면
# 예전처럼 설명 한 줄로 안전하게 물러난다.
RICH_VERSION = 5          # item["rich"] == 이 값이면 새 형식(본문 기반 요약 + 문단)
RICH_UPGRADES = 40        # 한 번 실행에 새 형식으로 다시 만들 캐시 기사 수 상한(전 리그 1회분)
RICH_PARAS = 3            # 요약 재료로 쓸 본문 문단 수(리드 문단은 따로)
RICH_SENTENCES = 4        # 카드에 보여 줄 요약 문장 수 상한
RICH_CHARS = 520          # 카드 요약 전체 글자 수 상한

# 요약 재료로 쓰지 않는 문단 — 기록표·부상 명단·베팅·내비게이션
STORY_SKIP = re.compile(
    r"^\s*(LAST 10 GAMES|INJURIES|PITCHING PROBABLES|WHO'S PLAYING|WHO TO WATCH|RECORDS|SEASON SERIES|PROBABLE|REFEREES|TICKETS|TV:|RADIO:|ODDS|BETTING|FANTASY|EDITOR'S PICKS|RELATED|MORE:|Transfers home page|Terms of Use|Privacy Policy|ESPN BET|Download|Sign up|Subscribe)", re.I)
STORY_LABEL = re.compile(
    r"^\s*(BOTTOM LINE|TOP PERFORMERS|KEY STAT|KEY STATS|WHAT TO WATCH|BIG PICTURE|MATCHUP|PLAYOFF PICTURE|KEY PLAY|TURNING POINT|STAT SHEET|UP NEXT|WHAT'S NEXT|QUOTABLE|QUOTE|SERIES|NOTES?)\s*:\s*", re.I)
STORY_DATELINE = re.compile(r"^\s*[A-Z][A-Za-z.,'\-\s]{0,32}?\s+--\s+")
# 소식이 아니라 방송·홍보 기사
PROMO_RE = re.compile(
    r"\bhow to watch\b|\bwhere to watch\b|\bTV (schedule|coverage|channel)\b|\bstreaming\b|"
    r"\bESPN Africa\b|\bDStv\b|Disney\+|\bodds\b|\bschedule and (channels|times)\b", re.I)
STORY_KICKOFF = re.compile(
    r"^[^;]{0,40};\s*(Sun|Mon|Tues|Wednes|Thurs|Fri|Satur)day|\b\d{1,2}(:\d{2})?\s*(a\.m\.|p\.m\.|AM|PM)\b.*\b(ET|EST|EDT|PT|PST|CT|CET|GMT)\b", re.I)


def story_blocks(raw: str, limit: int = 12) -> list[str]:
    """기사 본문을 읽을 만한 문단으로 나눈다.

    ESPN story는 <p> 문단과 빈 줄로 나뉜 맨 텍스트가 섞여 있다. 예전에는 <p>만 봤는데
    대부분의 기사가 빈 줄 구분이라 본문이 통째로 비었다(그래서 해외 소식이 한 줄이었다).
    """
    if not raw:
        return []
    body = re.sub(r"<(script|style|figure|picture|iframe|noscript|svg)[^>]*>.*?</\1>", " ", raw, flags=re.S | re.I)
    body = re.sub(r"</p\s*>|<br\s*/?>", "\n\n", body, flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", "", body))
    out: list[str] = []
    for block in re.split(r"\n\s*\n+", text):
        para = re.sub(r"[ \t\xa0]+", " ", block).strip()
        para = STORY_LABEL.sub("", para)
        para = STORY_DATELINE.sub("", para).strip()
        if len(para) < 40 or NOISE.search(para) or not is_safe(para):
            continue
        if para.count("|") >= 2:        # 내비게이션·링크 목록
            continue
        if "@" in para and len(para) < 90:   # 기자 이메일 줄
            continue
        if len(para) < 90 and STORY_KICKOFF.search(para):  # '샬럿; 월요일 오후 7시' 같은 경기 머리글
            continue
        if para not in out:
            out.append(para)
        if len(out) >= limit:
            break
    return out


def espn_blocks(article_id: str, limit: int = 12) -> list[str]:
    try:
        payload = get_json(f"{ESPN_STORY}{article_id}")
    except Exception:  # noqa: BLE001
        return []
    head = (payload.get("headlines") or [{}])[0]
    return story_blocks(head.get("story") or "", limit)


def _flatten(text: str) -> str:
    return re.sub(r"[^0-9a-z가-힣]", "", (text or "").lower())


def near_same(a: str, b: str) -> bool:
    """같은 사실을 다르게 쓴 문장인지 — 8글자 묶음이 절반 넘게 겹치면 같은 말로 본다."""
    a, b = _flatten(a), _flatten(b)
    if not a or not b:
        return False
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    if short in long_ and len(short) >= 0.6 * len(long_):
        return True
    ga = {a[i:i + 8] for i in range(0, max(1, len(a) - 7), 3)}
    gb = {b[i:i + 8] for i in range(0, max(1, len(b) - 7), 3)}
    return len(ga & gb) / max(1, min(len(ga), len(gb))) > 0.55


def news_digest(desc: str, article_id: str) -> list[str]:
    """요약 재료 — 리드(설명) + 본문에서 고른 맥락 문단. 중복 문단은 버린다."""
    lead = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", desc or "")).strip()
    picked: list[str] = []
    blocks = espn_blocks(article_id)
    for para in blocks:
        if STORY_SKIP.search(para) or para.startswith(("-", "•", "*")):
            continue
        if near_same(para, lead) or any(near_same(para, p) for p in picked):
            continue
        picked.append(para)
        if len(picked) >= RICH_PARAS:
            break
    if not picked:
        # 이적 모음 기사처럼 본문이 전부 목록이면 첫 목록 한 줄이라도 쓴다
        for para in blocks:
            if STORY_SKIP.search(para):
                continue
            bullet = re.sub(r"^[-•*]\s*", "", para).strip()
            if len(bullet) > 60 and not near_same(bullet, lead):
                picked.append(bullet)
                break
    return ([lead] if len(lead) > 20 else []) + picked


# 자주 나오는 영어 이름·리그 이름 → 한국어 (번역문에 영어로 남는 것을 줄인다)
KO_GLOSS = {
    "Premier League": "프리미어리그", "LaLiga": "라리가", "La Liga": "라리가",
    "Bundesliga": "분데스리가", "Serie A": "세리에A", "Ligue 1": "리그1",
    "Champions League": "챔피언스리그", "Europa League": "유로파리그",
    "Nations League": "네이션스리그", "World Cup": "월드컵", "Super Bowl": "슈퍼볼",
    "World Series": "월드시리즈", "FA Cup": "FA컵", "Carabao Cup": "카라바오컵",
    "Eastern Conference": "동부 컨퍼런스", "Western Conference": "서부 컨퍼런스",
    "Copa America": "코파 아메리카", "Copa América": "코파 아메리카", "AFCON": "아프리카 네이션스컵",
    "Merseyside derby": "머지사이드 더비", "Merseyside": "머지사이드",
    "Emirates Stadium": "에미레이츠 스타디움", "St James' Park": "세인트 제임스 파크",
    "Wembley": "웸블리", "Bernabeu": "베르나베우", "Camp Nou": "캄프 누",
    "Oklahoma City": "오클라호마시티", "Golden State": "골든스테이트", "Los Angeles": "로스앤젤레스",
    "New York": "뉴욕", "New Orleans": "뉴올리언스", "San Antonio": "샌안토니오",
    "San Francisco": "샌프란시스코", "Kansas City": "캔자스시티", "Las Vegas": "라스베이거스",
    "Tampa Bay": "탬파베이", "Green Bay": "그린베이", "Salt Lake City": "솔트레이크시티",
    "Trail Blazers": "트레일 블레이저스", "Trailblazers": "트레일 블레이저스",
    "Brooklyn": "브루클린", "Charlotte": "샬럿", "Washington": "워싱턴", "Philadelphia": "필라델피아",
    "Houston": "휴스턴", "Milwaukee": "밀워키", "Boston": "보스턴", "Miami": "마이애미",
    "Chicago": "시카고", "Denver": "덴버", "Dallas": "댈러스", "Phoenix": "피닉스",
    "Portland": "포틀랜드", "Sacramento": "새크라멘토", "Toronto": "토론토", "Cleveland": "클리블랜드",
    "Detroit": "디트로이트", "Atlanta": "애틀랜타", "Orlando": "올랜도", "Memphis": "멤피스",
    "Minnesota": "미네소타", "Indiana": "인디애나", "Seattle": "시애틀", "Pittsburgh": "피츠버그",
    "Baltimore": "볼티모어", "Buffalo": "버펄로", "Cincinnati": "신시내티", "Jacksonville": "잭슨빌",
    "Tennessee": "테네시", "Carolina": "캐롤라이나", "Arizona": "애리조나", "Colorado": "콜로라도",
    "Manchester United": "맨체스터 유나이티드", "Man United": "맨유", "Man Utd": "맨유",
    "Manchester City": "맨체스터 시티", "Nottingham Forest": "노팅엄 포리스트",
    "Aston Villa": "애스턴 빌라", "Crystal Palace": "크리스털 팰리스", "West Ham": "웨스트햄",
    "Newcastle United": "뉴캐슬", "Newcastle": "뉴캐슬", "Tottenham": "토트넘", "Spurs": "토트넘",
    "Arsenal": "아스널", "Chelsea": "첼시", "Liverpool": "리버풀", "Everton": "에버턴",
    "Brentford": "브렌트퍼드", "Brighton": "브라이턴", "Sunderland": "선덜랜드", "Fulham": "풀럼",
    "Wolves": "울버햄프턴", "Bournemouth": "본머스", "Burnley": "번리", "Leeds": "리즈",
    "Real Madrid": "레알 마드리드", "Barcelona": "바르셀로나", "Atlético Madrid": "아틀레티코 마드리드",
    "Atletico Madrid": "아틀레티코 마드리드", "Atlético": "아틀레티코", "Atletico": "아틀레티코",
    "Deportivo Alavés": "데포르티보 알라베스", "Alavés": "알라베스", "Alaves": "알라베스",
    "Real Sociedad": "레알 소시에다드", "Athletic Club": "아틀레틱 빌바오", "Athletic Bilbao": "아틀레틱 빌바오",
    "Villarreal": "비야레알", "Valencia": "발렌시아", "Sevilla": "세비야", "Betis": "베티스",
    "Bayern Munich": "바이에른 뮌헨", "Bayern": "바이에른", "Borussia Dortmund": "도르트문트",
    "Dortmund": "도르트문트", "Leverkusen": "레버쿠젠", "RB Leipzig": "라이프치히", "Leipzig": "라이프치히",
    "Hamburger SV": "함부르크", "Hamburg": "함부르크", "Eintracht Frankfurt": "프랑크푸르트",
    "Juventus": "유벤투스", "Inter Milan": "인터 밀란", "AC Milan": "AC 밀란", "Napoli": "나폴리",
    "Lazio": "라치오", "Roma": "로마", "Atalanta": "아탈란타", "Fiorentina": "피오렌티나",
    "Bologna": "볼로냐", "Como": "코모", "Paris Saint-Germain": "파리 생제르맹", "PSG": "파리 생제르맹",
    "Marseille": "마르세유", "Monaco": "모나코", "Lyon": "리옹", "Lille": "릴",
    "Fenerbahce": "페네르바체", "Fenerbahçe": "페네르바체", "Galatasaray": "갈라타사라이",
    "Besiktas": "베식타시", "Beşiktaş": "베식타시", "Trabzonspor": "트라브존스포르",
    "Yankees": "양키스", "Mets": "메츠", "Dodgers": "다저스", "Red Sox": "레드삭스",
    "Cubs": "컵스", "Braves": "브레이브스", "Astros": "애스트로스", "Phillies": "필리스",
    "Padres": "파드리스", "Blue Jays": "블루제이스", "White Sox": "화이트삭스", "Mariners": "매리너스",
    "Orioles": "오리올스", "Guardians": "가디언스", "Brewers": "브루어스", "Pirates": "파이리츠",
    "Cardinals": "카디널스", "Twins": "트윈스", "Royals": "로열스", "Rangers": "레인저스",
    "Angels": "에인절스", "Athletics": "애슬레틱스", "Rays": "레이스", "Nationals": "내셔널스",
    "Marlins": "말린스", "Rockies": "로키스", "Diamondbacks": "다이아몬드백스", "Giants": "자이언츠",
    "Thunder": "썬더", "Nets": "네츠", "Lakers": "레이커스", "Celtics": "셀틱스",
    "Warriors": "워리어스", "Bucks": "벅스", "Knicks": "닉스", "Heat": "히트", "Bulls": "불스",
    "Spurs": "스퍼스", "Nuggets": "너기츠", "Mavericks": "매버릭스", "Rockets": "로키츠",
    "Wizards": "위저드", "Hornets": "호넷츠", "Hawks": "호크스", "Magic": "매직", "Pistons": "피스턴스",
    "Pacers": "페이서스", "Cavaliers": "캐벌리어스", "Raptors": "래프터스", "Grizzlies": "그리즐리스",
    "Pelicans": "펠리컨스", "Timberwolves": "팀버울브스", "Clippers": "클리퍼스", "Suns": "선스",
    "Trail Blazers": "트레일 블레이저스", "Jazz": "재즈",
    "Chiefs": "치프스", "Eagles": "이글스", "Cowboys": "카우보이스", "Bills": "빌스",
    "Ravens": "레이븐스", "Packers": "패커스", "Steelers": "스틸러스", "Bears": "베어스",
    "Vikings": "바이킹스", "Lions": "라이언스", "Rams": "램스", "Dolphins": "돌핀스",
    "Patriots": "패트리어츠", "Raiders": "레이더스", "Chargers": "차저스", "Broncos": "브롱코스",
    "Seahawks": "시호크스", "Saints": "세인츠", "Buccaneers": "버캐니어스", "Falcons": "팰컨스",
    "Commanders": "커맨더스", "Texans": "텍선스", "Colts": "콜츠", "Jaguars": "재규어스",
    "Titans": "타이탄스", "Browns": "브라운스", "Bengals": "벵골스", "Jets": "제츠",
}
_GLOSS_RE = re.compile(
    r"(?<![A-Za-z])(" + "|".join(re.escape(k) for k in sorted(KO_GLOSS, key=len, reverse=True)) + r")(?![A-Za-z])"
    r"(은|는|이|가|을|를|과|와|으로|로)?")


def _jong(word: str) -> int:
    """마지막 글자의 종성 번호(0=받침 없음, 8=ㄹ, -1=한글 아님)."""
    if not word:
        return -1
    ch = word[-1]
    if not ("가" <= ch <= "힣"):
        return -1
    return (ord(ch) - 0xAC00) % 28


def _particle(word: str, particle: str | None) -> str:
    """번역문에 붙은 조사를 한국어 이름의 받침에 맞춘다 (샬럿는 → 샬럿은)."""
    if not particle:
        return ""
    jong = _jong(word)
    final = jong > 0
    if particle in ("으로", "로"):
        return "로" if (not final or jong == 8) else "으로"
    table = {
        "은": "은", "는": "은", "이": "이", "가": "이",
        "을": "을", "를": "을", "과": "과", "와": "과",
    }
    no_final = {"은": "는", "는": "는", "이": "가", "가": "가",
                "을": "를", "를": "를", "과": "와", "와": "와"}
    return table[particle] if final else no_final[particle]


def polish_ko(text: str) -> str:
    """번역문 다듬기 — 영어로 남은 팀·리그 이름을 한국어로, 조사도 받침에 맞춘다."""
    def _sub(m):
        name = KO_GLOSS[m.group(1)]
        return name + _particle(name, m.group(2))

    out = _GLOSS_RE.sub(_sub, text or "")
    for wrong, right in (("아스날", "아스널"), ("베식타스", "베식타시")):
        out = out.replace(wrong, right)
    out = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", out)
    out = re.sub(r"^\s*[—–\-•*]\s*", "", out)
    out = re.sub(r"\s{2,}", " ", out).strip()
    return out


def ko_sentences(text: str) -> list[str]:
    """번역문을 문장 단위로 나누고 같은 말 반복·잘린 문장을 걸러낸다."""
    out: list[str] = []
    for para in re.split(r"\n+", text or ""):
        for sent in split_sentences(polish_ko(para)):
            if not re.search(r"[가-힣]", sent) or len(sent) < 25:
                continue
            if sent.rstrip('"').endswith("?"):   # "하지만 어떻게 진행되나요?" 같은 도입 문장
                continue
            if sent.count('"') % 2:          # 따옴표가 한쪽만 있는 잘린 문장
                continue
            if re.search(r"\[[^\]]*$", sent):  # 대괄호가 닫히지 않은 문장
                continue
            if sent.startswith(("왜냐하면", "그 이유는")):   # 앞 문장에 매달린 설명 조각
                continue
            if any(near_same(sent, o) for o in out):
                continue
            out.append(sent)
    return out


def rich_summary(sentences: list[str]) -> list[str]:
    """카드에 보일 2~4문장 — 너무 길면 문장 수와 글자 수를 함께 줄인다."""
    lines: list[str] = []
    total = 0
    for sent in sentences[:RICH_SENTENCES]:
        if lines and total + len(sent) > RICH_CHARS:
            break
        lines.append(sent)
        total += len(sent) + 1
    return lines


def rich_body(sentences: list[str], per: int = 2, limit: int = 8) -> list[str]:
    """읽기 창 본문 — 문장 두 개씩 묶어 문단으로 만든다."""
    picked = sentences[:limit]
    return [" ".join(picked[i:i + per]) for i in range(0, len(picked), per)]


SENT_END = (".", "!", "?", "。", "…", '"', "'", "”", "’", ")")


def summary_paras(lines: list[str]) -> list[str]:
    """카드에 보여 줄 요약 문단 — 번호 목록 대신 기사처럼 이어지는 1~2문단.

    2026-11-30 사용자 요청: “줄마다 번호 붙이지 말고 자연스럽게 연결된 요약버전으로 작업해
    기사 읽는 느낌 들도록”. 첫 문장은 리드로 두고, 나머지 문장은 한 문단으로 이어 붙인다.
    """
    out: list[str] = []
    for line in lines or []:
        t = space_kr_sentences(re.sub(r"\s+", " ", str(line or "")).strip())
        t = re.sub(r"^[-•*·]\s*", "", t)
        if not t:
            continue
        if not t.endswith(SENT_END):
            t += "."
        out.append(t)
    if len(out) <= 1:
        return out
    return [out[0], " ".join(out[1:])]


def rich_news(art: dict, article_id: str, league: dict) -> dict | None:
    """해외 기사 하나 → 한국어 제목·2~4문장 요약·읽기 창 본문."""
    headline = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", art.get("headline") or "")).strip()
    desc = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", art.get("description") or "")).strip()
    ko_title = polish_ko(translate(headline)).rstrip(". ")
    if not ko_title or not re.search(r"[가-힣]", ko_title):
        return None
    digest = news_digest(desc, article_id)
    sentences = ko_sentences(translate("\n\n".join(digest))) if digest else []
    if not sentences and desc:
        sentences = ko_sentences(translate(desc))   # 본문을 못 받으면 설명 한 줄로
    if not sentences:
        return None
    summary = rich_summary(sentences)
    if not summary:
        return None
    if not is_safe(ko_title) or not is_safe(" ".join(summary)):
        return None   # 아이 화면에 올리지 않는 주제는 번역 뒤에도 한 번 더 걸린다
    return {
        "id": article_id, "title": ko_title, "summary": summary, "paras": summary_paras(summary),
        "body": rich_body(sentences), "source": "ESPN",
        "time": art.get("published") or "", "sport": league["sport"],
        "label": league["name"], "lang": "en", "desc_en": desc[:400],
        "rich": RICH_VERSION if len(sentences) >= 2 else 0,
    }


# ══ 한국 스포츠 소식 (연합뉴스·동아일보·한겨레 RSS) ═════════════════
KR_FEEDS = [
    ("연합뉴스", "https://www.yna.co.kr/rss/sports.xml"),
    ("동아일보", "https://rss.donga.com/sports.xml"),
    ("한겨레", "https://www.hani.co.kr/rss/sports/"),
]
KR_LABELS = {"야구": "KBO", "축구": "K리그", "농구": "KBL", "배구": "V리그", "기타": "한국 스포츠"}
# 종목에서 빀 골프는 소식에도 올리지 않는다
KR_DROP = ["골프", "KPGA", "KLPGA", "PGA", "LPGA"]
SPORT_WORDS = {
    "야구": ["프로야구", "KBO", "한국시리즈", "야구", "타자", "타율", "홈런", "투수", "삼진", "세이브",
             "MLB", "메이저리그", "한화", "두산", "롯데", "KIA", "기아", "SSG", "키움", "LG 트윈스",
             "트윈스", "라이온즈", "타이거즈", "자이언츠", "히어로즈", "이글스", "다이노스", "위즈", "랜더스",
             "베어스", "한신", "오릭스", "소프트뱅크", "요미우리", "불펜", "타점"],
    "축구": ["축구", "K리그", "손흥민", "이강인", "김민재", "월드컵", "프리미어리그", "EPL",
             "라리가", "UEFA", "ACL", "코리아컵", "챔피언스리그", "FC", "골키퍼", "해트트릭", "북중미",
             "해외축구", "분데스리가", "세리에", "유로파", "공격수", "수비수", "미드필더", "오프사이드",
             "페널티킥", "프리킥", "코너킥", "슈팅", "득점왕", "리그1", "울산 HD", "전북 현대"],
    "농구": ["농구", "KBL", "WKBL", "NBA", "드래프트", "리바운드", "3점슛", "모비스", "LG", "SK",
             "정관장", "DB", "KT", "한국가스공사", "KCC", "소노", "삼성 썬더스", "퀵"] ,
    "배구": ["배구", "V리그", "대한항공", "현대캐피탈", "흥국생명", "GS칼텍스", "IBK", "도로공사",
             "우리카드", "KB손해보험", "OK저축은행", "세터", "리베로", "블로킹", "한국전력"],
    "기타": ["쇼트트랙", "스피드스케이팅", "피겨", "컬링", "아이스하키", "수영", "육상", "마라톤",
             "탁구", "배드민턴", "테니스", "양공", "펜싱", "유도", "태권도", "역도", "바둑",
             "당구", "핸드볼", "사이클", "e스포츠", "체조", "클라이밍", "서핑", "스쿼시", "보치아"],
}


def classify_sport(text: str) -> str:
    if "핸드볼" in text and not any(w in text for w in ("축구", "K리그", "손흥민", "월드컵")):
        return "기타"
    best, best_score = "기타", 0
    for sport, words in SPORT_WORDS.items():
        score = sum(1 for w in words if w in text)
        if score > best_score:
            best, best_score = sport, score
    return best


def cdata(s: str) -> str:
    return re.sub(r"^\s*<!\[CDATA\[|\]\]>\s*$", "", (s or "").strip())


def space_kr_sentences(text: str) -> str:
    """RSS 설명은 문장 끝 마침표 뒤 띄어쓰기가 빠진 때가 있다(‘챙겼다.BNK는’).

    완전한 문장이 한 덩어리로 붙어 있으면 카드에서 읽기 어려워서, 한글 뒤 마침표 다음에
    한글·영문이 바로 이어지는 경우만 띄어 준다(소수점 0.247, 약어 U.S. 는 건드리지 않는다).
    """
    return re.sub(r"([가-힣])\.(?=[가-힣A-Za-z\"'“‘(])", r"\1. ", text or "")


def tidy_kr(text: str) -> str:
    """연합뉴스 머리글((서울=연합뉴스) 홍길동 기자 = ) 같은 것을 다듬는다."""
    text = re.sub(r"^\s*[\(（][^\)）]{1,20}[=＝][^\)）]{1,20}[\)）]\s*", "", text)
    text = re.sub(r"^\s*[가-힣]{2,4}\s*기자\s*=\s*", "", text)
    return space_kr_sentences(text).strip()


def rss_items(url: str, limit: int = 6) -> list[dict]:
    try:
        raw = http_get(url).decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        print(f"  RSS 실패 {url[:40]}: {exc}", flush=True)
        return []
    out = []
    for block in re.findall(r"<item>(.*?)</item>", raw, re.S):
        title = cdata((re.search(r"<title>(.*?)</title>", block, re.S) or [None, ""])[1])
        link = cdata((re.search(r"<link>(.*?)</link>", block, re.S) or [None, ""])[1])
        desc = cdata((re.search(r"<description>(.*?)</description>", block, re.S) or [None, ""])[1])
        desc = html.unescape(re.sub(r"<[^>]+>", " ", desc))
        desc = re.sub(r"\s+", " ", desc).strip()
        pub = ((re.search(r"<pubDate>(.*?)</pubDate>", block, re.S) or [None, ""])[1] or "").strip()
        if not title or not link.startswith("http"):
            continue
        if "중간순위" in title or not is_safe(title) or (desc and not is_safe(desc)):
            continue
        if any(w in title for w in KR_DROP):
            continue
        if re.search(r"^\[.*(전적|순위|일정|중계|결과)\]|\(전적\)|프로배구 전적", title):
            continue
        if re.match(r"^\[(표|그래픽|포토|영상|카드|일지|속보)\]", title):
            continue
        when = ""
        try:
            from email.utils import parsedate_to_datetime
            dt = parsedate_to_datetime(pub)
            when = dt.astimezone(KST).isoformat(timespec="seconds")
        except Exception:  # noqa: BLE001
            when = ""
        out.append({"title": title, "link": link, "desc": desc, "time": when})
        if len(out) >= limit:
            break
    return out


def build_kr_news(now: datetime, cache: dict, new_cache: dict, max_body: int = 16) -> tuple[list[dict], int]:
    """한국 스포츠 기사 — 제목·요약·본문 문단을 모두 한국어로 그대로 담는다."""
    seen_titles: set[str] = set()
    buckets: dict[str, list[dict]] = {}
    used = 0
    for source, feed in KR_FEEDS:
        for it in rss_items(feed, limit=10):
            norm = re.sub(r"[^\w가-힣]", "", it["title"])[:24]
            if norm in seen_titles:
                continue
            seen_titles.add(norm)
            sport = classify_sport(it["title"] + " " + it["desc"])
            key = "kr:" + hashlib.md5(it["link"].encode()).hexdigest()[:10]
            if key in cache:
                item = cache[key]
                if any(w in (item.get("title") or "") for w in KR_DROP):
                    continue
                if not item.get("paras"):   # 문단 필드가 없던 예전 캐시는 지금 모양으로 맞춘다
                    item["paras"] = summary_paras(item.get("summary") or [])
                # 한국 기사 요약은 본문 앞 두 문장으로 맞춘다(kver 2).
                # RSS 설명은 ‘…’로 잘려 있어서 카드가 문장 중간에 끊기기 때문이다.
                if item.get("body") and item.get("kver") != 2:
                    better = split_sentences(item["body"][0])[:2]
                    if len(better) < 2 and len(item["body"]) > 1:
                        better += split_sentences(item["body"][1])[:1]
                    if better:
                        item["summary"] = better
                        item["paras"] = summary_paras(better)
                    item["kver"] = 2
                new_cache[key] = item
                buckets.setdefault(item.get("sport") or sport, []).append(item)
                continue
            body: list[str] = []
            if used < max_body:
                used += 1
                try:
                    page = http_get(it["link"], timeout=15).decode("utf-8", "replace")
                    body = text_paragraphs(page, limit=8)
                except Exception as exc:  # noqa: BLE001
                    print(f"    본문 실패 {source}: {exc}", flush=True)
            summary = [tidy_kr(s) for s in split_sentences(it["desc"])[:3]]
            summary = [s for s in summary if s]
            body = [tidy_kr(p) for p in body]
            body = [p for p in body if len(p) > 20]
            if not body:
                body = summary[:] or split_sentences(it["title"])[:1]
            if not summary:
                summary = split_sentences(body[0])[:2] if body else [it["title"]]
            # RSS 설명이 ‘…’로 잘려 있으면 기사 본문 첫 문단으로 채운다(카드가 문장 중간에 끊기지 않게)
            if body and " ".join(summary).rstrip().endswith(("…", "...")):
                better = split_sentences(body[0])[:2]
                if len(better) < 2 and len(body) > 1:
                    better += split_sentences(body[1])[:1]
                if better and len(" ".join(better)) > len(" ".join(summary)):
                    summary = better
            item = {
                "id": key, "title": it["title"], "summary": summary, "paras": summary_paras(summary),
                "body": body[:8],
                "source": source, "time": it["time"], "sport": sport,
                "label": KR_LABELS.get(sport, "한국 스포츠"), "lang": "ko", "kver": 2,
            }
            if not is_safe(item["title"] + " " + " ".join(item["body"])):
                continue
            new_cache[key] = item
            buckets.setdefault(sport, []).append(item)
    sections = []
    order = ["야구", "축구", "농구", "배구", "기타"]
    for sport in order:
        items = (buckets.get(sport) or [])[:6]
        if not items:
            continue
        sections.append({"id": f"kr.{sport}", "label": KR_LABELS.get(sport, "한국 스포츠"),
                         "sport": sport, "lang": "ko", "items": items})
    return sections, sum(len(s["items"]) for s in sections)


def build_news(now: datetime) -> None:
    cache = read_json("news_cache.json", {}) or {}
    # 예전 형식(본문 없음) 캐시는 버린다
    cache = {k: v for k, v in cache.items() if isinstance(v, dict) and "body" in v}
    new_cache = {}
    sections = []
    total = 0
    used_ids: set[str] = set()
    rich_left = RICH_UPGRADES        # 한 번에 새 형식으로 바꿀 캐시 기사 수(시간·호출 제한)
    for league in LEAGUES:
        if not budget_ok(START):
            break
        url = f"{SITE}/{league['espn']}/news?limit=6"
        try:
            payload = get_json(url)
        except Exception as exc:  # noqa: BLE001
            print(f"  {league['name']} 소식 실패: {exc}", flush=True)
            continue
        items = []
        for art in (payload.get("articles") or []):
            headline = (art.get("headline") or "").strip()
            desc = re.sub(r"<[^>]+>", " ", art.get("description") or "").strip()
            aid = str(art.get("id") or headline[:20])
            if aid in used_ids:
                continue  # 같은 기사가 두 리그 소식에 같이 올라오는 경우가 있어 한 번만
            if not headline or not is_safe(headline) or not is_safe(desc):
                continue
            if "fantasy" in headline.lower() or "betting" in headline.lower():
                continue  # 판타지·배팅 기사는 아이 화면에 올리지 않는다
            if PROMO_RE.search(headline):
                continue  # "어디서 중계하나", ESPN 홍보 같은 기사는 소식이 아니다
            if (art.get("type") or "") in ("Media", "Video", "Clip"):
                continue  # 영상 클립은 본문이 없어 요약이 한 줄로 끝난다
            if league.get("koreaOnly") and not re.search(r"\bkorea\b", f"{headline} {desc}", re.I):
                continue  # 친선경기 소식도 대한민국 이야기만 — 전 세계 A매치 기사를 다 올리지 않는다
            if items and any(near_same(headline, it.get("title") or "") for it in items):
                continue  # 같은 사건을 쓴 기사 두 편이 나란히 올라오지 않게
            if aid in cache:
                cached = dict(cache[aid])
                cached["label"] = league["name"]   # 리그 이름을 바꿔도 예전 캐시가 옛 이름을 달고 나오지 않게
                # 예전에 한 줄로 저장된 기사는 본문 기반 2~4문장으로 다시 만든다(한 번에 일부만)
                if cached.get("rich") != RICH_VERSION and rich_left > 0 and budget_ok(START, 300):
                    fresh = rich_news(art, aid, league)
                    if fresh:
                        rich_left -= 1
                        for key in ("title", "summary", "paras", "body", "desc_en", "rich"):
                            if key in fresh:
                                cached[key] = fresh[key]
                        cached["label"] = league["name"]
                        if fresh.get("rich") == RICH_VERSION:
                            cached["time"] = cached.get("time") or fresh["time"]
                items.append(cached)
                new_cache[aid] = cached
                used_ids.add(aid)
            else:
                item = rich_news(art, aid, league)
                if not item:
                    continue  # 번역이 안 되면 영어를 내보내지 않는다(다음 실행에 다시 시도)
                items.append(item)
                new_cache[aid] = item
                used_ids.add(aid)
            if len(items) >= 2:
                break
        if items:
            sections.append({"id": league["espn"], "label": league["name"],
                             "sport": league["sport"], "intl": bool(league.get("intl")),
                             "lang": "en", "items": items})
            total += len(items)
            print(f"  {league['name']}: {len(items)}건", flush=True)

    # 한국 소식은 앞에 둔다 (아이가 먼저 보는 뉴스)
    kr_sections, kr_total = ([], 0)
    try:
        kr_sections, kr_total = build_kr_news(now, cache, new_cache)
        for s in kr_sections:
            print(f"  {s['label']} (한국): {len(s['items'])}건", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"  한국 소식 실패: {exc}", flush=True)

    total += kr_total
    sections = kr_sections + sections
    if not total:
        print("  소식 0건 — 그대로 둡니다", flush=True)
        return
    write_json("news_cache.json", dict(list(new_cache.items())[:400]))
    write_json("news.json", {
        "updated": now.isoformat(timespec="seconds"),
        "total": total,
        "korean": kr_total,
        "note": "제목·요약·본문 문단만 담습니다. 광고·댓글·추천기사는 저장하지 않고, 앱 안에서만 읽습니다.",
        "source": "ESPN · 연합뉴스 · 동아일보 · 한겨레 (한국어 번역)",
        "sections": sections,
    })


def write_ko_maps() -> None:
    """앱이 ESPN을 직접 부를 때 쓰는 리그별 한국어 이름표.

    약어가 리그끼리 겹쳐서(CHI=시카고/칠레, GEN=제노아/겐츨레르비를리이) 한 장으로는
    맞출 수 없다. 수집기가 원본을 쥐고 이 파일로 내려 준다.
    """
    write_json("ko-teams.json", {
        "updated": datetime.now(KST).isoformat(timespec="seconds"),
        "byLeague": {
            "football/nfl": NFL_TEAMS_KO,
            "soccer/tur.1": TUR_TEAMS_KO,
            "soccer/ger.1": GER_TEAMS_KO,
            "soccer/esp.1": ESP_TEAMS_KO,
            "soccer/eng.1": ENG_TEAMS_KO,
            "soccer/ita.1": KO_BY_LEAGUE["soccer/ita.1"],
            "soccer/uefa.champions": UCL_TEAMS_KO,
        },
        "intl": INT_TEAMS_KO,
        "intlLeagues": sorted(INTL_KEYS),
    })


def good_cached_name(value) -> bool:
    """예전 실행이 남긴 엉터리 이름을 걸러 낸다.

    기계번역이 'LeverkusenCity in Germany', 'Hamburg\n' 같은 값을 사전에 넣어 두었다.
    한글이 없거나, 'City in' 이 섮여 있거나, 줄바꿈·양끝 공백이 있으면 버린다.
    """
    if not isinstance(value, str):
        return False
    if not re.search(r"[가-힣]", value):
        return False
    if "City in" in value or "\n" in value or value != value.strip():
        return False
    return True


START = time.time()


def main() -> int:
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:  # noqa: BLE001
        pass
    now = datetime.now(KST)
    print(f"[{now.isoformat(timespec='seconds')}] ESPN 수집 시작", flush=True)
    cached = read_json("teams-ko.json", {}) or {}
    dropped = 0
    for k, v in cached.items():
        if good_cached_name(v):
            TEAMS_KO.setdefault(k, v)
        else:
            dropped += 1
    if dropped:
        print(f"  팀 이름 사전에서 엉터리 이름 {dropped}개 제거", flush=True)
    write_json("teams-ko.json", dict(sorted(TEAMS_KO.items())))
    write_ko_maps()
    for name, fn in (("today", build_today), ("standings", build_standings), ("leaders", build_leaders), ("news", build_news)):
        try:
            fn(now)
        except Exception as exc:  # noqa: BLE001
            print(f"!! {name} 실패: {exc}", flush=True)
    # 🔍 선수 검색 인덱스 — 하루 한 번(20시간이 지나면)만 다시 만든다 (build_players.py)
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import build_players  # noqa: PLC0415
        if build_players.is_stale() and budget_ok(START, 340):
            print("  선수 인덱스 갱신…", flush=True)
            build_players.build()
    except Exception as exc:  # noqa: BLE001
        print(f"!! 선수 인덱스 실패: {exc}", flush=True)
    if DIRTY:
        write_json("teams-ko.json", dict(sorted(TEAMS_KO.items())))
        print(f"  팀 이름 {len(DIRTY)}개 번역 추가", flush=True)
    print(f"끝 ({time.time() - START:.0f}s)", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
