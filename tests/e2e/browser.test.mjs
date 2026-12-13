// Real-browser tests (headless Chrome via puppeteer-core) against the REAL running server.
// Catches what jsdom cannot: CSP violations, console errors, fonts, true layout and keyboard behaviour.
import assert from "node:assert/strict";
import fs from "node:fs";
import puppeteer from "puppeteer-core";

const BASE = process.env.BASE_URL || "http://127.0.0.1:8765";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function launch() {
  const candidates = [process.env.CHROME_PATH, "/usr/bin/google-chrome", "/usr/bin/google-chrome-stable", "/usr/bin/chromium", "/usr/bin/chromium-browser",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"].filter(Boolean);
  const found = candidates.find((p) => fs.existsSync(p));
  const base = ["--no-sandbox", "--disable-dev-shm-usage"];
  if (found) return puppeteer.launch({ executablePath: found, args: base, headless: true });
  try {
    const { default: chromium } = await import("@sparticuz/chromium");
    return await puppeteer.launch({ executablePath: await chromium.executablePath(), args: chromium.args, headless: "shell" });
  } catch (_) { return null; }
}

const browser = await launch();
if (!browser) { console.log("Real-browser tests SKIPPED: no Chrome/Chromium found (set CHROME_PATH to enable)."); process.exit(0); }

let failures = 0;
async function test(name, fn) {
  try { await fn(); console.log("  PASS ", name); } catch (e) { failures++; console.log("  FAIL ", name, "\n        ", String(e.message).split("\n")[0]); }
}
async function page({ w = 1440, h = 900, scheme = "light", source = "demo" } = {}) {
  const p = await browser.newPage();
  p.problems = [];
  p.on("console", (m) => { if (["error", "warning"].includes(m.type())) p.problems.push(`console ${m.type()}: ${m.text()}`); });
  p.on("pageerror", (e) => p.problems.push("pageerror: " + e.message));
  p.on("requestfailed", (r) => p.problems.push("request failed: " + r.url()));
  await p.evaluateOnNewDocument(() => {
    window.__csp = [];
    document.addEventListener("securitypolicyviolation", (e) => window.__csp.push(`${e.violatedDirective} ${e.blockedURI || e.sample || ""}`));
  });
  await p.setViewport({ width: w, height: h });
  await p.emulateMediaFeatures([{ name: "prefers-color-scheme", value: scheme }]);
  await p.goto(BASE, { waitUntil: "networkidle0" });
  if (source) { await p.waitForSelector("#source:not([disabled])"); await p.select("#source", source); }
  await p.waitForSelector("#hw-body .card");
  await p.waitForFunction(() => !document.getElementById("refresh").disabled);
  return p;
}
async function ask(p, text) {
  const n = await p.$$eval(".msg.bot:not([aria-busy])", (x) => x.length);
  await p.type("#q", text); await p.keyboard.press("Enter");
  await p.waitForFunction((k) => document.querySelectorAll(".msg.bot:not([aria-busy])").length > k, { timeout: 8000 }, n);
  return p.$$eval(".msg.bot:not([aria-busy])", (x) => x[x.length - 1].textContent);
}

console.log("Real-browser tests against " + BASE);

await test("page loads with no console errors, failed requests or CSP violations", async () => {
  const p = await page(); await ask(p, "what cpu do I have");
  assert.equal(JSON.stringify(p.problems), "[]"); assert.equal(JSON.stringify(await p.evaluate(() => window.__csp)), "[]"); await p.close();
});

await test("self-hosted fonts load and are applied (sans body, italic serif accent)", async () => {
  const p = await page();
  const loaded = await p.evaluate(async () => { await document.fonts.ready; return [...document.fonts].filter((f) => f.status === "loaded").map((f) => f.family); });
  assert.ok(loaded.includes("Instrument Sans") && loaded.includes("Instrument Serif"), "loaded: " + loaded);
  const em = await p.$eval("h1 em", (e) => { const s = getComputedStyle(e); return [s.fontFamily, s.fontStyle]; });
  assert.match(em[0], /Instrument Serif/); assert.equal(em[1], "italic");
  assert.match(await p.$eval("body", (e) => getComputedStyle(e).fontFamily), /Instrument Sans/); await p.close();
});

await test("usage meters render their real width under the CSP (memory 35%, battery 78%)", async () => {
  const p = await page();
  const w = await p.$$eval('[role="meter"]', (ms) => ms.map((m) => Math.round(100 * m.firstElementChild.getBoundingClientRect().width / m.getBoundingClientRect().width)));
  assert.deepEqual(w, [35, 78]); await p.close();
});

for (const width of [1440, 1024, 768, 390, 320]) {
  await test(`layout at ${width}px: no horizontal scroll, nothing spills past the page margins`, async () => {
    const p = await page({ w: width, h: 900 });
    await ask(p, "can I add more ram?");
    const r = await p.evaluate(() => {
      const vw = document.documentElement.clientWidth, out = [];
      for (const sel of [".hero-copy", ".hero-controls", ".field", ".engine-row", ".workspace", ".convo", ".source", ".composer", "h1"]) {
        const el = document.querySelector(sel); if (!el || !el.offsetParent) continue;
        const b = el.getBoundingClientRect(); if (b.left < 8 - 0.5 || b.right > vw - 8 + 0.5) out.push(`${sel}: ${Math.round(b.left)}..${Math.round(b.right)} of ${vw}`);
      }
      return { overflow: document.documentElement.scrollWidth - vw, out };
    });
    assert.equal(r.overflow, 0, "horizontal scroll"); assert.deepEqual(r.out, []); await p.close();
  });
}

await test("end to end in a real browser: Enter sends, answer renders, follow-up keeps context", async () => {
  const p = await page();
  const a = await ask(p, "how much ram do I have"); assert.match(a, /16 GB/);
  const b = await ask(p, "how much of it is free?"); assert.match(b, /available right now/);
  assert.equal(await p.$eval("#empty", (e) => e.hidden), true); await p.close();
});

await test("source dropdown flips between live and sample laptop and reloads readings", async () => {
  const p = await page({ source: "live" });
  await p.select("#source", "demo");
  await p.waitForFunction(() => /Sample ThinkPad/.test(document.getElementById("hw-label").textContent));
  assert.match(await p.$eval("#hw-badge", (e) => e.textContent), /SAMPLE DATA/); await p.close();
});

await test("live source reads this machine in a real browser and answers from it", async () => {
  const p = await page({ source: "live" });
  assert.ok((await p.$$eval("#hw-body .row", (r) => r.length)) >= 6);
  assert.match(await ask(p, "what cpu do I have"), /Your CPU is/); await p.close();
});

await test("theme toggle switches light -> dark -> light and really changes colours", async () => {
  const p = await page({ scheme: "light" });
  const bg = () => p.$eval("body", (e) => getComputedStyle(e).backgroundColor);
  const light = await bg(); await p.click("#theme");
  assert.equal(await p.evaluate(() => document.documentElement.dataset.theme), "dark");
  assert.notEqual(await bg(), light);
  await p.click("#theme");
  assert.equal(await p.evaluate(() => document.documentElement.dataset.theme), "light");
  await p.close();
});

await test("keyboard: '/' focuses the question box without typing; the skip link is first in tab order", async () => {
  const p = await page();
  await p.evaluate(() => document.activeElement.blur());
  await p.keyboard.press("/");
  assert.equal(await p.evaluate(() => document.activeElement.id), "q");
  assert.equal(await p.$eval("#q", (e) => e.value), "", "the '/' must not be typed into the box");
  assert.equal(await p.evaluate(() => document.querySelector("a,button,select,textarea,input,[tabindex]").className), "skip");
  await p.close();
});

await test("phone: one panel at a time, tabs switch, composer stays usable", async () => {
  const p = await page({ w: 390, h: 844 });
  const disp = (s) => p.$eval(s, (e) => getComputedStyle(e).display);
  assert.equal(await disp("#hw"), "none"); assert.notEqual(await disp("#chat"), "none");
  await p.click('.tabs button[data-tab="hw"]'); assert.notEqual(await disp("#hw"), "none"); assert.equal(await disp("#chat"), "none");
  await p.click('.tabs button[data-tab="chat"]'); assert.match(await ask(p, "is my ssd nvme?"), /NVMe/); await p.close();
});

await test("dark scheme: text keeps readable contrast on the conversation card", async () => {
  const p = await page({ scheme: "dark" }); await ask(p, "what cpu do I have");
  const ratio = await p.evaluate(() => {
    const lum = (c) => { const [r, g, b] = c.match(/\d+(\.\d+)?/g).slice(0, 3).map(Number).map((v) => { v /= 255; return v <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; }); return .2126 * r + .7152 * g + .0722 * b; };
    const el = document.querySelector(".msg.bot .body"), fg = lum(getComputedStyle(el).color), bg = lum(getComputedStyle(el).backgroundColor);
    return (Math.max(fg, bg) + .05) / (Math.min(fg, bg) + .05);
  });
  assert.ok(ratio >= 4.5, "contrast " + ratio.toFixed(2)); await p.close();
});

await browser.close();
console.log(failures ? `\n${failures} FAILED` : "\nAll real-browser tests passed");
process.exit(failures ? 1 : 0);
