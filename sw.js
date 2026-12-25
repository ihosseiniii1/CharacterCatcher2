/* Catch Panel service worker: the panel itself opens without a network. Pictures and lists live in the
   browser's IndexedDB (see panel.html); API, picture and full-view (/view/) requests are never touched here. */
const SHELL = 'cp-shell-v7', FONTS = 'cp-fonts-v1';
const ASSETS = ['/', '/market.js', '/manifest.webmanifest', '/icon.svg'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(SHELL).then(c => c.addAll(ASSETS)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', e => {
  e.waitUntil(caches.keys()
    .then(keys => Promise.all(keys.filter(k => k !== SHELL && k !== FONTS).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener('fetch', e => {
  const r = e.request;
  if (r.method !== 'GET') return;
  const u = new URL(r.url);
  if (u.origin === location.origin) {
    if (u.pathname.startsWith('/api/') || u.pathname.startsWith('/img/') || u.pathname.startsWith('/view/') || u.pathname.startsWith('/viewer')) return;
    if (r.mode === 'navigate' || ASSETS.includes(u.pathname)) e.respondWith(netFirst(r));
    return;
  }
  if (u.hostname === 'fonts.googleapis.com' || u.hostname === 'fonts.gstatic.com') e.respondWith(stale(r));
});

/* The newest panel when the server answers well (4 s at most). When the server is unreachable or its
   proxy answers 5xx (503 while the app is stopped), the saved copy is shown instead of an error page. */
async function netFirst(r) {
  const cache = await caches.open(SHELL), nav = r.mode === 'navigate', key = nav ? '/' : r;
  let bad = null;
  try {
    const res = await Promise.race([fetch(r), new Promise((_, no) => setTimeout(no, 4000))]);
    if (res && res.ok) { cache.put(key, res.clone()); return res; }
    if (res && res.status < 500) return res;
    bad = res;
  } catch (x) { /* no network */ }
  const saved = await cache.match(key);
  if (saved) return saved;
  if (bad) return bad;
  if (!nav) return Response.error();
  return new Response('<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">' +
    '<body dir="rtl" style="font-family:sans-serif;text-align:center;padding:48px 16px"><h2>آفلاین</h2>' +
    '<p>سرور در دسترس نیست و هنوز نسخه‌ای از پنل در این مرورگر ذخیره نشده.<br>یک بار با اتصال برقرار پنل را باز کن.</p></body>',
    { status: 200, headers: { 'Content-Type': 'text/html; charset=utf-8' } });
}

async function stale(r) {
  const cache = await caches.open(FONTS), hit = await cache.match(r);
  const fresh = fetch(r).then(res => { if (res.ok || res.type === 'opaque') cache.put(r, res.clone()); return res; })
    .catch(() => hit || Response.error());
  return hit || fresh;
}
