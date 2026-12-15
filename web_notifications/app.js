"use strict";

const form = document.querySelector("form");
const code = document.querySelector("#code");
const guide = document.querySelector("#guide");
const manualGuide = guide.textContent;
const enable = document.querySelector("#enable");
const disconnect = document.querySelector("#disconnect");
const retry = document.querySelector("#retry");
const statusLine = document.querySelector("#status");
const install = document.querySelector("#install");
const ios = /iPhone|iPad|iPod/.test(navigator.userAgent) ||
    (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
const standalone = navigator.standalone || matchMedia("(display-mode: standalone)").matches;
const fallback = " Напоминания внутри TG Radar доступны без подключения.";
let registration, key;

function report(message, state = "") {
  statusLine.className = state;
  statusLine.textContent = message;
}

function readCode() {
  const value = location.hash.slice(1);
  if (value) history.replaceState(null, "", "/notify/");
  if (/^[0-9]{10}$/.test(value) && (!ios || standalone)) {
    code.value = value;
    guide.textContent = "Сверьте код с «Напоминалкой». Если он совпадает, нажмите кнопку и разрешите уведомления. Код действует 5 минут.";
  }
}
readCode();
window.addEventListener("hashchange", readCode);
function clearCode() {
  code.value = "";
  guide.textContent = manualGuide;
}
window.addEventListener("pagehide", clearCode);

function busy(state) {
  code.disabled = enable.disabled = disconnect.disabled = state;
}

function denied() {
  const help = ios ? "Откройте «Настройки» → «Уведомления» → TG Radar."
                   : "Проверьте разрешения сайта и настройки уведомлений браузера в системе.";
  report("Уведомления запрещены. " + help + " Затем обновите страницу." + fallback, "error");
  form.hidden = true;
  retry.hidden = false;
}

async function request(path, data) {
  const response = await fetch("/notify/" + path, {
    method: data ? "POST" : "GET",
    headers: data ? {"Content-Type": "application/json"} : {},
    body: data ? JSON.stringify(data) : undefined,
    cache: "no-store",
    redirect: "error",
    signal: AbortSignal.timeout(15000)
  });
  if (!response.ok) throw Object.assign(new Error(), {status: response.status});
  return response.json();
}

function loadKey({publicKey, origin}) {
  if (origin !== location.origin) throw new Error();
  const base64 = publicKey.replace(/-/g, "+").replace(/_/g, "/");
  const bytes = Uint8Array.from(atob(base64), c => c.charCodeAt(0));
  if (bytes.length !== 65 || bytes[0] !== 4) throw new Error();
  return bytes;
}

async function prepare() {
  if (!isSecureContext || window !== window.top) {
    report("Откройте ссылку TG Radar по HTTPS в отдельном окне браузера." + fallback, "error");
    return;
  }
  if (ios && !standalone) {
    install.hidden = false;
    report("");
    return;
  }
  if (!("serviceWorker" in navigator && "PushManager" in window && "Notification" in window)) {
    report("Браузер не поддерживает системные уведомления. Попробуйте обычный режим совместимого браузера." + fallback, "error");
    return;
  }
  try {
    const worker = await navigator.serviceWorker.register("/notify/sw.js", {scope: "/notify/", updateViaCache: "none"});
    let timer;
    try {
      registration = await Promise.race([
        navigator.serviceWorker.ready,
        new Promise((_, reject) => { timer = setTimeout(reject, 15000); })
      ]);
    } finally {
      clearTimeout(timer);
    }
    if (registration.scope !== worker.scope) throw new Error();
    const sub = await registration.pushManager.getSubscription();
    disconnect.hidden = !sub;
    if (Notification.permission === "denied") return denied();
    key = loadKey(await request("key"));
    form.hidden = false;
    report(sub ? "В браузере есть подписка. При подключении она будет связана с аккаунтом, который выдал код." : "");
  } catch {
    report("Сейчас подключить устройство не удалось. Проверьте адрес TG Radar и интернет." + fallback, "error");
    retry.hidden = false;
  }
}

form.addEventListener("submit", async event => {
  event.preventDefault();
  if (enable.disabled || !key || !/^[0-9]{10}$/.test(code.value)) return;
  busy(true);
  try {
    // Safari requires the permission prompt to follow the user's tap directly.
    const permission = Notification.permission === "granted" ? "granted" : await Notification.requestPermission();
    if (permission === "denied") return denied();
    if (permission !== "granted") {
      report("Для подключения выберите «Разрешить» в запросе браузера." + fallback);
      return;
    }
    report("Подключаем устройство…");
    const manager = registration.pushManager;
    const sub = await manager.getSubscription() ||
      await manager.subscribe({userVisibleOnly: true, applicationServerKey: key});
    disconnect.hidden = false;
    const activeKey = new Uint8Array(sub.options?.applicationServerKey);
    if (activeKey.length && !key.every((b, i) => activeKey[i] === b)) {
      report("Ключ сервера изменился. Отключите устройство и подключите его заново.", "error");
      return;
    }
    const result = await request("subscribe", {code: code.value, subscription: sub.toJSON()});
    if (!result.ok) throw new Error();
    clearCode();
    form.hidden = true;
    report("Устройство подключено. В TG Radar выберите дедлайн и включите системное напоминание.", "ok");
  } catch (error) {
    if (Notification.permission === "denied") return denied();
    if (error.status === 429) {
      report("Слишком много попыток. Подождите и запросите новый код.", "error");
    } else if ([400, 403, 422].includes(error.status)) {
      clearCode();
      report("Проверьте код или получите новый в «Напоминалке». Если ошибка повторится, проверьте поддержку уведомлений в браузере.", "error");
    } else {
      report("Подключение не подтверждено. Проверьте интернет и повторите попытку." + fallback, "error");
    }
  } finally {
    busy(false);
  }
});

disconnect.addEventListener("click", async () => {
  busy(true);
  report("Отключаем устройство…");
  try {
    const sub = await registration.pushManager.getSubscription();
    let confirmed = false;
    if (sub) {
      const {endpoint, keys} = sub.toJSON();
      // Stop delivery here even when TG Radar is temporarily unreachable.
      await sub.unsubscribe();
      if (await registration.pushManager.getSubscription()) throw new Error();
      try {
        confirmed = (await request("unsubscribe", {endpoint, auth: keys.auth})).ok;
      } catch {
        // A stale endpoint will also expire on the server when the push service rejects it.
      }
    }
    disconnect.hidden = true;
    form.hidden = !key || Notification.permission === "denied";
    clearCode();
    report(confirmed ? "Уведомления на этом устройстве отключены." :
      "Подписки в браузере нет. Сервер не подтвердил удаление устройства.");
  } catch {
    report("Браузер не подтвердил отключение. Повторите попытку или запретите уведомления в настройках сайта.", "error");
  } finally {
    busy(false);
  }
});

retry.addEventListener("click", () => location.reload());
prepare();
