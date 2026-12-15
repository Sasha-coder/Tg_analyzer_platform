// Optional browser smoke test. Install Playwright and its Chromium, or set
// RADAR_BROWSER to a compatible executable. No push provider is contacted.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");

const crypto = require("node:crypto");
const hash = text => crypto.createHash("sha256").update(text).digest();
const phoneCode = "0123456789ABCDEF";
const types = {js: "application/javascript", css: "text/css", html: "text/html",
               png: "image/png", webmanifest: "application/manifest+json"};

function localSite(posts) {
  return http.createServer((req, res) => {
    const folder = path.join(__dirname, req.url.startsWith("/phone/") ?
      "../mobile/public/phone" : "../web_notifications");
    const file = req.url.split("/").pop() || "index.html";
    const origin = "http://" + req.headers.host;
    res.setHeader("Cache-Control", "no-store");
    res.setHeader("Referrer-Policy", "no-referrer");
    res.setHeader("X-Content-Type-Options", "nosniff");
    res.setHeader("Content-Security-Policy",
      "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'");
    if (file === "key") {
      return res.end(JSON.stringify({publicKey: Buffer.alloc(65, 4).toString("base64url"), origin}));
    }
    if (["subscribe", "unsubscribe", "lookup", "finish"].includes(file)) {
      let body = "";
      req.on("data", chunk => { body += chunk; });
      req.on("end", () => {
        if (req.headers.origin !== origin || req.headers["content-type"] !== "application/json" ||
            !req.headers["content-length"]) res.statusCode = 400;
        const data = JSON.parse(body);
        posts.push([file, data]);
        if (file === "lookup" || file === "finish") {
          if (data.id !== hash("id:" + phoneCode).toString("hex")) res.statusCode = 404;
          return res.end(JSON.stringify(file === "lookup" ?
            {publicKey: Buffer.alloc(65, 4).toString("base64url")} : {ok: true}));
        }
        if (data.code === "0000000000") res.statusCode = 403;
        res.end(JSON.stringify({ok: res.statusCode === 200}));
      });
      return;
    }
    if (!/^[\w-]+\.(js|css|html|png|webmanifest)$/.test(file) || !fs.existsSync(path.join(folder, file))) {
      res.statusCode = 404;
      return res.end();
    }
    res.setHeader("Content-Type", types[file.split(".").pop()]);
    res.end(fs.readFileSync(path.join(folder, file)));
  });
}

function simulate(mode) {
  const sub = {
    toJSON: () => ({endpoint: "dummy", keys: {auth: "test"}}),
    unsubscribe: async () => { current = null; return true; }
  };
  let current = mode === "existing" ? sub : null;
  Object.defineProperty(navigator, "standalone", {value: mode === "ios-installed"});
  Object.defineProperty(window, "Notification", {value: {
    permission: mode === "denied" ? "denied" : "default",
    requestPermission: async () => {
      window.gesture = navigator.userActivation.isActive;
      return "granted";
    }
  }});
  Object.defineProperty(PushManager.prototype, "getSubscription", {value: async () => current});
  Object.defineProperty(PushManager.prototype, "subscribe", {value: async () => { current = sub; return sub; }});
  if (mode === "unsupported") delete window.PushManager;
}

test("Device pairing page", async t => {
  let playwright;
  try {
    playwright = require("playwright");
  } catch (error) {
    if (error.code !== "MODULE_NOT_FOUND") throw error;
    return t.skip("Install Playwright to run the browser checks");
  }
  const browser = await playwright.chromium.launch({
    executablePath: process.env.RADAR_BROWSER || playwright.chromium.executablePath(),
    args: ["--disable-background-networking", "--disable-sync", "--disable-extensions",
           "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"]
  });
  t.after(() => browser.close());
  const posts = [];
  const server = localSite(posts);
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  t.after(() => server.close());
  const url = "http://127.0.0.1:" + server.address().port + "/notify/";
  for (const mode of ["small", "iphone", "ios-installed", "existing", "invalid", "denied", "unsupported", "desktop"]) {
    await t.test(mode, async subtest => {
      posts.length = 0;
      const ios = mode === "iphone" || mode === "ios-installed";
      const viewport = {width: mode === "small" ? 320 : mode === "desktop" ? 1440 : 390,
                        height: mode === "small" ? 568 : 900};
      const page = await browser.newPage({...(ios ? playwright.devices["iPhone 13"] : {}), viewport});
      subtest.after(() => page.close());
      page.setDefaultTimeout(5000);
      const failures = [];
      page.on("pageerror", e => failures.push(e.message));
      await page.addInitScript(simulate, mode);
      const code = mode === "invalid" ? "0000000000" : "0123456789";
      await page.goto(url + "#" + code);
      await page.waitForFunction(() => !document.querySelector("#status").textContent.includes("Проверяем"));
      assert.equal(page.url(), url);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
      assert.equal(await page.isVisible("#install"), mode === "iphone");
      if (["iphone", "denied", "unsupported"].includes(mode)) {
        assert.equal(await page.isVisible("form"), false);
        assert.equal(posts.length, 0);
      } else {
        assert.equal(await page.evaluate(async () => (await navigator.serviceWorker.ready).scope), url);
        assert.equal(await page.isVisible("#disconnect"), mode === "existing");
        await page.locator("#enable").click();
        await page.waitForSelector(mode === "invalid" ? "#status.error" : "#status.ok");
        assert.equal(await page.evaluate(() => window.gesture), true);
        assert.deepEqual(posts[0], ["subscribe", {code, subscription: {endpoint: "dummy", keys: {auth: "test"}}}]);
        assert.equal(await page.locator("#code").inputValue(), "");
        assert.equal(await page.isVisible("form"), mode === "invalid");
        await page.locator("#disconnect").click();
        await page.waitForSelector("#disconnect", {state: "hidden"});
        assert.deepEqual(posts[1], ["unsubscribe", {endpoint: "dummy", auth: "test"}]);
      }
      assert.deepEqual(failures, []);
    });
  }

  const phone = new URL("/phone/", url).href;
  for (const mode of ["iphone", "ios-installed", "android", "expired"]) {
    await t.test("Laptop to phone / " + mode, async subtest => {
      posts.length = 0;
      const apple = mode === "iphone" || mode === "ios-installed";
      const page = await browser.newPage({...playwright.devices[apple ? "iPhone 13" : "Pixel 7"],
                                          viewport: {width: 320, height: 568}});
      subtest.after(() => page.close());
      page.setDefaultTimeout(5000);
      await page.addInitScript(simulate, mode);
      await page.goto(phone + (mode === "android" ? "#" + phoneCode : ""));
      await page.waitForFunction(() => !document.querySelector("#status").textContent.includes("Проверяем"));
      assert.equal(page.url(), phone);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
      assert.equal(await page.isVisible("#install"), mode === "iphone");
      assert.deepEqual(posts, []);
      if (mode === "iphone") return;
      assert.equal(await page.evaluate(async () => (await navigator.serviceWorker.ready).scope), phone);
      if (mode !== "android") {
        await page.fill("#code", mode === "expired" ? "Z".repeat(16) : "0123-4567-89ab-cdef");
      }
      await page.locator("#enable").click();
      await page.waitForSelector(mode === "expired" ? "#status.error" : "#status.ok");
      assert.equal(await page.evaluate(() => window.gesture), true);
      if (mode === "expired") {
        assert.equal(posts.length, 1);
        assert.equal(await page.isVisible("form"), true);
        return;
      }
      assert.equal(await page.locator("#code").inputValue(), "");
      assert.deepEqual(posts.map(([action]) => action), ["lookup", "finish"]);
      assert.doesNotMatch(JSON.stringify(posts), /0123456789ABCDEF|dummy/);
      const {id, box} = posts[1][1];
      assert.equal(id, hash("id:" + phoneCode).toString("hex"));
      const bytes = Buffer.from(box, "base64url");
      const aes = crypto.createDecipheriv("aes-256-gcm", hash("key:" + phoneCode), bytes.subarray(0, 12));
      aes.setAAD(Buffer.from(id));
      aes.setAuthTag(bytes.subarray(-16));
      const data = Buffer.concat([aes.update(bytes.subarray(12, -16)), aes.final()]);
      assert.deepEqual(JSON.parse(data.toString()), {endpoint: "dummy", keys: {auth: "test"}});
      await page.locator("#disconnect").click();
      await page.waitForSelector("#disconnect", {state: "hidden"});
      assert.equal(await page.isVisible("form"), true);
    });
  }
});
