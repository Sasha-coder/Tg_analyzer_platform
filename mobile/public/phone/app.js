"use strict";

const element = id => document.getElementById(id);
const form = document.querySelector("form");
const field = element("code");
const statusLine = element("status");
const initialTitle = element("title").textContent;
const initialIntro = element("intro").textContent;
const ios = /iPhone|iPad|iPod/.test(navigator.userAgent) ||
  (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
const installed = navigator.standalone || matchMedia("(display-mode: standalone)").matches;
const encoder = new TextEncoder();
const digest = value => crypto.subtle.digest("SHA-256", encoder.encode(value));
const normalize = value => value.toUpperCase().replace(/[-\s]/g, "").replace(/O/g, "0").replace(/[IL]/g, "1");
const valid = value => /^[0-9A-HJKMNP-TV-Z]{16}$/.test(value);
let registration;

// The QR carries the code only in its fragment. Never send or persist the code.
const fragment = normalize(location.hash.slice(1));
if (location.hash) history.replaceState(null, "", location.pathname);
if (valid(fragment)) field.value = fragment.match(/.{4}/g).join(" ");

function report(text, type = "") {
  statusLine.className = type;
  statusLine.textContent = text;
}

function busy(state) {
  for (const control of document.querySelectorAll("button, input")) control.disabled = state;
}

function update(hasSubscription, editing) {
  form.hidden = !editing;
  element("disconnect").hidden = !hasSubscription;
  element("reconnect").hidden = !hasSubscription || editing;
  element("title").textContent = editing ? initialTitle : "Уведомления на телефоне";
  element("intro").textContent = editing ? initialIntro :
    "В «Дедлайнах» на ноутбуке выберите «Напомнить мне» и отметьте «Уведомить на подключённых устройствах».";
}

function showEvent(kind) {
  field.value = "";
  update(true, false);
  if (kind === "test") {
    report("Пробное уведомление пришло. Телефон подключён.", "ok");
  } else {
    element("title").textContent = "Пора вернуться к заданию";
    element("intro").textContent = "Откройте «Напоминалку» на ноутбуке, чтобы посмотреть задание и исходный пост.";
    report("");
  }
}

async function request(action, payload) {
  const result = await fetch("/api/pair/" + action, {
    method: "POST", cache: "no-store", credentials: "omit", redirect: "error",
    headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload),
    signal: AbortSignal.timeout(12000)
  });
  if (!result.ok) throw new Error(String(result.status));
  return result.json();
}

async function seal(code, id, sub) {
  const key = await crypto.subtle.importKey("raw", await digest("key:" + code), "AES-GCM", false, ["encrypt"]);
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const plain = encoder.encode(JSON.stringify(sub.toJSON()));
  const encrypted = await crypto.subtle.encrypt({name: "AES-GCM", iv, additionalData: encoder.encode(id)}, key, plain);
  return btoa(String.fromCharCode(...iv, ...new Uint8Array(encrypted)))
    .replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

async function prepare() {
  if (window.self !== window.top) return report("Откройте страницу в отдельном окне браузера.", "error");
  if (ios && !installed) {
    element("install").hidden = false;
    return report("");
  }
  if (!window.isSecureContext || !navigator.serviceWorker || !window.PushManager || !window.Notification) {
    return report(ios ? "Обновите iOS или iPadOS до версии 16.4 или новее и откройте TG Radar с экрана «Домой»." :
      "Откройте ссылку в обычной вкладке Chrome на Android. Встроенный браузер мессенджера может не поддерживать уведомления.", "error");
  }
  if (Notification.permission === "denied") {
    element("retry").hidden = false;
    return report(ios ? "В настройках iPhone или iPad откройте «Уведомления» → TG Radar и разрешите уведомления." :
      "Разрешите уведомления для этого сайта в настройках браузера и проверьте разрешение для самого браузера.", "error");
  }
  try {
    // The demo registers a root worker. Only this registration uses the laptop's VAPID key.
    registration = await navigator.serviceWorker.register("/phone/sw.js", {scope: "/phone/", updateViaCache: "none"});
    if (registration.scope !== location.origin + "/phone/") throw new Error();
    if (!registration.active) {
      const worker = registration.installing || registration.waiting;
      await new Promise((resolve, reject) => {
        const timer = setTimeout(reject, 15000);
        const check = () => {
          if (worker.state !== "activated" && worker.state !== "redundant") return;
          clearTimeout(timer);
          worker.removeEventListener("statechange", check);
          if (worker.state === "activated") resolve();
          else reject();
        };
        worker.addEventListener("statechange", check);
        check();
      });
    }
    const sub = await registration.pushManager.getSubscription();
    const kind = new URLSearchParams(location.search).get("notice");
    if (kind) history.replaceState(null, "", location.pathname);
    if (sub && (kind === "test" || kind === "reminder")) return showEvent(kind);
    update(!!sub, !sub || !!field.value);
    report(sub && !field.value ? "Браузер подписан. Статус подключения проверьте на ноутбуке." : "");
    navigator.serviceWorker.addEventListener("message", event => {
      if (event.source?.scriptURL === location.origin + "/phone/sw.js" && event.data?.kind === "test") showEvent("test");
    });
  } catch {
    element("retry").hidden = false;
    report("Не удалось запустить уведомления. Проверьте интернет и откройте страницу в обычном режиме браузера.", "error");
  }
}

form.addEventListener("submit", async event => {
  event.preventDefault();
  const code = normalize(field.value);
  if (!valid(code)) return report("Введите все 16 знаков кода с ноутбука латинскими буквами и цифрами.", "error");
  busy(true);
  report("Подключаем телефон…");
  try {
    // Request permission in the tap handler, before any network round trip.
    if (Notification.permission !== "granted" && await Notification.requestPermission() !== "granted") {
      throw new Error("permission");
    }
    const hash = new Uint8Array(await digest("id:" + code));
    const id = Array.from(hash, b => b.toString(16).padStart(2, "0")).join("");
    const {publicKey} = await request("lookup", {id});
    const key = Uint8Array.from(atob(publicKey.replace(/-/g, "+").replace(/_/g, "/")), c => c.charCodeAt(0));
    const manager = registration.pushManager;
    let sub = await manager.getSubscription();
    if (sub) {
      element("disconnect").hidden = false;
      const previous = sub.options?.applicationServerKey;
      if (!previous || previous.byteLength !== key.length || !new Uint8Array(previous).every((b, i) => b === key[i])) {
        throw new Error("different");
      }
    } else {
      sub = await manager.subscribe({userVisibleOnly: true, applicationServerKey: key});
      element("disconnect").hidden = false;
    }
    await request("finish", {id, box: await seal(code, id, sub)});
    field.value = "";
    update(true, false);
    report("Код принят. Оставьте TG Radar на ноутбуке открытым до подтверждения. Ждите пробный баннер.", "ok");
  } catch (error) {
    const messages = {
      "404": "Код не найден или истёк. Проверьте код или запросите новый на ноутбуке.",
      "409": "Код уже использован. Запросите новый код на ноутбуке.",
      "429": "Слишком много подключений. Повторите через несколько минут.",
      different: "В телефоне осталась подписка от другого сервера. Сначала отключите её кнопкой ниже.",
      permission: "Разрешите уведомления в настройках телефона и браузера, затем повторите попытку."
    };
    report(messages[error.message] || (error.name === "NotAllowedError" ? messages.permission :
      "Не удалось подключиться. Проверьте интернет и разрешения браузера. Попробуйте ещё раз с новым кодом."), "error");
  } finally { busy(false); }
});

element("disconnect").addEventListener("click", async () => {
  busy(true);
  try {
    const manager = registration.pushManager;
    const sub = await manager.getSubscription();
    if (sub) await sub.unsubscribe();
    if (await manager.getSubscription()) throw new Error();
    update(false, true);
    field.value = "";
    report("Уведомления от ноутбука на этом телефоне отключены.", "ok");
  } catch {
    report("Браузер не подтвердил отключение. Проверьте интернет или отключите уведомления в настройках телефона.", "error");
  } finally { busy(false); }
});

element("reconnect").addEventListener("click", () => { update(true, true); report(""); field.focus(); });
element("retry").addEventListener("click", () => location.reload());
prepare();
