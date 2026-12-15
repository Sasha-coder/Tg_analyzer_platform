// node --test tests/test_notify_sw.cjs
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const worker = fs.readFileSync(path.join(__dirname, "../web_notifications/sw.js"), "utf8");
const revision = "a".repeat(32);
const base = "https://radar.example/#/dashboard/reminder";

function fixture() {
  const events = {};
  const notifications = [];
  const windows = [];
  const self = {
    addEventListener(type, handle) { events[type] = handle; },
    location: {origin: "https://radar.example"},
    registration: {
      async showNotification(title, options) { notifications.push({title, ...options}); }
    },
    clients: {async openWindow(url) { windows.push(url); }}
  };
  vm.runInNewContext(worker, {URL, self});
  async function send(type, fields) {
    let pending;
    events[type]({...fields, waitUntil(task) { pending = task; }});
    assert.ok(pending, "The worker must keep asynchronous work alive with waitUntil");
    await pending;
  }
  return {send, notifications, windows};
}

for (const [label, payload, expected] of [
  ["valid deadline", {id: 37, revision, text: "private"}, base + "/37/" + revision],
  ["malformed revision", {id: 5, revision: "../../"}, base],
  ["URL in place of id", {id: "https://other.example", revision}, base],
  ["negative id", {id: -1, revision}, base],
  ["invalid JSON", null, base],
  ["empty push", undefined, base],
]) {
  test("Push and click: " + label, async () => {
    const {send, notifications, windows} = fixture();
    const data = payload === undefined ? undefined : {
      json() {
        if (payload === null) throw new SyntaxError();
        return payload;
      }
    };
    await send("push", {data});
    assert.equal(notifications.length, 1);
    const notification = notifications[0];
    assert.equal(notification.title, "TG Radar");
    assert.ok(notification.body);
    assert.doesNotMatch(JSON.stringify(notification), /private/);
    let closed = false;
    notification.close = () => { closed = true; };
    await send("notificationclick", {notification});
    assert.equal(closed, true);
    assert.deepEqual(windows, [expected]);
  });
}
