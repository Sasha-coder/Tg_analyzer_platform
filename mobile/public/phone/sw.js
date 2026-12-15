"use strict";

self.addEventListener("install", event => event.waitUntil(self.skipWaiting()));
self.addEventListener("activate", event => event.waitUntil(self.clients.claim()));

self.addEventListener("push", event => {
  let payload;
  try { payload = event.data?.json(); } catch { /* Still display a generic alert. */ }
  const test = payload?.kind === "test";
  const revision = /^[0-9a-f]{32}$/i.test(payload?.revision) ? payload.revision : undefined;
  event.waitUntil((async () => {
    await self.registration.showNotification("TG Radar", {
      body: test ? "Телефон подключён. Сюда будут приходить напоминания о дедлайнах." :
        "Пора вернуться к заданию. Подробности в «Напоминалке» на ноутбуке.",
      lang: "ru", icon: "/phone/icon-192.png", tag: test ? "phone-test" : revision,
      data: {kind: test ? "test" : "reminder"}
    });
    if (test) {
      for (const page of await self.clients.matchAll({type: "window"})) page.postMessage({kind: "test"});
    }
  })());
});

self.addEventListener("notificationclick", event => {
  event.notification.close();
  const kind = event.notification.data?.kind === "test" ? "test" : "reminder";
  const target = new URL("/phone/?notice=" + kind, self.location.origin);
  event.waitUntil(self.clients.openWindow(target.href));
});
