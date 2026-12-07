// SEEK service worker: makes the app installable (manifest + this = "Add to Home Screen" on
// iOS/Android) and shows push notifications for approval requests. It does NOT cache /api or /ws
// — those are always live. Static app-shell files are served cache-first, with a background
// refetch to pick up updates (so a republished SEEK updates within one or two loads, not never).
const CACHE = "seek-shell-v1";
const SHELL = [
  "/", "/index.html", "/css/seek.css", "/manifest.webmanifest",
  "/js/app.js", "/js/core3d.js", "/js/voice.js", "/js/render.js", "/js/push.js",
  "/vendor/three.module.min.js",
  "/icons/icon-192.png", "/icons/icon-512.png", "/icons/icon-512-maskable.png", "/icons/apple-touch-icon.png",
];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin) return;
  if (url.pathname.startsWith("/api/") || url.pathname === "/ws") return; // never intercept these
  if (!SHELL.includes(url.pathname) && url.pathname !== "/") return; // only the known shell files

  e.respondWith(
    caches.match(e.request).then((cached) => {
      const fresh = fetch(e.request).then((res) => {
        if (res.ok) caches.open(CACHE).then((c) => c.put(e.request, res.clone()));
        return res;
      }).catch(() => cached);
      return cached || fresh;
    })
  );
});

self.addEventListener("push", (e) => {
  let data = { title: "SEEK", body: "" };
  try { data = { ...data, ...e.data.json() }; } catch { /* ignore a non-JSON push */ }
  e.waitUntil(self.registration.showNotification(data.title, {
    body: data.body, tag: data.tag || "seek", icon: "/icons/icon-192.png", badge: "/icons/icon-192.png",
    data: { url: data.url || "/" },
  }));
});

self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const url = new URL(e.notification.data?.url || "/", location.origin).href;
  e.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((list) => {
      for (const c of list) if (c.url.startsWith(location.origin) && "focus" in c) return c.focus().then(() => c.navigate ? c.navigate(url) : c);
      return self.clients.openWindow(url);
    })
  );
});
