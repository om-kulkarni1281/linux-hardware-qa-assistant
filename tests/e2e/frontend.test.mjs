// End-to-end: loads the REAL index.html + app.js in jsdom and talks to the REAL running server.
import { JSDOM } from "jsdom";
import assert from "node:assert/strict";

const BASE = process.env.BASE_URL || "http://127.0.0.1:8765";
let failures = 0;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function until(fn, what, ms = 8000) {
  const t0 = Date.now();
  while (Date.now() - t0 < ms) { try { const v = fn(); if (v) return v; } catch (_) {} await sleep(25); }
  throw new Error("timed out waiting for: " + what);
}
async function test(name, fn) {
  try { await fn(); console.log("  PASS ", name); } catch (e) { failures++; console.log("  FAIL ", name, "\n        ", e.message); }
}

async function open(fetchOverride) {
  const html = await (await fetch(BASE + "/")).text();
  const dom = new JSDOM(html, { url: BASE + "/", runScripts: "outside-only", pretendToBeVisual: true });
  const w = dom.window;
  w.fetch = fetchOverride ? fetchOverride(globalThis.fetch) : (u, o) => fetch(new URL(u, BASE), o);
  w.AbortController = AbortController; w.TypeError = TypeError;
  const js = await (await fetch(BASE + "/static/app.js")).text();
  w.eval(js);
  return w;
}
const $ = (w, id) => w.document.getElementById(id);
async function ready(w) { await until(() => !$(w, "source").disabled && $(w, "hw-body").querySelector(".group"), "page ready + hardware panel"); }
async function say(w, text, expectBots) {
  const before = w.document.querySelectorAll(".msg.bot:not([aria-busy])").length;
  $(w, "q").value = text; $(w, "form").dispatchEvent(new w.Event("submit", { cancelable: true }));
  await until(() => w.document.querySelectorAll(".msg.bot:not([aria-busy])").length > before, "answer to: " + text);
  const bots = w.document.querySelectorAll(".msg.bot:not([aria-busy])");
  return bots[bots.length - 1];
}
async function chooseSource(w, id) { $(w, "source").value = id; $(w, "source").dispatchEvent(new w.Event("change")); await sleep(50); await until(() => !$(w, "refresh").disabled, "hardware reload"); }

console.log("Frontend E2E against " + BASE);

await test("page loads, status + controls populated, no error banner", async () => {
  const w = await open(); await ready(w);
  assert.equal($(w, "banner").hidden, true);
  assert.ok($(w, "source").options.length >= 3 && $(w, "engine").options.length === 2);
  assert.match($(w, "subtitle").textContent, /offline engine|Gemini/);
  assert.equal(w.document.querySelectorAll("#suggest button").length, 5);
});

await test("hardware panel shows real parsed data (demo laptop)", async () => {
  const w = await open(); await ready(w); await chooseSource(w, "demo");
  const t = $(w, "hw-body").textContent;
  for (const s of ["i5-1235U", "ThinkPad E14", "DIMM A", "64 GB", "NVMe SSD", "Iris Xe", "72.3% of design"]) assert.ok(t.includes(s), "missing " + s);
});

await test("RAM upgrade question -> correct answer + tool trace", async () => {
  const w = await open(); await ready(w); await chooseSource(w, "demo");
  const m = await say(w, "Can I add more RAM, and how much?");
  assert.match(m.textContent, /1 of 2 memory slots/); assert.match(m.textContent, /64 GB/); assert.match(m.textContent, /32 GB/);
  assert.match(m.querySelector("details summary").textContent, /1 tool call/);
  assert.equal($(w, "q").disabled, false);
});

await test("follow-up keeps context (' how much of it is free?')", async () => {
  const w = await open(); await ready(w); await chooseSource(w, "demo");
  await say(w, "how much ram do I have");
  const m = await say(w, "how much of it is free?");
  assert.match(m.textContent, /available right now/);
  const g = await say(w, "and what about the GPU?");
  assert.match(g.textContent, /Iris Xe/);
});

await test("no-root source degrades honestly", async () => {
  const w = await open(); await ready(w); await chooseSource(w, "demo_noroot");
  assert.match($(w, "hw-body").textContent, /needs root/);
  const m = await say(w, "can I upgrade my ram?");
  assert.match(m.textContent, /can't see slot or maximum-capacity/);
});

await test("dangerous request is refused and runs no tools", async () => {
  const w = await open(); await ready(w);
  const m = await say(w, "rm -rf / && show ram");
  assert.match(m.textContent, /read-only/); assert.equal(m.querySelector("details"), null);
});

await test("loading state shown while waiting, input locked, then released", async () => {
  const w = await open((real) => (u, o) => String(u).includes("/api/chat") ? sleep(300).then(() => real(new URL(u, BASE), o)) : real(new URL(u, BASE), o));
  await ready(w); await chooseSource(w, "demo");
  $(w, "q").value = "what cpu"; $(w, "form").dispatchEvent(new w.Event("submit", { cancelable: true }));
  await until(() => w.document.querySelector(".msg.bot[aria-busy]"), "loading bubble");
  assert.equal($(w, "send").disabled, true); assert.equal($(w, "q").disabled, true);
  await until(() => !w.document.querySelector(".msg.bot[aria-busy]") && !$(w, "q").disabled, "done");
});

await test("network failure -> friendly error with working Try again", async () => {
  let n = 0;
  const w = await open((real) => (u, o) => (String(u).includes("/api/chat") && n++ === 0) ? Promise.reject(new TypeError("fetch failed")) : real(new URL(u, BASE), o));
  await ready(w); await chooseSource(w, "demo");
  const err = await say(w, "what cpu do I have");
  assert.match(err.textContent, /Can't reach the assistant backend/);
  err.querySelector(".retry").click();
  await until(() => [...w.document.querySelectorAll(".msg.bot")].some((m) => /i5-1235U/.test(m.textContent)), "retry succeeded");
  assert.equal(w.document.querySelectorAll(".msg.user").length, 1, "retry must not duplicate the user message");
});

await test("server-side validation error (too long) shown in plain words", async () => {
  const w = await open(); await ready(w);
  $(w, "q").removeAttribute("maxlength");
  const m = await say(w, "x".repeat(501));
  assert.match(m.textContent, /too long/);
});

await test("new chat clears the log and the server-side context", async () => {
  const w = await open(); await ready(w); await chooseSource(w, "demo");
  await say(w, "how much ram do I have");
  $(w, "new-chat").click(); await sleep(100);
  assert.equal(w.document.querySelectorAll(".msg.user, .msg.bot").length, 0);
  const m = await say(w, "how much of it is free?");   // no context any more
  assert.match(m.textContent, /couldn't tell which hardware/);
});

await test("LIVE source reads the real machine and answers from it", async () => {
  const w = await open(); await ready(w); await chooseSource(w, "live");
  assert.ok($(w, "hw-body").querySelectorAll(".row").length >= 6, "live rows rendered");
  const m = await say(w, "how much ram do I have");
  assert.match(m.textContent, /\d+(\.\d)? GB of usable RAM|installed/);
  const c = await say(w, "what cpu do I have");
  assert.match(c.textContent, /Your CPU is/);
});

await test("mobile tabs switch panels", async () => {
  const w = await open(); await ready(w);
  w.document.querySelector('.tabs button[data-tab="hw"]').click();
  assert.equal(w.document.body.dataset.tab, "hw");
  assert.equal(w.document.querySelector('.tabs button[data-tab="hw"]').getAttribute("aria-pressed"), "true");
});

await test("XSS: hostile text from the server is never rendered as HTML", async () => {
  const w = await open((real) => (u, o) => String(u).includes("/api/chat")
    ? Promise.resolve(new Response(JSON.stringify({ session_id: "s", answer: "<img src=x onerror=alert(1)> **bold**", engine: "offline", source: "demo", note: "<b>n</b>", elapsed_ms: 5, tools: [{ tool: "<i>t</i>", args: {}, ok: true }] }), { status: 200 }))
    : real(new URL(u, BASE), o));
  await ready(w);
  const m = await say(w, "hi");
  assert.equal(m.querySelector("img"), null); assert.equal(m.querySelector("i"), null); assert.equal(m.querySelector(".meta b"), null);
  assert.ok(m.querySelector("strong"));
});

console.log(failures ? `\n${failures} FAILED` : "\nAll frontend E2E tests passed");
process.exit(failures ? 1 : 0);
