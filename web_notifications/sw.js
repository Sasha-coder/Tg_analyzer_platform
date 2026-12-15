"use strict";

self.addEventListener("install", event => event.waitUntil(self.skipWaiting()));
self.addEventListener("activate", event => event.waitUntil(self.clients.claim()));

function reminderPath(data) {
  const base = "/#/dashboard/reminder";
  if (!Number.isSafeInteger(data?.id) || data.id < 1 ||
      typeof data.revision !== "string" || !/^[a-f0-9]{32}$/i.test(data.revision)) return base;
  return base + "/" + data.id + "/" + data.revision;
}

self.addEventListener("push", event => {
  let payload;
  try {
    payload = event.data?.json();
  } catch {
    // A malformed push still needs a visible, privacy-preserving notification.
  }
  const task = {id: payload?.id, revision: payload?.revision};
  event.waitUntil(self.registration.showNotification("TG Radar", {
    body: "Пора вернуться к заданию. Нажмите, чтобы открыть его.",
    icon: "/notify/icon-192.png",
    lang: "ru",
    tag: reminderPath(task),
    data: task
  }));
});

self.addEventListener("notificationclick", event => {
  event.notification.close();
  const target = new URL(reminderPath(event.notification.data), self.location.origin);
  event.waitUntil(self.clients.openWindow(target.href));
});
