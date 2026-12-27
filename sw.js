/* 오늘의 경기장 서비스 워커
   - 앱 껍데기(index.html, 아이콘, 매니페스트): 캐시 먼저 (빠른 실행)
   - data/*.json: 네트워크 먼저 (늘 새 데이터), 실패할 때만 캐시
*/
/* r4 — 🏠 2026-12-18 — 보던 탭·화면 기억(localStorage)을 sessionStorage 로 옮겨, 앱을 끝까지 닫았다 새로 열면 기본 홈 화면부터 연다 (같은 창 새로고침은 그대로). 화면 버전 그대로, 캐시만 올림 */
/* r5 — 📡 2026-12-26 — 루틴 확인(routine-check) 앱의 원격 잠금 해제 수신부: 5초 폴링(잠금 화면에서도 계속)으로 드라이브 신호(2099-12-31)의 state.ctl.cmds 에서 sports_unlock 을 읽어 새로고침 없이 잠금을 풀고, 확인 파일(2099-12-30)의 ctl 에 적용한 id 를 합쳐 적는다. 설정에 '원격 제어 주소' 칸(?exec= 자동 저장). 화면 버전 그대로, 캐시만 올림 */
/* r6 — 🔐 2026-12-26 — 잠금 화면 2단 스튜디오(work/lock-mocks/sports.html 이식): 좌 웰컴 일러스트·안내 + 우 잔디·우드 프레임 비밀번호/패턴 세그먼트 · 4점 · 3×4 스텔스 키패드 · 3×3 패턴 패드. 비번·패턴·비상 비번·수동 OFF/야간 잠금·원격 잠금 해제 그대로. TMW 글꼴 2종 추가. 화면 버전 v4.7.0 그대로, 캐시만 올림 */
/* r7 — 🔤 2026-12-26 — 화면 전체 글꼴을 조선가는고딕에서 부산단디고딕(Medium·Bold 2종)으로 교체. 잠금 화면(#nightLock)도 TMW 대신 부산단디고딕으로 통일. 프리캐시에서 ChosunSg·TMW 글꼴을 빼고 busanM·busanB 를 넣음. 화면 버전 v4.7.0 그대로, 캐시만 올림 */
/* r8 — 🔒 2026-12-27 — 원격 잠금(sports_lock) 수신부 추가: 신호의 state.ctl.cmds 에서 sports_lock 이 오면 사용 OFF(sports.appEnabled=0) + 이번 밤 해제 표시를 비워 새로고침 없이 잠금 화면을 덮는다 · sports_unlock 은 그대로 해제. 화면 버전 v4.7.0 그대로, 캐시만 올림 */
const VERSION = "sports-v4.7.0-r8";
const SHELL = [
  "./",
  "./index.html",
  "./manifest.webmanifest",
  "./app-icon-192.png",
  "./app-icon-512.png",
  "./app-icon-180.png",
  "./app-icon-maskable-192.png",
  "./assets/fonts/busanM.woff2",
  "./assets/fonts/busanB.woff2",
  "./assets/fonts/PretendardVariable.woff2",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(VERSION).then((cache) =>
      /* 한 항목(예: 2MB 글꼴)이 느리거나 실패해도 나머지 껍데기는 그대로 캐시한다.
         cache.addAll 은 하나만 실패해도 전부 버리기 때문이다. */
      Promise.allSettled(SHELL.map((u) => cache.add(u)))
    ).catch(() => undefined)
  );
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== VERSION).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  const isData = url.pathname.includes("/data/");
  if (isData) {
    event.respondWith(
      fetch(req)
        .then((res) => {
          const copy = res.clone();
          caches.open(VERSION).then((c) => c.put(req, copy)).catch(() => undefined);
          return res;
        })
        .catch(() => caches.match(req))
    );
    return;
  }

  if (req.mode === "navigate") {
    event.respondWith(
      fetch(req).catch(() => caches.match("./index.html").then((r) => r || caches.match("./")))
    );
    return;
  }

  event.respondWith(
    caches.match(req).then(
      (hit) =>
        hit ||
        fetch(req).then((res) => {
          const copy = res.clone();
          caches.open(VERSION).then((c) => c.put(req, copy)).catch(() => undefined);
          return res;
        })
    )
  );
});
