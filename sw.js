/* 오늘의 경기장 서비스 워커
   - 앱 껍데기(index.html, 아이콘, 매니페스트): 캐시 먼저 (빠른 실행)
   - data/*.json: 네트워크 먼저 (늘 새 데이터), 실패할 때만 캐시
*/
/* r4 — 🏠 2026-12-18 — 보던 탭·화면 기억(localStorage)을 sessionStorage 로 옮겨, 앱을 끝까지 닫았다 새로 열면 기본 홈 화면부터 연다 (같은 창 새로고침은 그대로). 화면 버전 그대로, 캐시만 올림 */
/* r5 — 📡 2026-12-26 — 루틴 확인(routine-check) 앱의 원격 잠금 해제 수신부: 5초 폴링(잠금 화면에서도 계속)으로 드라이브 신호(2099-12-31)의 state.ctl.cmds 에서 sports_unlock 을 읽어 새로고침 없이 잠금을 풀고, 확인 파일(2099-12-30)의 ctl 에 적용한 id 를 합쳐 적는다. 설정에 '원격 제어 주소' 칸(?exec= 자동 저장). 화면 버전 그대로, 캐시만 올림 */
const VERSION = "sports-v4.7.0-r5";
const SHELL = [
  "./",
  "./index.html",
  "./manifest.webmanifest",
  "./app-icon-192.png",
  "./app-icon-512.png",
  "./app-icon-180.png",
  "./app-icon-maskable-192.png",
  "./assets/fonts/ChosunSg.woff",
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
