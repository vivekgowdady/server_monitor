/* InfraPulse service worker: installable app, offline page, push notifications.
 *
 * Caching is deliberately small: monitoring data must never be shown stale,
 * so /api is never cached. Pages load from the network first; only when the
 * network is down is the last copy of the app shell used (its API calls then
 * fail and say so). Hashed build files (/assets/…) never change, so they're
 * cached as they're fetched.
 */
const VERSION = "ip-v1";
const SHELL = ["/", "/manifest.webmanifest", "/icon-192.png", "/favicon.png"];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(VERSION).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== VERSION).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  const url = new URL(req.url);
  if (req.method !== "GET" || url.origin !== self.location.origin || url.pathname.startsWith("/api/")
      || url.pathname.startsWith("/diagram-editor/")) return;   // a page of its own: never the offline copy of the app

  if (req.mode === "navigate") {
    // Network first; the cached shell only when offline. The SPA routes everything through "/".
    event.respondWith(
      fetch(req).then((res) => {
        if (res.ok) { const copy = res.clone(); caches.open(VERSION).then((c) => c.put("/", copy)); }
        return res;
      }).catch(() => caches.match("/")),
    );
    return;
  }
  if (url.pathname.startsWith("/assets/")) {
    event.respondWith(
      caches.match(req).then((hit) => hit || fetch(req).then((res) => {
        if (res.ok) { const copy = res.clone(); caches.open(VERSION).then((c) => c.put(req, copy)); }
        return res;
      })),
    );
  }
});

self.addEventListener("push", (event) => {
  let d = {};
  try { d = event.data ? event.data.json() : {}; } catch (e) { d = { body: event.data ? event.data.text() : "" }; }
  const title = d.title || "InfraPulse";
  event.waitUntil(self.registration.showNotification(title, {
    body: d.body || "",
    icon: "/icon-192.png",
    badge: "/favicon.png",
    tag: d.tag || undefined,
    renotify: !!d.tag,
    data: { url: d.url || "/incidents" },
  }));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const target = new URL((event.notification.data && event.notification.data.url) || "/", self.location.origin).href;
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((wins) => {
      const open = wins.find((w) => w.url.startsWith(self.location.origin));
      if (open) { open.navigate(target); return open.focus(); }
      return self.clients.openWindow(target);
    }),
  );
});
