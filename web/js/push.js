// Service worker registration + Web Push subscribe/unsubscribe for approval notifications.
// iOS Safari: push only works once SEEK is Added to Home Screen AND served over HTTPS (or this
// same machine's localhost) — see docs/MACHINES.md#phone-pwa. Everything here degrades quietly
// (returns false / does nothing) when the browser or context doesn't support it, so it is always
// safe to call.

export function supported() {
  return "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
}

export async function registerServiceWorker() {
  if (!("serviceWorker" in navigator)) return null;
  try {
    return await navigator.serviceWorker.register("/sw.js");
  } catch {
    return null;
  }
}

function urlBase64ToUint8Array(base64) {
  const pad = "=".repeat((4 - (base64.length % 4)) % 4);
  const raw = atob((base64 + pad).replace(/-/g, "+").replace(/_/g, "/"));
  const out = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
  return out;
}

export async function pushStatus() {
  if (!supported()) return "unsupported";
  const reg = await navigator.serviceWorker.getRegistration();
  const sub = reg && (await reg.pushManager.getSubscription());
  if (sub) return "on";
  return Notification.permission === "denied" ? "denied" : "off";
}

export async function enablePush(apiFetch) {
  if (!supported()) return { ok: false, reason: "This browser doesn't support push notifications." };
  const reg = await registerServiceWorker();
  if (!reg) return { ok: false, reason: "The service worker could not be registered (needs HTTPS or localhost)." };
  const perm = await Notification.requestPermission(); // must follow a user gesture (e.g. a click)
  if (perm !== "granted") return { ok: false, reason: "Notification permission was not granted." };
  const { key } = await apiFetch("/api/push/vapid-public-key");
  const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: urlBase64ToUint8Array(key) });
  await apiFetch("/api/push/subscribe", { method: "POST", body: { subscription: sub.toJSON() } });
  return { ok: true };
}

export async function disablePush(apiFetch) {
  const reg = await navigator.serviceWorker.getRegistration();
  const sub = reg && (await reg.pushManager.getSubscription());
  if (sub) {
    await apiFetch("/api/push/unsubscribe", { method: "POST", body: { endpoint: sub.endpoint } });
    await sub.unsubscribe();
  }
}
