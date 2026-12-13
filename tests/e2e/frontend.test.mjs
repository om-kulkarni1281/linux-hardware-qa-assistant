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
async function ready(w) { await until(() => !$(w, "source").disabled && $(w, "hw-body").querySelector(".card"), "page ready + hardware panel"); }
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
  assert.ok($(w, "source").options.length === 2 && $(w, "engine").options.length === 3);
  assert.equal($(w, "engine").value, "auto");
  assert.equal($(w, "engine").options[0].textContent, "AI Assistant (Automatic)");
  assert.equal($(w, "engine").options[1].textContent, "Local LLM (Ollama)");
  assert.equal($(w, "engine").options[2].textContent, "Offline Mode");
  assert.ok(![...$(w, "source").options].some((o) => o.value === "demo_noroot"));
  assert.equal(w.document.querySelectorAll("#suggest button").length, 5);
});

await test("hardware panel shows real parsed data (demo laptop)", async () => {
  const w = await open(); await ready(w); await chooseSource(w, "demo");
  const t = $(w, "hw-body").textContent;
  for (const s of ["i5-1235U", "ThinkPad E14", "DIMM A", "64 GB", "NVMe SSD", "Iris Xe", "72.3% of design"]) assert.ok(t.includes(s), "missing " + s);
});

await test("RAM upgrade question -> correct answer without tool trace clutter", async () => {
  const w = await open(); await ready(w); await chooseSource(w, "demo");
  const m = await say(w, "Can I add more RAM, and how much?");
  assert.match(m.textContent, /1 of 2 memory slots/); assert.match(m.textContent, /64 GB/); assert.match(m.textContent, /32 GB/);
  assert.equal(m.querySelector("details"), null);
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


const key = (w, type, init) => new w.KeyboardEvent("keydown", { bubbles: true, cancelable: true, ...init });

await test("empty state shown first, hidden after a message, restored by New chat", async () => {
  const w = await open(); await ready(w); await chooseSource(w, "demo");
  assert.equal($(w, "empty").hidden, false);
  await say(w, "what cpu do I have");
  assert.equal($(w, "empty").hidden, true);
  $(w, "new-chat").click(); await sleep(60);
  assert.equal($(w, "empty").hidden, false);
});

await test("Enter sends; Shift+Enter does not; textarea clears", async () => {
  const w = await open(); await ready(w); await chooseSource(w, "demo");
  const q = $(w, "q"); q.value = "what cpu do I have";
  q.dispatchEvent(key(w, "keydown", { key: "Enter", shiftKey: true }));
  await sleep(100); assert.equal(w.document.querySelectorAll(".msg.user").length, 0, "shift+enter must not send");
  const ev = key(w, "keydown", { key: "Enter" }); q.dispatchEvent(ev);
  assert.equal(ev.defaultPrevented, true);
  await until(() => w.document.querySelector(".msg.bot:not([aria-busy])"), "answer");
  assert.equal(q.value, "");
});

await test("ArrowUp / ArrowDown walk through question history", async () => {
  const w = await open(); await ready(w); await chooseSource(w, "demo");
  await say(w, "what cpu do I have"); await say(w, "how much ram do I have");
  const q = $(w, "q"); q.value = ""; q.dispatchEvent(key(w, "keydown", { key: "ArrowUp" }));
  assert.equal(q.value, "how much ram do I have");
  q.setSelectionRange(0, 0); q.dispatchEvent(key(w, "keydown", { key: "ArrowUp" }));
  assert.equal(q.value, "what cpu do I have");
  q.setSelectionRange(q.value.length, q.value.length); q.dispatchEvent(key(w, "keydown", { key: "ArrowDown" }));
  assert.equal(q.value, "how much ram do I have");
});

await test("theme button switches light -> dark -> light and is remembered", async () => {
  const w = await open(); await ready(w);
  assert.equal(w.document.documentElement.dataset.theme, "light");
  $(w, "theme").click(); assert.equal(w.document.documentElement.dataset.theme, "dark");
  assert.equal(w.localStorage.getItem("hwa-theme"), "dark");
  assert.match($(w, "theme").getAttribute("aria-label"), /dark/);
  $(w, "theme").click(); assert.equal(w.document.documentElement.dataset.theme, "light");
  assert.equal(w.localStorage.getItem("hwa-theme"), "light");
  const w2 = await open(); // fresh page, different jsdom storage: falls back to light without errors
  await ready(w2); assert.equal(w2.document.documentElement.dataset.theme, "light");
});

await test("usage meters reflect real numbers (memory 35%, battery 78%)", async () => {
  const w = await open(); await ready(w); await chooseSource(w, "demo");
  const meters = [...w.document.querySelectorAll('#hw-body [role="meter"]')].map((m) => m.getAttribute("aria-valuenow"));
  assert.deepEqual(meters, ["35", "78"]);
});

await test("section 'Ask' button sends the matching question", async () => {
  const w = await open(); await ready(w); await chooseSource(w, "demo");
  const btn = [...w.document.querySelectorAll(".ask")].find((b) => /memory/i.test(b.getAttribute("aria-label")));
  btn.click();
  await until(() => [...w.document.querySelectorAll(".msg.bot")].some((m) => /64 GB/.test(m.textContent)), "RAM answer from the Ask button");
  assert.equal(w.document.body.dataset.tab, "chat");
});

await test("Copy icon button copies the answer text and shows copied state", async () => {
  const w = await open(); await ready(w); await chooseSource(w, "demo");
  let copied = null; Object.defineProperty(w.navigator, "clipboard", { value: { writeText: async (t) => { copied = t; } }, configurable: true });
  const m = await say(w, "what cpu do I have");
  const b = m.querySelector(".meta .copy-btn");
  assert.ok(b.querySelector("svg"));
  b.click(); await sleep(30);
  assert.match(copied, /i5-1235U/);
  assert.equal(b.classList.contains("copied"), true);
  assert.equal(b.getAttribute("aria-label"), "Copied");
});

await test("engine selector switches to offline mode cleanly", async () => {
  const w = await open(); await ready(w);
  $(w, "engine").value = "offline"; $(w, "engine").dispatchEvent(new w.Event("change")); await sleep(30);
  assert.equal($(w, "engine").value, "offline");
  const m = await say(w, "what cpu do I have");
  assert.match(m.textContent, /i5-1235U/);
});

await test("browser going offline shows a banner; coming back clears it", async () => {
  const w = await open(); await ready(w);
  w.dispatchEvent(new w.Event("offline")); assert.equal($(w, "banner").hidden, false); assert.match($(w, "banner").textContent, /offline/i);
  w.dispatchEvent(new w.Event("online")); assert.equal($(w, "banner").hidden, true);
});

await test("expired session is announced, not hidden", async () => {
  const w = await open((real) => (u, o) => String(u).includes("/api/chat")
    ? Promise.resolve(new Response(JSON.stringify({ session_id: "n", answer: "ok", engine: "offline", source: "demo", note: null, elapsed_ms: 1, tools: [], session_expired: true }), { status: 200 }))
    : real(new URL(u, BASE), o));
  await ready(w); await say(w, "hi");
  assert.ok([...w.document.querySelectorAll(".msg.sys")].some((m) => /expired/.test(m.textContent)));
});

await test("hardware panel failure shows message + working 'Try again'", async () => {
  let n = 0;
  const w = await open((real) => (u, o) => (String(u).includes("/api/hardware") && n++ === 0) ? Promise.reject(new TypeError("down")) : real(new URL(u, BASE), o));
  await until(() => /Can't reach/.test($(w, "hw-body").textContent), "hw error");
  [...$(w, "hw-body").querySelectorAll("button")].find((b) => /Try again/.test(b.textContent)).click();
  await until(() => $(w, "hw-body").querySelector(".card"), "hw recovered");
});

await test("safety-filter answers refuse unsafe commands cleanly", async () => {
  const w = await open(); await ready(w);
  const m = await say(w, "sudo rm -rf /");
  assert.match(m.textContent, /read-only/);
  assert.equal(m.querySelector("details"), null);
});

await test("settings controls are locked while a request is running", async () => {
  const w = await open((real) => (u, o) => String(u).includes("/api/chat") ? sleep(250).then(() => real(new URL(u, BASE), o)) : real(new URL(u, BASE), o));
  await ready(w); await chooseSource(w, "demo");
  $(w, "q").value = "what cpu"; $(w, "form").dispatchEvent(new w.Event("submit", { cancelable: true }));
  await until(() => w.document.querySelector(".msg.bot[aria-busy]"), "loading");
  for (const id of ["source", "engine", "new-chat"]) assert.equal($(w, id).disabled, true, id);
  assert.ok([...w.document.querySelectorAll(".ask")].every((b) => b.disabled));
  await until(() => !$(w, "q").disabled, "released");
});

await test("source badge reflects SAMPLE DATA vs LIVE HOST and Copy Specs button appears", async () => {
  const w = await open(); await ready(w); await chooseSource(w, "demo");
  assert.equal($(w, "hw-badge").hidden, false);
  assert.match($(w, "hw-badge").textContent, /SAMPLE DATA|HOSTED DEMO/);
  assert.equal($(w, "export-hw"), null);
  assert.equal($(w, "copy-hw").hidden, false);
});

await test("Copy Specs copies readable summary and handles clipboard failure", async () => {
  const w = await open(); await ready(w); await chooseSource(w, "demo");
  let copied = null;
  Object.defineProperty(w.navigator, "clipboard", { value: { writeText: async (t) => { copied = t; } }, configurable: true });
  $(w, "copy-hw").click(); await sleep(30);
  assert.match(copied, /Hardware Assistant Report \(SAMPLE DATA/);
  assert.match(copied, /\[PROCESSOR\]/); assert.match(copied, /\[MEMORY\]/); assert.match(copied, /\[STORAGE\]/);
  assert.equal($(w, "hw-action-msg").textContent, "Specs copied");

  Object.defineProperty(w.navigator, "clipboard", { value: { writeText: async () => { throw new Error("denied"); } }, configurable: true });
  $(w, "copy-hw").click(); await sleep(30);
  assert.equal($(w, "hw-action-msg").textContent, "Copy failed");
});

await test("Read hardware button smooth-scrolls to chat and focuses input on success, not on failure", async () => {
  const w = await open(); await ready(w);
  let scrolled = null;
  $(w, "chat").scrollIntoView = (opts) => { scrolled = opts; };
  w.document.body.dataset.tab = "hw";
  $(w, "refresh").click();
  await until(() => !$(w, "refresh").disabled, "refresh done");
  assert.equal(w.document.body.dataset.tab, "chat");
  assert.equal(scrolled && scrolled.behavior, "smooth");
  assert.equal(w.document.activeElement, $(w, "q"));

  let failNext = true;
  const w2 = await open((real) => (u, o) => (String(u).includes("/api/hardware") && String(u).includes("fresh=true") && failNext)
    ? Promise.reject(new TypeError("down")) : real(new URL(u, BASE), o));
  await ready(w2);
  let scrolled2 = null;
  $(w2, "chat").scrollIntoView = (opts) => { scrolled2 = opts; };
  $(w2, "refresh").click();
  await until(() => /Can't reach/.test($(w2, "hw-body").textContent), "refresh failed");
  assert.equal(scrolled2, null);
});

console.log(failures ? `\n${failures} FAILED` : "\nAll frontend E2E tests passed");
process.exit(failures ? 1 : 0);
