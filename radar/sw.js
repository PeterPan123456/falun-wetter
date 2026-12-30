// Hält die Seite selbst offline bereit; die Daten verwaltet die Seite in localStorage
const C = "radar1", U = "./";
oninstall = e => { skipWaiting(); e.waitUntil(caches.open(C).then(c => c.add(U))) };
onactivate = e => e.waitUntil(clients.claim());
onfetch = e => {
  if (e.request.mode != "navigate") return;
  const neu = fetch(U, { cache: "no-cache" }).then(async r => { if (r.ok) { const k = r.clone(); await (await caches.open(C)).put(U, k) } return r });
  e.waitUntil(neu.catch(() => {}));
  e.respondWith(caches.match(U).then(r => r || neu));
};
