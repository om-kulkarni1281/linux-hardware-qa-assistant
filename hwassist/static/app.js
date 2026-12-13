"use strict";
/* Hardware Assistant front end. Plain JS, no dependencies, no external requests.
   All text from the server or from hardware is inserted as text nodes, never parsed as HTML. */
(() => {
  const $ = (id) => document.getElementById(id);
  const state = { sessionId: null, busy: false, status: null, source: null, engine: "auto", history: [], histIdx: -1, bannerKind: null, lastHardware: null };
  const SUGGESTIONS = ["Can I add more RAM, and how much?", "Is my SSD NVMe?", "What CPU do I have?", "And what about the GPU?", "How healthy is my battery?"];
  const ENGINE_LABEL = { gemini: "Gemini", offline: "Offline engine", "safety filter": "Safety filter" };
  const SVG_NS = "http://www.w3.org/2000/svg";
  const ICONS = {
    system: ["M4 5h16v10H4z", "M2 19h20"], cpu: ["M7 7h10v10H7z", "M10 3v4M14 3v4M10 17v4M14 17v4M3 10h4M3 14h4M17 10h4M17 14h4"],
    memory: ["M3 8h18v8H3z", "M7 16v3M11 16v3M15 16v3M7 11h2M11 11h2M15 11h2"], disk: ["M4 6h16v12H4z", "M8 12h.01M12 12h4"],
    gpu: ["M3 7h15v10H3z", "M18 10h3v4h-3z", "M10.5 12m-2.5 0a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0 -5 0"], network: ["M5 12a10 10 0 0 1 14 0", "M8 15a6 6 0 0 1 8 0", "M12 19h.01"],
    battery: ["M3 8h15v8H3z", "M18 11h3v2h-3z", "M6 11v2"], auto: ["M12 12m-8 0a8 8 0 1 0 16 0a8 8 0 1 0 -16 0", "M12 4v16"],
    light: ["M12 12m-4 0a4 4 0 1 0 8 0a4 4 0 1 0 -8 0", "M12 3v2M12 19v2M3 12h2M19 12h2M5.6 5.6l1.4 1.4M17 17l1.4 1.4M5.6 18.4L7 17M17 7l1.4-1.4"],
    dark: ["M20 14.5A8 8 0 0 1 9.5 4 8 8 0 1 0 20 14.5z"],
  };
  function icon(name) {
    const s = document.createElementNS(SVG_NS, "svg"); s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("aria-hidden", "true");
    (ICONS[name] || []).forEach((d) => { const p = document.createElementNS(SVG_NS, "path"); p.setAttribute("d", d); s.append(p); });
    return s;
  }
  function el(tag, props, ...kids) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) { if (k === "class") n.className = v; else if (k === "text") n.textContent = v; else n.setAttribute(k, v); }
    for (const kid of kids.flat()) if (kid != null) n.append(kid);
    return n;
  }

  async function api(path, opts = {}, timeoutMs = 70000) {
    const ctl = new AbortController(); const timer = setTimeout(() => ctl.abort(), timeoutMs);
    try {
      const res = await fetch(path, { ...opts, signal: ctl.signal, headers: opts.body ? { "Content-Type": "application/json" } : undefined });
      let data = null; try { data = await res.json(); } catch (_) { /* non-JSON error page */ }
      if (!res.ok) throw new Error((data && data.error) || `The server answered with an error (${res.status}).`);
      return data;
    } catch (e) {
      if (e.name === "AbortError") throw new Error("The request took too long. Please try again.");
      if (e instanceof TypeError) throw new Error("Can't reach the assistant backend. Is it still running?");
      throw e;
    } finally { clearTimeout(timer); }
  }

  /* ---------- theme (auto / light / dark), remembered per browser ---------- */
  const THEMES = ["auto", "light", "dark"];
  function applyTheme(mode) {
    if (mode === "auto") document.documentElement.removeAttribute("data-theme"); else document.documentElement.dataset.theme = mode;
    const b = $("theme"); b.replaceChildren(icon(mode)); const label = `Theme: ${mode === "auto" ? "automatic" : mode} (click to change)`;
    b.setAttribute("aria-label", label); b.title = label; b.dataset.mode = mode;
  }
  function initTheme() {
    let saved = "auto"; try { saved = localStorage.getItem("hwa-theme") || "auto"; } catch (_) { /* storage blocked */ }
    applyTheme(THEMES.includes(saved) ? saved : "auto");
    $("theme").addEventListener("click", () => {
      const next = THEMES[(THEMES.indexOf($("theme").dataset.mode) + 1) % THEMES.length]; applyTheme(next);
      try { localStorage.setItem("hwa-theme", next); } catch (_) { /* ignore */ }
    });
  }

  /* ---------- banner ---------- */
  function banner(msg, retryFn, kind = "error") {
    const b = $("banner"); state.bannerKind = kind; b.replaceChildren(el("span", { text: msg }));
    if (retryFn) { const r = el("button", { type: "button", text: "Retry" }); r.onclick = retryFn; b.append(r); }
    b.hidden = false;
  }
  const clearBanner = (kind) => { if (!kind || state.bannerKind === kind) { $("banner").hidden = true; state.bannerKind = null; } };

  /* ---------- chat rendering ---------- */
  const log = () => $("log");
  const nearBottom = () => { const l = log(); return l.scrollHeight - l.scrollTop - l.clientHeight < 90; };
  const scrollDown = (force) => { if (force || nearBottom()) log().scrollTop = log().scrollHeight; };
  const updateEmpty = () => { $("empty").hidden = !!log().querySelector(".msg"); };
  function append(node, force) { const stick = force || nearBottom(); log().append(node); updateEmpty(); if (stick) log().scrollTop = log().scrollHeight; return node; }

  function renderText(target, text) {
    for (const para of String(text).split(/\n+/)) {
      const p = el("p");
      para.split(/(\*\*[^*]+\*\*)/).forEach((part) => { if (/^\*\*[^*]+\*\*$/.test(part)) p.append(el("strong", { text: part.slice(2, -2) })); else if (part) p.append(part); });
      target.append(p);
    }
  }
  const addUser = (text) => append(el("div", { class: "msg user", text }), true);
  const addSystem = (text) => append(el("div", { class: "msg sys", text }));
  function addLoading() {
    return append(el("div", { class: "msg bot", "aria-busy": "true" }, el("div", { class: "body" },
      el("span", { class: "dots", "aria-hidden": "true" }, el("i"), el("i"), el("i")), el("span", { class: "muted small", text: " Checking the hardware data…" }))), true);
  }
  async function copyText(text, btn) {
    let label = "Copied";
    try { await navigator.clipboard.writeText(text); } catch (_) { label = "Copy not available"; }
    btn.textContent = label; setTimeout(() => { btn.textContent = "Copy"; }, 1600);
  }
  function botMessage(data) {
    const body = el("div", { class: "body" }); renderText(body, data.answer);
    const m = el("div", { class: "msg bot" }, body);
    const copy = el("button", { type: "button", text: "Copy", "aria-label": "Copy this answer" }); copy.onclick = () => copyText(data.answer, copy);
    const meta = el("div", { class: "meta" }, el("span", { text: `${ENGINE_LABEL[data.engine] || data.engine} · ${(data.elapsed_ms / 1000).toFixed(1)}s` }), copy);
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
    const r = el("button", { type: "button", class: "retry", text: "Try again" }); r.onclick = () => { m.remove(); retry(); };
    return m.appendChild(r) && m;
  }

  function setBusy(b) {
    state.busy = b;
    for (const id of ["q", "send", "source", "engine", "new-chat", "use-demo"]) $(id).disabled = b;
    const st = $("subtitle"); if (st.dataset.state !== "err") st.dataset.state = b ? "busy" : "ok";
    document.querySelectorAll("#suggest button, .ask").forEach((x) => (x.disabled = b));
  }

  async function ask(text, isRetry = false) {
    if (state.busy) return;
    if (!isRetry) { addUser(text); state.history.push(text); state.histIdx = state.history.length; }
    const loading = addLoading(); setBusy(true);
    try {
      const data = await api("/api/chat", { method: "POST", body: JSON.stringify({ message: text, session_id: state.sessionId, source: state.source, engine: state.engine }) });
      state.sessionId = data.session_id; loading.replaceWith(botMessage(data));
      if (data.session_expired) addSystem("Your earlier conversation expired, so this question started a new one.");
      clearBanner("error"); updateSubtitle(data.engine);
    } catch (e) { loading.replaceWith(errorMessage(e.message, () => ask(text, true))); }
    finally { setBusy(false); $("q").focus(); scrollDown(true); }
  }

  /* ---------- hardware panel ---------- */
  const val = (v) => (v === null || v === undefined || v === "" ? null : String(v));
  const SECTIONS = [
    { title: "System", tool: "get_system_info", icon: "system", ask: "What laptop is this, and which Linux am I running?",
      rows: (d) => [["Model", [d.machine.vendor, d.machine.model].filter(Boolean).join(" ")], ["BIOS", d.machine.bios_version], ["OS", d.os.name], ["Kernel", d.os.kernel]] },
    { title: "Processor", tool: "get_cpu_info", icon: "cpu", ask: "Tell me about my CPU.",
      rows: (d) => [["Model", d.model], ["Cores / threads", `${d.physical_cores ?? "?"} / ${d.logical_cpus ?? "?"}`], ["Max clock", d.max_mhz ? `${(d.max_mhz / 1000).toFixed(1)} GHz` : null], ["Virtual machine", d.hypervisor]] },
    { title: "Memory", tool: "get_memory_info", icon: "memory", ask: "Can I add more RAM, and how much?",
      meter: (d) => d.usage && d.usage.used_percent != null ? { pct: d.usage.used_percent, label: `${d.usage.used_percent}% in use` } : null,
      rows: (d) => {
        const rows = [["Usable", d.usage && d.usage.total_human], ["Available", d.usage && d.usage.available_human]];
        if (d.physical) {
          rows.push(["Slots used", `${d.physical.populated_slots} of ${d.physical.total_slots}`]);
          d.physical.modules.forEach((m) => rows.push([m.slot || "Module", [m.size_human, m.type, m.speed].filter(Boolean).join(" ")]));
          if (d.upgrade && d.upgrade.board_max_human) rows.push(["Board maximum", d.upgrade.board_max_human]);
        } else rows.push(["Slots / maximum", d.slot_and_capacity_data]);
        return rows;
      } },
    { title: "Storage", tool: "get_storage_info", icon: "disk", ask: "What drives do I have, and how much free space is left?",
      meter: (d) => {
        const parts = d.disks.flatMap((x) => x.partitions || []);
        const p = parts.find((x) => x.used_percent != null && (x.name === "C:" || x.mountpoint === "/")) || parts.find((x) => x.used_percent != null);
        return p ? { pct: p.used_percent, label: `${p.name} · ${p.used_percent}% full · ${p.free_human} free of ${p.size_human}` } : null;
      },
      rows: (d) => {
        const r = d.disks.map((x) => [x.name, `${x.model || "unknown"}, ${x.size_human}, ${x.kind}`]);
        d.disks.flatMap((x) => x.partitions || []).forEach((p) => {
          if (p.free_human) r.push([`${p.name}${p.fstype ? ` (${p.fstype})` : ""}`, `${p.free_human} free of ${p.size_human}`]);
        });
        return r;
      } },
    { title: "Graphics", tool: "get_gpu_info", icon: "gpu", ask: "What graphics hardware do I have?",
      rows: (d) => { const r = d.gpus.map((g) => ["GPU", `${g.vendor} ${g.device}`]); if (Array.isArray(d.nvidia)) d.nvidia.forEach((n) => r.push(["NVIDIA", `${n.name}, ${n.vram}`])); return r.length ? r : [["GPU", "none reported"]]; } },
    { title: "Network", tool: "get_network_hardware", icon: "network", ask: "What Wi-Fi and Ethernet hardware do I have?",
      rows: (d) => d.adapters.map((a) => [a.type.replace(" controller", ""), `${a.vendor === "unknown" ? "" : a.vendor + " "}${a.device}`]) },
    { title: "Battery", tool: "get_battery_info", icon: "battery", ask: "How healthy is my battery?",
      meter: (d) => d.battery_present && d.batteries[0].charge_percent != null ? { pct: d.batteries[0].charge_percent, label: `${d.batteries[0].charge_percent}% charged`, invert: true } : null,
      rows: (d) => d.battery_present
        ? d.batteries.flatMap((b) => [["Status", b.status], ["Health", b.health_percent_of_design_capacity != null ? `${b.health_percent_of_design_capacity}% of design` : null], ["Cycles", b.cycle_count]])
        : [["Battery", "not present"]] },
  ];

  function renderHardware(payload) {
    const body = $("hw-body"); body.replaceChildren();
    state.lastHardware = payload;
    if ($("export-hw")) $("export-hw").hidden = false;
    for (const s of SECTIONS) {
      const r = payload.tools[s.tool];
      const askBtn = el("button", { type: "button", class: "ask", text: "Ask", "aria-label": `Ask about ${s.title.toLowerCase()}` }); askBtn.onclick = () => { switchTab("chat"); ask(s.ask); };
      const card = el("div", { class: "card" }, el("div", { class: "card-head" }, icon(s.icon), el("h3", { text: s.title }), askBtn));
      let rows;
      if (!r || !r.ok) rows = [["Unavailable", `${(r && r.error) || "no data"}${r && r.hint ? ` (${r.hint})` : ""}`, true]];
      else {
        try { rows = s.rows(r.data); } catch (_) { rows = [["Unavailable", "unexpected data format", true]]; }
        const m = s.meter && (() => { try { return s.meter(r.data); } catch (_) { return null; } })();
        if (m) {
          const hot = !m.invert && m.pct >= 85;
          const fill = el("i"); fill.style.width = `${Math.max(0, Math.min(100, m.pct))}%`; // CSSOM, not a style="" attribute: our CSP forbids inline styles
          card.append(el("div", { class: "meter" + (hot ? " hot" : ""), role: "meter", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": String(m.pct), "aria-label": m.label }, fill),
            el("div", { class: "muted small", text: m.label }));
        }
      }
      rows.map(([k, v, bad]) => [k, val(v), bad]).filter(([, v]) => v !== null).forEach(([k, v, bad]) =>
        card.append(el("div", { class: "row" + (bad ? " bad" : "") }, el("span", { class: "k", text: k }), el("span", { class: "lead" }), el("span", { class: "v", text: v }))));
      body.append(card);
    }
    const src = state.status && state.status.sources.find((x) => x.id === payload.source);
    const isLive = payload.source === "live";
    const badge = $("hw-badge");
    const s = state.status;
    badge.hidden = false;
    badge.dataset.kind = isLive ? "live" : "sample";
    badge.textContent = isLive
      ? (s && s.in_docker ? "DOCKER VM" : (s && s.in_wsl ? "WSL" : "LIVE HOST"))
      : (s && s.hosted ? "HOSTED DEMO" : "SAMPLE DATA");
    const noteEl = $("hw-note");
    if (isLive && state.status && state.status.environment_note) {
      noteEl.textContent = state.status.environment_note;
      noteEl.hidden = false;
    } else if (!isLive) {
      noteEl.textContent = "Showing recorded sample ThinkPad data — not your physical laptop.";
      noteEl.hidden = false;
    } else {
      noteEl.hidden = true;
    }
    $("hw-label").textContent = payload.label;
    $("hw-desc").textContent = src ? src.description : "";
    $("hw-time").textContent = `Read at ${new Date(payload.generated_at * 1000).toLocaleTimeString()}`;
    setBusyAsk(state.busy);
  }
  const setBusyAsk = (b) => document.querySelectorAll(".ask").forEach((x) => (x.disabled = b));

  async function loadHardware(fresh = false) {
    const btn = $("refresh"); btn.disabled = true; btn.textContent = "Reading…"; $("hw-time").textContent = "Reading hardware…";
    if (fresh || !$("hw-body").querySelector(".card")) $("hw-body").replaceChildren(...[0, 1, 2, 3].map(() => el("div", { class: "skeleton" })));
    try { renderHardware(await api(`/api/hardware?source=${encodeURIComponent(state.source)}${fresh ? "&fresh=true" : ""}`)); }
    catch (e) {
      const retry = el("button", { type: "button", class: "ghost", text: "Try again" }); retry.onclick = () => loadHardware(true);
      $("hw-body").replaceChildren(el("p", { class: "muted", text: e.message }), retry); $("hw-time").textContent = "";
      $("hw-label").textContent = "Couldn't read hardware";
    } finally { btn.disabled = false; btn.textContent = "Read hardware"; }
  }

  /* ---------- setup & controls ---------- */
  function updateSubtitle(engineUsed) {
    const s = state.status; if (!s) return;
    const src = s.sources.find((x) => x.id === state.source);
    const eng = engineUsed && engineUsed !== "safety filter" ? engineUsed : (state.engine === "offline" || !s.gemini_configured ? "offline" : "gemini");
    const kind = state.source === "live"
      ? (s.in_docker ? "Live (Docker VM)" : (s.in_wsl ? "Live (WSL)" : "Live host"))
      : (s.hosted ? "Hosted demo" : "Sample data");
    $("subtitle").textContent = `Ready · ${kind}: ${src ? src.label : ""} · ${eng === "gemini" ? `Gemini (${s.model})` : "offline engine"}`;
    $("subtitle").dataset.state = "ok"; updateDemoLink();
    $("privacy").textContent = state.engine === "offline" ? "Offline only: nothing leaves this machine. Read-only: the assistant can look at your hardware, never change it."
      : `${s.privacy} Read-only: it can look at your hardware, never change it.`;
  }
  /* one link flips between the sample laptop and real readings; hidden when there is nothing to flip to */
  function updateDemoLink() {
    const s = state.status; if (!s) return;
    const live = s.sources.find((x) => x.id === "live"), b = $("use-demo");
    const onLive = state.source === "live";
    $("help").hidden = !onLive && !(live && live.available);
    $("help-pre").textContent = onLive ? "Need a sample?" : "Want your own machine?";
    b.textContent = onLive ? "Try the sample laptop" : "Use this laptop";
    b.dataset.target = onLive ? "demo" : "live";
  }
  function switchTab(tab) {
    document.body.dataset.tab = tab;
    document.querySelectorAll(".tabs button").forEach((x) => x.setAttribute("aria-pressed", String(x.dataset.tab === tab)));
  }
  function newChat(announce = true) {
    if (state.sessionId) api("/api/reset", { method: "POST", body: JSON.stringify({ session_id: state.sessionId }) }).catch(() => {});
    state.sessionId = null; log().querySelectorAll(".msg").forEach((n) => n.remove()); updateEmpty();
    if (announce) $("q").focus();
  }

  async function init() {
    initTheme(); setBusy(true);
    try {
      const s = await api("/api/status", {}, 10000); state.status = s; clearBanner("error");
      const src = $("source"), eng = $("engine");
      s.sources.forEach((x) => { const o = el("option", { value: x.id, text: x.label, title: x.description }); if (!x.available) { o.disabled = true; o.text += ` (${x.reason || "unavailable"})`; } src.append(o); });
      s.engines.forEach((x) => eng.append(el("option", { value: x.id, text: x.label })));
      state.source = s.default_source; src.value = state.source; eng.value = state.engine; $("q").maxLength = s.max_message_chars || 500;
      const restart = (why) => { const had = !!log().querySelector(".msg"); newChat(false); if (had) addSystem(`${why}. Started a new conversation.`); };
      src.onchange = () => { state.source = src.value; restart(`Switched to “${src.selectedOptions[0].text}”`); loadHardware(); updateSubtitle(); };
      eng.onchange = () => { state.engine = eng.value; restart(`Engine: ${eng.selectedOptions[0].text}`); updateSubtitle(); };
      updateSubtitle();
      SUGGESTIONS.forEach((t) => { const b = el("button", { type: "button", text: t }); b.onclick = () => ask(t); $("suggest").append(b); });
      setBusy(false); loadHardware();
    } catch (e) {
      $("subtitle").textContent = "Not connected"; $("subtitle").dataset.state = "err"; banner(e.message, () => location.reload());
      $("hw-body").replaceChildren(el("p", { class: "muted", text: "Hardware readings will appear once the backend is reachable." }));
    }
    $("q").focus();
  }

  /* ---------- composer ---------- */
  const q = () => $("q");
  function autosize() { const t = q(); t.style.height = "auto"; t.style.height = Math.min(t.scrollHeight, 140) + "px"; const n = t.value.length, max = t.maxLength; $("count").textContent = n > max * 0.8 ? `${n}/${max}` : ""; $("count").className = n >= max ? "over" : ""; }
  function submitQuestion() { const t = q().value.trim(); if (!t || state.busy) return; q().value = ""; autosize(); ask(t); }
  $("form").addEventListener("submit", (e) => { e.preventDefault(); submitQuestion(); });
  q().addEventListener("input", autosize);
  q().addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); submitQuestion(); return; }
    const t = q(), atStart = t.selectionStart === 0 && t.selectionEnd === 0, atEnd = t.selectionStart === t.value.length;
    if (e.key === "ArrowUp" && (t.value === "" || atStart) && state.history.length && state.histIdx > 0) { e.preventDefault(); t.value = state.history[--state.histIdx]; autosize(); }
    else if (e.key === "ArrowDown" && atEnd && state.histIdx < state.history.length) { e.preventDefault(); state.histIdx += 1; t.value = state.history[state.histIdx] || ""; autosize(); }
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "/" && !/^(INPUT|TEXTAREA|SELECT)$/.test((document.activeElement || {}).tagName || "")) { e.preventDefault(); switchTab("chat"); q().focus(); }
  });
  $("new-chat").addEventListener("click", () => newChat());
  $("use-demo").addEventListener("click", () => { const t = $("use-demo").dataset.target; if (state.busy || !t) return; $("source").value = t; $("source").dispatchEvent(new Event("change")); });
  $("refresh").addEventListener("click", () => loadHardware(true));
  if ($("export-hw")) $("export-hw").addEventListener("click", () => {
    if (!state.lastHardware) return;
    const blob = new Blob([JSON.stringify(state.lastHardware, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a"); a.href = url; a.download = `hwassist-${state.lastHardware.source || "hardware"}.json`;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });
  document.querySelectorAll(".tabs button").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));
  window.addEventListener("offline", () => banner("You're offline. Messages will fail until the connection is back.", null, "net"));
  window.addEventListener("online", () => clearBanner("net"));

  init();
})();
