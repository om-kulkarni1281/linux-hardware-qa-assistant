"use strict";
/* Hardware Assistant front end. Plain JS, no dependencies, no external requests.
   All text from the server or from hardware is inserted with textContent (never innerHTML). */
(() => {
  const $ = (id) => document.getElementById(id);
  const state = { sessionId: null, busy: false, status: null, source: null, engine: "auto" };
  const SUGGESTIONS = ["Can I add more RAM, and how much?", "Is my SSD NVMe?", "What CPU do I have?", "And what about the GPU?", "How healthy is my battery?"];

  function el(tag, props, ...kids) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (k === "class") n.className = v; else if (k === "text") n.textContent = v; else n.setAttribute(k, v);
    }
    for (const kid of kids.flat()) if (kid != null) n.append(kid);
    return n;
  }

  async function api(path, opts = {}, timeoutMs = 70000) {
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), timeoutMs);
    try {
      const res = await fetch(path, {
        ...opts, signal: ctl.signal,
        headers: opts.body ? { "Content-Type": "application/json" } : undefined,
      });
      let data = null;
      try { data = await res.json(); } catch (_) { /* non-JSON error page */ }
      if (!res.ok) throw new Error((data && data.error) || `The server answered with an error (${res.status}).`);
      return data;
    } catch (e) {
      if (e.name === "AbortError") throw new Error("The request took too long. Please try again.");
      if (e instanceof TypeError) throw new Error("Can't reach the assistant backend. Is it still running?");
      throw e;
    } finally { clearTimeout(timer); }
  }

  /* ---------- banner ---------- */
  function banner(msg, retryFn) {
    const b = $("banner");
    b.replaceChildren(el("span", { text: msg }));
    if (retryFn) { const r = el("button", { type: "button", text: "Retry" }); r.onclick = retryFn; b.append(r); }
    b.hidden = false;
  }
  const clearBanner = () => { $("banner").hidden = true; };

  /* ---------- chat rendering ---------- */
  function renderText(target, text) {
    for (const para of String(text).split(/\n+/)) {
      const p = el("p");
      para.split(/(\*\*[^*]+\*\*)/).forEach((part) => {
        if (/^\*\*[^*]+\*\*$/.test(part)) p.append(el("strong", { text: part.slice(2, -2) })); else if (part) p.append(part);
      });
      target.append(p);
    }
  }
  function scrollDown() { const l = $("log"); l.scrollTop = l.scrollHeight; }
  function addUser(text) { const m = el("div", { class: "msg user", text }); $("log").append(m); scrollDown(); return m; }
  function addSystem(text) { $("log").append(el("div", { class: "msg sys", text })); scrollDown(); }
  function addLoading() {
    const m = el("div", { class: "msg bot", "aria-busy": "true" }, el("div", { class: "body" },
      el("span", { class: "dots", "aria-hidden": "true" }, el("i"), el("i"), el("i")), el("span", { class: "muted small", text: " Checking the hardware data…" })));
    $("log").append(m); scrollDown(); return m;
  }
  function botMessage(data) {
    const body = el("div", { class: "body" }); renderText(body, data.answer);
    const m = el("div", { class: "msg bot" }, body);
    const bits = [`${data.engine} engine`, `${(data.elapsed_ms / 1000).toFixed(1)}s`];
    const meta = el("div", { class: "meta" }, bits.join(" · "));
    if (data.note) meta.append(el("div", { class: "warn", text: data.note }));
    m.append(meta);
    if (data.tools && data.tools.length) {
      const d = el("details", { class: "tools" }, el("summary", { text: `${data.tools.length} tool call${data.tools.length > 1 ? "s" : ""}` }));
      data.tools.forEach((t) => d.append(el("code", { text: `${t.tool}(${Object.keys(t.args || {}).length ? JSON.stringify(t.args) : ""}) → ${t.ok ? "ok" : "failed: " + t.error}${t.cached ? " (cached)" : ""}` })));
      m.append(d);
    }
    return m;
  }
  function errorMessage(text, retry) {
    const m = el("div", { class: "msg bot err" }, el("div", { class: "body", text }));
    const r = el("button", { type: "button", class: "retry", text: "Try again" });
    r.onclick = () => { m.remove(); retry(); };
    m.append(r);
    return m;
  }

  function setBusy(b) {
    state.busy = b;
    for (const id of ["q", "send", "source", "engine", "new-chat"]) $(id).disabled = b;
    document.querySelectorAll("#suggest button").forEach((x) => (x.disabled = b));
  }

  async function ask(text, isRetry = false) {
    if (state.busy) return;
    if (!isRetry) addUser(text);
    const loading = addLoading();
    setBusy(true);
    try {
      const data = await api("/api/chat", {
        method: "POST",
        body: JSON.stringify({ message: text, session_id: state.sessionId, source: state.source, engine: state.engine }),
      });
      state.sessionId = data.session_id;
      loading.replaceWith(botMessage(data));
      if (data.session_expired) addSystem("Your earlier conversation expired, so this question started a new one.");
      clearBanner();
      updateSubtitle(data.engine);
    } catch (e) {
      loading.replaceWith(errorMessage(e.message, () => ask(text, true)));
    } finally {
      setBusy(false); $("q").focus(); scrollDown();
    }
  }

  /* ---------- hardware panel ---------- */
  const val = (v) => (v === null || v === undefined || v === "" ? null : String(v));
  const SECTIONS = [
    ["System", "get_system_info", (d) => [["Model", [d.machine.vendor, d.machine.model].filter(Boolean).join(" ")], ["BIOS", d.machine.bios_version], ["OS", d.os.name], ["Kernel", d.os.kernel]]],
    ["Processor", "get_cpu_info", (d) => [["Model", d.model], ["Cores / threads", `${d.physical_cores ?? "?"} / ${d.logical_cpus ?? "?"}`], ["Max clock", d.max_mhz ? `${(d.max_mhz / 1000).toFixed(1)} GHz` : null], ["Virtual machine", d.hypervisor]]],
    ["Memory", "get_memory_info", (d) => {
      const rows = [["Usable", d.usage && d.usage.total_human], ["In use", d.usage && d.usage.used_human], ["Available", d.usage && d.usage.available_human]];
      if (d.physical) {
        rows.push(["Slots used", `${d.physical.populated_slots} of ${d.physical.total_slots}`]);
        d.physical.modules.forEach((m) => rows.push([m.slot || "Module", [m.size_human, m.type, m.speed].filter(Boolean).join(" ")]));
        if (d.upgrade && d.upgrade.board_max_human) rows.push(["Board maximum", d.upgrade.board_max_human]);
      } else rows.push(["Slots / maximum", d.slot_and_capacity_data]);
      return rows;
    }],
    ["Storage", "get_storage_info", (d) => d.disks.map((x) => [x.name, `${x.model || "unknown"}, ${x.size_human}, ${x.kind}`])],
    ["Graphics", "get_gpu_info", (d) => {
      const rows = d.gpus.map((g) => ["GPU", `${g.vendor} ${g.device}`]);
      if (Array.isArray(d.nvidia)) d.nvidia.forEach((n) => rows.push(["NVIDIA", `${n.name}, ${n.vram}`]));
      return rows.length ? rows : [["GPU", "none reported"]];
    }],
    ["Network", "get_network_hardware", (d) => d.adapters.map((a) => [a.type.replace(" controller", ""), `${a.vendor} ${a.device}`])],
    ["Battery", "get_battery_info", (d) => d.battery_present
      ? d.batteries.flatMap((b) => [["Charge", b.charge_percent != null ? `${b.charge_percent}% (${b.status})` : b.status], ["Health", b.health_percent_of_design_capacity != null ? `${b.health_percent_of_design_capacity}% of design` : null], ["Cycles", b.cycle_count]])
      : [["Battery", "not present"]]],
  ];

  function renderHardware(payload) {
    const body = $("hw-body"); body.replaceChildren();
    for (const [title, tool, rowsFn] of SECTIONS) {
      const r = payload.tools[tool]; const g = el("div", { class: "group" }, el("h3", { text: title }));
      let rows;
      if (!r || !r.ok) rows = [["Unavailable", `${(r && r.error) || "no data"}${r && r.hint ? ` (${r.hint})` : ""}`, true]];
      else { try { rows = rowsFn(r.data); } catch (_) { rows = [["Unavailable", "unexpected data format", true]]; } }
      rows.map(([k, v, bad]) => [k, val(v), bad]).filter(([, v]) => v !== null).forEach(([k, v, bad]) =>
        g.append(el("div", { class: "row" + (bad ? " bad" : "") }, el("span", { class: "k", text: k }), el("span", { class: "lead" }), el("span", { class: "v", text: v }))));
      body.append(g);
    }
    $("hw-title").textContent = payload.label;
    $("hw-time").textContent = `Read at ${new Date(payload.generated_at * 1000).toLocaleTimeString()}`;
  }

  async function loadHardware(fresh = false) {
    const btn = $("refresh"); btn.disabled = true;
    if (fresh) $("hw-time").textContent = "Reading hardware…";
    try {
      renderHardware(await api(`/api/hardware?source=${encodeURIComponent(state.source)}${fresh ? "&fresh=true" : ""}`));
    } catch (e) {
      $("hw-body").replaceChildren(el("p", { class: "muted", text: e.message }));
      $("hw-time").textContent = "";
    } finally { btn.disabled = false; }
  }

  /* ---------- setup & controls ---------- */
  function updateSubtitle(engineUsed) {
    const s = state.status; if (!s) return;
    const src = s.sources.find((x) => x.id === state.source);
    const eng = engineUsed || (state.engine === "offline" || !s.gemini_configured ? "offline" : "gemini");
    $("subtitle").textContent = `${src ? src.label : ""} · ${eng === "gemini" ? `Gemini (${s.model})` : "offline engine"}`;
  }

  function newChat(announce = true) {
    if (state.sessionId) api("/api/reset", { method: "POST", body: JSON.stringify({ session_id: state.sessionId }) }).catch(() => {});
    state.sessionId = null; $("log").replaceChildren();
    if (announce) addSystem("New conversation. Ask about this machine's hardware.");
    $("q").focus();
  }

  async function init() {
    setBusy(true);
    try {
      const s = await api("/api/status", {}, 10000); state.status = s; clearBanner();
      const src = $("source"), eng = $("engine");
      s.sources.forEach((x) => { const o = el("option", { value: x.id, text: x.label, title: x.description }); if (!x.available) { o.disabled = true; o.text += " (needs Linux)"; } src.append(o); });
      s.engines.forEach((x) => eng.append(el("option", { value: x.id, text: x.label })));
      state.source = s.default_source; src.value = state.source; eng.value = state.engine;
      src.onchange = () => { state.source = src.value; newChat(false); addSystem(`Switched to “${src.selectedOptions[0].text}”. Started a new conversation.`); loadHardware(); updateSubtitle(); };
      eng.onchange = () => { state.engine = eng.value; newChat(false); addSystem(`Engine: ${eng.selectedOptions[0].text}. Started a new conversation.`); updateSubtitle(); };
      updateSubtitle();
      SUGGESTIONS.forEach((t) => { const b = el("button", { type: "button", text: t }); b.onclick = () => ask(t); $("suggest").append(b); });
      addSystem("Ask about CPU, RAM, storage, GPU, battery or network hardware. Follow-up questions work.");
      setBusy(false);
      loadHardware();
    } catch (e) {
      $("subtitle").textContent = "Not connected";
      banner(e.message, () => location.reload());
      setBusy(true); $("new-chat").disabled = false;
    }
    $("q").focus();
  }

  $("form").addEventListener("submit", (e) => {
    e.preventDefault();
    const t = $("q").value.trim(); if (!t || state.busy) return;
    $("q").value = ""; ask(t);
  });
  $("new-chat").addEventListener("click", () => newChat());
  $("refresh").addEventListener("click", () => loadHardware(true));
  document.querySelectorAll(".tabs button").forEach((b) => b.addEventListener("click", () => {
    document.body.dataset.tab = b.dataset.tab;
    document.querySelectorAll(".tabs button").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
  }));

  init();
})();
