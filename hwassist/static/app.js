"use strict";
/* Hardware Assistant front end. Plain JS, no dependencies, no external requests.
   All text from the server or from hardware is inserted as text nodes, never parsed as HTML. */
(() => {
  const $ = (id) => document.getElementById(id);
  const state = { sessionId: null, busy: false, status: null, source: null, engine: "auto", history: [], histIdx: -1, bannerKind: null, lastHardware: null, cpuHistory: [], cpuTimer: null, monitorActive: false, monitorIntervalMs: 5000, monitorTimer: null, monitorInFlight: false, lastMonitorAt: null, lastLiveMetrics: null };
  const SUGGESTIONS = ["Can I add more RAM, and how much?", "Is my SSD NVMe?", "What CPU do I have?", "And what about the GPU?", "How healthy is my battery?"];
  const ENGINE_LABEL = { gemini: "AI Assistant", ollama: "Local LLM", offline: "Offline Mode", "safety filter": "Safety filter" };
  const ENGINE_OPTION_LABEL = { auto: "AI Assistant (Automatic)", local: "Local LLM (Ollama)", offline: "Offline Mode" };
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

  /* ---------- theme (light / dark), remembered per browser ---------- */
  const THEMES = ["light", "dark"];
  function applyTheme(mode) {
    document.documentElement.dataset.theme = mode;
    const b = $("theme"); b.replaceChildren(icon(mode)); const label = `Theme: ${mode} (click to switch)`;
    b.setAttribute("aria-label", label); b.title = label; b.dataset.mode = mode;
  }
  function initTheme() {
    let saved = "light"; try { saved = localStorage.getItem("hwa-theme") || "light"; } catch (_) { /* storage blocked */ }
    applyTheme(THEMES.includes(saved) ? saved : "light");
    $("theme").addEventListener("click", () => {
      const next = $("theme").dataset.mode === "light" ? "dark" : "light"; applyTheme(next);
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
  function copyIcon(checked = false) {
    const ns = "http://www.w3.org/2000/svg";
    const s = document.createElementNS(ns, "svg");
    s.setAttribute("viewBox", "0 0 24 24");
    s.setAttribute("aria-hidden", "true");
    if (checked) {
      const p = document.createElementNS(ns, "path");
      p.setAttribute("d", "M20 6L9 17l-5-5");
      s.append(p);
    } else {
      const r = document.createElementNS(ns, "rect");
      r.setAttribute("x", "9"); r.setAttribute("y", "9");
      r.setAttribute("width", "13"); r.setAttribute("height", "13"); r.setAttribute("rx", "2");
      const p = document.createElementNS(ns, "path");
      p.setAttribute("d", "M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1");
      s.append(r, p);
    }
    return s;
  }
  async function copyText(text, btn) {
    let ok = true;
    try { await navigator.clipboard.writeText(text); } catch (_) { ok = false; }
    if (ok) {
      btn.classList.add("copied");
      btn.setAttribute("aria-label", "Copied");
      btn.setAttribute("title", "Copied");
      btn.replaceChildren(copyIcon(true));
    } else {
      btn.setAttribute("aria-label", "Copy not available");
      btn.setAttribute("title", "Copy not available");
    }
    setTimeout(() => {
      btn.classList.remove("copied");
      btn.setAttribute("aria-label", "Copy this answer");
      btn.setAttribute("title", "Copy response");
      btn.replaceChildren(copyIcon(false));
    }, 1600);
  }
  function botMessage(data) {
    const body = el("div", { class: "body" }); renderText(body, data.answer);
    const m = el("div", { class: "msg bot" }, body);
    const copy = el("button", { type: "button", class: "copy-btn", "aria-label": "Copy this answer", title: "Copy response" }, copyIcon(false));
    copy.onclick = () => copyText(data.answer, copy);
    const meta = el("div", { class: "meta" });
    if (data.note) meta.append(el("div", { class: "warn", text: data.note }));
    meta.append(copy);
    m.append(meta);
    return m;
  }
  function errorMessage(text, retry) {
    const m = el("div", { class: "msg bot err" }, el("div", { class: "body", text }));
    const r = el("button", { type: "button", class: "retry", text: "Try again" }); r.onclick = () => { m.remove(); retry(); };
    return m.appendChild(r) && m;
  }

  function setBusy(b) {
    state.busy = b;
    for (const id of ["q", "send", "source", "engine", "new-chat"]) $(id).disabled = b;
    const st = $("subtitle"); if (st && st.dataset.state !== "err") st.dataset.state = b ? "busy" : "ok";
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
      clearBanner("error");
    } catch (e) { loading.replaceWith(errorMessage(e.message, () => ask(text, true))); }
    finally { setBusy(false); $("q").focus(); scrollDown(true); }
  }

  /* ---------- hardware panel ---------- */
  const val = (v) => (v === null || v === undefined || v === "" ? null : String(v));
  const SECTIONS = [
    { title: "System", tool: "get_system_info", icon: "system", ask: "What laptop is this, and which Linux am I running?",
      rows: (d) => [["Model", [d.machine.vendor, d.machine.model].filter(Boolean).join(" ")], ["BIOS", d.machine.bios_version], ["OS", d.os.name], ["Kernel", d.os.kernel]] },
    { title: "Processor", tool: "get_cpu_info", icon: "cpu", ask: "Tell me about my CPU.",
      meter: (d) => d.usage_percent != null ? { pct: Math.round(d.usage_percent), label: `${d.usage_percent}% CPU usage` } : null,
      rows: (d) => [
        ["Model", d.model],
        ["Architecture", d.architecture],
        ["Cores / threads", `${d.physical_cores ?? "?"} / ${d.logical_cpus ?? "?"}`],
        ["Current clock", d.current_mhz != null ? `${(d.current_mhz / 1000).toFixed(2)} GHz` : "Not available"],
        ["Max / min clock", [d.max_mhz ? `${(d.max_mhz / 1000).toFixed(1)} GHz` : null, d.min_mhz ? `${(d.min_mhz / 1000).toFixed(1)} GHz` : null].filter(Boolean).join(" / ") || "Not available"],
        ["Temperature", d.temperature_c != null ? `${d.temperature_c} °C` : "Not available"],
        ["Per-core", Array.isArray(d.per_core_usage) && d.per_core_usage.length ? d.per_core_usage.map((v) => `${Math.round(v)}%`).join(" · ") : null],
        ["Virtual machine", d.hypervisor],
      ] },
    { title: "Memory", tool: "get_memory_info", icon: "memory", ask: "Can I add more RAM, and how much?",
      meter: (d) => d.usage && d.usage.used_percent != null ? { pct: d.usage.used_percent, label: `${d.usage.used_percent}% in use (${d.usage.used_human} / ${d.usage.total_human})` } : null,
      rows: (d) => {
        const rows = [
          ["Used / usable", d.usage ? `${d.usage.used_human} / ${d.usage.total_human}` : null],
          ["Available", d.usage && d.usage.available_human],
          ["Free", d.usage && d.usage.free_human],
          ["Cached", d.usage && d.usage.cached_human],
          ["Committed", d.usage && d.usage.committed_human],
        ];
        if (d.physical) {
          rows.push(["Installed RAM", d.physical.installed_human || "Not available"]);
          rows.push(["Slots used", `${d.physical.populated_slots} of ${d.physical.total_slots}`]);
          d.physical.modules.forEach((m) => rows.push([m.slot || "Module", [m.size_human, m.type, m.speed].filter(Boolean).join(" ") || "Not available"]));
          rows.push(["Board maximum", (d.upgrade && d.upgrade.board_max_human) || "Not available"]);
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
        const r = [];
        d.disks.forEach((x) => {
          const bits = [x.model || "unknown", x.size_human, x.kind, x.health_status].filter(Boolean);
          r.push([x.name, bits.join(", ")]);
        });
        d.disks.flatMap((x) => x.partitions || []).forEach((p) => {
          if (p.free_human) {
            r.push([`${p.name}${p.fstype ? ` (${p.fstype})` : ""}`, `${p.free_human} free of ${p.size_human} (${p.used_percent}% used)`]);
            if (p.low_space) r.push([`${p.name} warning`, `Low storage (${p.free_human} remaining)`, true]);
          }
        });
        return r;
      } },
    { title: "Graphics", tool: "get_gpu_info", icon: "gpu", ask: "What graphics hardware do I have?",
      meter: (d) => Array.isArray(d.nvidia) && d.nvidia[0] && d.nvidia[0].usage_percent != null
        ? { pct: Math.round(d.nvidia[0].usage_percent), label: `${d.nvidia[0].usage_percent}% GPU usage` } : null,
      rows: (d) => {
        const multi = d.gpus.length > 1;
        const r = [];
        d.gpus.forEach((g, idx) => {
          r.push([multi ? `GPU ${idx + 1}` : "GPU", `${g.vendor} ${g.device}${g.kind ? ` (${g.kind})` : ""}`]);
          if (g.vram_human) r.push([multi ? `GPU ${idx + 1} VRAM` : "VRAM", g.vram_human]);
          else if (g.shared_memory_note) r.push([multi ? `GPU ${idx + 1} memory` : "Memory", g.shared_memory_note]);
          if (g.driver_version) r.push([multi ? `GPU ${idx + 1} driver` : "Driver", g.driver_version]);
        });
        if (Array.isArray(d.nvidia)) {
          d.nvidia.forEach((n) => {
            const mem = n.vram_used ? `${n.vram_used} / ${n.vram}` : n.vram;
            r.push(["NVIDIA", `${n.name}, ${mem}`]);
            if (n.temperature_c != null) r.push(["GPU temp", `${n.temperature_c} °C`]);
            if (n.clock_mhz != null) r.push(["GPU clock", `${n.clock_mhz} MHz`]);
            if (n.driver_version) r.push(["NVIDIA driver", n.driver_version]);
          });
        }
        return r.length ? r : [["GPU", "none reported"]];
      } },
    { title: "Network", tool: "get_network_hardware", icon: "network", ask: "What Wi-Fi and Ethernet hardware do I have?",
      rows: (d) => d.adapters.map((a) => [a.type.replace(" controller", ""), `${a.vendor === "unknown" ? "" : a.vendor + " "}${a.device}`]) },
    { title: "Battery", tool: "get_battery_info", icon: "battery", ask: "How healthy is my battery?",
      meter: (d) => d.battery_present && d.batteries[0].charge_percent != null ? { pct: d.batteries[0].charge_percent, label: `${d.batteries[0].charge_percent}% charged`, invert: true } : null,
      rows: (d) => d.battery_present
        ? d.batteries.flatMap((b) => [
            ["Status", b.status || "Not available"],
            ["Health", b.health_percent_of_design_capacity != null ? `${b.health_percent_of_design_capacity}% of design` : "Not available"],
            ["Wear level", b.wear_level_percent != null ? `${b.wear_level_percent}%` : "Not available"],
            ["Design capacity", b.design_capacity_mwh != null ? `${b.design_capacity_mwh.toLocaleString()} mWh` : "Not available"],
            ["Full charge", b.full_charge_capacity_mwh != null ? `${b.full_charge_capacity_mwh.toLocaleString()} mWh` : "Not available"],
            ["Cycles", b.cycle_count != null ? b.cycle_count : "Not available"],
          ])
        : [["Battery", "not present"]] },
  ];

  function cpuSparkline() {
    if (!state.cpuHistory.length) return null;
    const pts = state.cpuHistory.length === 1 ? [state.cpuHistory[0], state.cpuHistory[0]] : state.cpuHistory;
    const coords = pts.map((v, i) => `${((i / (pts.length - 1)) * 180).toFixed(1)},${(25 - (Math.max(0, Math.min(100, v)) / 100) * 22).toFixed(1)}`).join(" ");
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("class", "cpu-chart"); svg.setAttribute("viewBox", "0 0 180 28"); svg.setAttribute("aria-label", "CPU usage history");
    const pl = document.createElementNS(SVG_NS, "polyline"); pl.setAttribute("points", coords);
    svg.append(pl); return svg;
  }

  function buildCard(s, r) {
    const askBtn = el("button", { type: "button", class: "ask", text: "Ask", "aria-label": `Ask about ${s.title.toLowerCase()}` });
    askBtn.onclick = () => { switchTab("chat"); ask(s.ask); };
    const card = el("div", { class: "card", "data-tool": s.tool }, el("div", { class: "card-head" }, icon(s.icon), el("h3", { text: s.title }), askBtn));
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
      if (s.tool === "get_cpu_info" && r.data && r.data.usage_percent != null) {
        const chart = cpuSparkline();
        if (chart) card.append(chart);
      }
    }
    rows.map(([k, v, bad]) => [k, val(v), bad]).filter(([, v]) => v !== null).forEach(([k, v, bad]) =>
      card.append(el("div", { class: "row" + (bad ? " bad" : "") }, el("span", { class: "k", text: k }), el("span", { class: "lead" }), el("span", { class: "v", text: v }))));
    return card;
  }

  function buildHealthScoreCard(hs) {
    const askBtn = el("button", { type: "button", class: "ask", text: "Ask", "aria-label": "Ask about hardware health score" });
    askBtn.onclick = () => { switchTab("chat"); ask("Why is my hardware health score what it is, and which component needs attention?"); };
    const card = el("div", { class: "card", id: "health-score-card" },
      el("div", { class: "card-head" }, icon("battery"), el("h3", { text: "Hardware Health Score" }), askBtn));
    if (!hs || !hs.sufficient_data || hs.score == null) {
      card.append(
        el("div", { class: "health-head" },
          el("span", { class: "health-num", text: "—" }),
          el("span", { class: "sev warning", text: (hs && hs.category) || "Insufficient Data" })),
        el("p", { class: "insight-msg", text: (hs && hs.summary) || "Insufficient hardware metrics available." })
      );
      return card;
    }
    const cls = hs.score >= 75 ? "healthy" : (hs.score >= 55 ? "warning" : "critical");
    const meterCls = hs.score < 55 ? "meter hot" : "meter";
    const bar = el("i"); bar.style.width = `${Math.max(4, Math.min(100, hs.score))}%`;
    card.append(
      el("div", { class: "health-head" },
        el("span", { class: "health-num", text: `${hs.score}/100` }),
        el("span", { class: `sev ${cls}`, text: hs.category })),
      el("div", { class: meterCls }, bar)
    );
    const factors = [];
    (hs.negative_factors || []).slice(0, 2).forEach((f) => factors.push(["−", f, "bad"]));
    (hs.positive_factors || []).slice(0, 2).forEach((f) => factors.push(["+", f, "ok"]));
    if (factors.length) {
      const list = el("div", { class: "health-factors" });
      factors.forEach(([mark, txt, tone]) => list.append(el("p", { class: `insight-msg ${tone}`, text: `${mark} ${txt}` })));
      card.append(list);
    }
    if (hs.limitations && hs.limitations.length) {
      card.append(el("p", { class: "insight-msg", text: `Unmeasured: ${hs.limitations.slice(0, 2).join("; ")}` }));
    }
    return card;
  }

  function buildLiveMonitorCard() {
    const askBtn = el("button", { type: "button", class: "ask", text: "Ask", "aria-label": "Ask about live hardware status" });
    askBtn.onclick = () => { switchTab("chat"); ask("Explain my current hardware status."); };
    const card = el("div", { class: "card", id: "live-monitor-card" },
      el("div", { class: "card-head" }, icon("cpu"), el("h3", { text: "Live Monitoring" }), askBtn));

    const toggleBtn = el("button", { type: "button", class: "chip-btn", id: "monitor-toggle", text: state.monitorActive ? "Stop" : "Start" });
    const intSel = el("select", { id: "monitor-interval", class: "chip-btn", "aria-label": "Polling interval" },
      el("option", { value: "3000", text: "3s" }),
      el("option", { value: "5000", text: "5s" }),
      el("option", { value: "10000", text: "10s" }));
    intSel.value = String(state.monitorIntervalMs);
    const statusPill = el("span", { class: `sev ${state.monitorActive ? "healthy" : "info"}`, id: "monitor-status", text: state.monitorActive ? "ACTIVE" : "PAUSED" });
    const updatedEl = el("span", { class: "small muted", id: "monitor-updated", text: state.lastMonitorAt ? `Updated ${state.lastMonitorAt}` : "Not polled yet" });
    const rowsEl = el("div", { id: "monitor-rows" });
    const errEl = el("p", { class: "insight-msg bad", id: "monitor-err", hidden: true });

    const renderMetrics = (m) => {
      rowsEl.replaceChildren();
      if (!m) {
        rowsEl.append(el("p", { class: "insight-msg", text: state.source === "live" ? "Click Start to poll live CPU, RAM, storage, GPU, and battery metrics." : "Sample data is static; switch to live host to monitor real hardware." }));
        return;
      }
      const addRow = (k, v) => rowsEl.append(el("div", { class: "row" }, el("span", { class: "k", text: k }), el("span", { class: "lead", "aria-hidden": "true" }), el("span", { class: "v", text: v })));
      addRow("CPU", m.cpu_usage_percent != null ? `${m.cpu_usage_percent}%${m.cpu_temp_c != null ? ` · ${m.cpu_temp_c} °C` : ""}` : "Unavailable");
      addRow("RAM", m.ram_used_percent != null ? `${m.ram_used_percent}% used · ${m.ram_available_human || "?"} free` : "Unavailable");
      if (m.storage_worst_label) addRow("Storage", m.storage_worst_label);
      addRow("GPU", m.gpu_usage_percent != null ? `${m.gpu_usage_percent}%${m.gpu_memory ? ` · ${m.gpu_memory}` : ""}${m.gpu_temp_c != null ? ` · ${m.gpu_temp_c} °C` : ""}` : "Sensors unavailable");
      if (m.battery_percent != null) addRow("Battery", `${m.battery_percent}%${m.battery_status ? ` · ${m.battery_status}` : ""}`);
    };
    renderMetrics(state.lastLiveMetrics);

    toggleBtn.onclick = () => {
      if (state.monitorActive) stopLiveMonitoring();
      else startLiveMonitoring();
    };
    intSel.onchange = () => {
      state.monitorIntervalMs = Math.max(3000, Math.min(30000, Number(intSel.value) || 5000));
      if (state.monitorActive) startLiveMonitoring();
    };

    card.append(
      el("div", { class: "prov-actions" }, toggleBtn, intSel, statusPill, updatedEl),
      rowsEl,
      errEl
    );
    return card;
  }

  function buildUpgradesCard(adv) {
    const askBtn = el("button", { type: "button", class: "ask", text: "Ask", "aria-label": "Ask about upgrade recommendations" });
    askBtn.onclick = () => { switchTab("chat"); ask("What hardware upgrade would benefit me most?"); };
    const card = el("div", { class: "card", id: "upgrades-card" },
      el("div", { class: "card-head" }, icon("memory"), el("h3", { text: "Upgrade Recommendations" }), askBtn));
    const recs = (adv && adv.recommendations) || [];
    if (!recs.length) {
      card.append(el("p", { class: "insight-msg", text: "No upgrade recommendations available." }));
      return card;
    }
    recs.slice(0, 3).forEach((r) => {
      const cls = r.priority === "High" ? "critical" : (r.priority === "Medium" ? "warning" : "info");
      card.append(el("div", { class: "insight" },
        el("div", { class: "insight-top" }, el("span", { class: `sev ${cls}`, text: `${r.priority} · ${r.confidence}` }), el("span", { text: r.title })),
        el("p", { class: "insight-msg", text: `${r.current} → ${r.suggested_upgrade}` }),
        el("p", { class: "insight-msg", text: r.missing_info ? `${r.benefit} Note: ${r.missing_info}` : r.benefit })));
    });
    return card;
  }

  function buildBenchmarkCard(bench, source) {
    const askBtn = el("button", { type: "button", class: "ask", text: "Ask", "aria-label": "Ask about benchmark results" });
    askBtn.onclick = () => { switchTab("chat"); ask("Explain my benchmark results."); };
    const card = el("div", { class: "card", id: "benchmark-card" },
      el("div", { class: "card-head" }, icon("cpu"), el("h3", { text: "Benchmark" }), askBtn));
    const renderBody = (b) => {
      card.querySelectorAll(".bench-body").forEach((n) => n.remove());
      const wrap = el("div", { class: "bench-body" });
      if (source !== "live") {
        wrap.append(el("p", { class: "insight-msg", text: "Benchmarks only run on live host hardware." }));
        card.append(wrap);
        return;
      }
      const btn = el("button", { type: "button", class: "chip-btn", id: "run-bench", text: b ? "Re-run Benchmark" : "Start Benchmark" });
      btn.onclick = async () => {
        btn.disabled = true; btn.textContent = "Running…";
        try {
          const r = await api(`/api/benchmark?source=${encodeURIComponent(state.source)}`, { method: "POST" }, 30000);
          renderBody(r.benchmark);
        } catch (e) {
          btn.disabled = false; btn.textContent = "Start Benchmark";
          wrap.append(el("p", { class: "insight-msg bad", text: e.message }));
        }
      };
      wrap.append(el("div", { class: "prov-actions" }, btn));
      if (b && b.results) {
        for (const k of ["cpu", "memory", "storage"]) {
          const item = b.results[k];
          if (!item) continue;
          const val = item.ok ? `${item.measured} (${item.execution_time_ms} ms)` : (item.error || "unavailable");
          wrap.append(el("div", { class: `row${item.ok ? "" : " bad"}` },
            el("span", { class: "k", text: item.name.replace(" Benchmark", "") }),
            el("span", { class: "lead", "aria-hidden": "true" }),
            el("span", { class: "v", text: val })));
          if (item.conditions) wrap.append(el("p", { class: "insight-msg", text: item.conditions }));
        }
        if (b.timestamp) wrap.append(el("p", { class: "insight-msg", text: `Measured: ${b.timestamp}` }));
      } else if (b && !b.ok && b.error) {
        wrap.append(el("p", { class: "insight-msg bad", text: b.error }));
      } else {
        wrap.append(el("p", { class: "insight-msg", text: "Run a quick bounded CPU, memory, and storage test." }));
      }
      card.append(wrap);
    };
    renderBody(bench);
    return card;
  }

  function buildRootCauseCard(rca) {
    const askBtn = el("button", { type: "button", class: "ask", text: "Ask", "aria-label": "Ask about root cause analysis" });
    askBtn.onclick = () => { switchTab("chat"); ask("Why might my laptop be slow? Run a root cause analysis."); };
    const card = el("div", { class: "card", id: "root-cause-card" },
      el("div", { class: "card-head" }, icon("cpu"), el("h3", { text: "Root Cause Analysis" }), askBtn));
    if (!rca || rca.status === "insufficient_data") {
      card.append(el("div", { class: "insight" },
        el("div", { class: "insight-top" }, el("span", { class: "sev warning", text: "INSUFFICIENT DATA" }), el("span", { text: (rca && rca.summary) || "Insufficient hardware metrics available." }))));
      return card;
    }
    if (rca.status === "healthy" || !rca.primary_issue) {
      card.append(el("div", { class: "insight" },
        el("div", { class: "insight-top" }, el("span", { class: "sev healthy", text: "HEALTHY" }), el("span", { text: rca.summary || "No hardware bottlenecks detected." }))));
      return card;
    }
    const p = rca.primary_issue;
    const sevCls = p.severity === "High" ? "critical" : (p.severity === "Medium" ? "warning" : "info");
    card.append(el("div", { class: "insight" },
      el("div", { class: "insight-top" }, el("span", { class: `sev ${sevCls}`, text: `${p.severity} · ${p.confidence}` }), el("span", { text: p.problem })),
      el("p", { class: "insight-msg", text: `${p.likely_cause} (${(p.metrics || []).join(", ")})` }),
      p.recommendations && p.recommendations.length ? el("p", { class: "insight-msg", text: `Tip: ${p.recommendations[0]}` }) : null));
    if (rca.correlations && rca.correlations.length) {
      card.append(el("p", { class: "insight-msg", text: `Correlation: ${rca.correlations[0]}` }));
    }
    return card;
  }

  function buildInsightsCard(ins) {
    const askBtn = el("button", { type: "button", class: "ask", text: "Ask", "aria-label": "Ask about hardware alerts" });
    askBtn.onclick = () => { switchTab("chat"); ask("What hardware alerts or recommendations do I have?"); };
    const card = el("div", { class: "card", id: "insights-card" },
      el("div", { class: "card-head" }, icon("auto"), el("h3", { text: "Smart Insights" }), askBtn));
    if (!ins || !ins.alerts || !ins.alerts.length) {
      card.append(el("div", { class: "insight" },
        el("div", { class: "insight-top" }, el("span", { class: "sev healthy", text: "HEALTHY" }), el("span", { text: (ins && ins.summary) || "All monitored hardware metrics look healthy." }))));
      return card;
    }
    ins.alerts.forEach((a) => {
      card.append(el("div", { class: "insight" },
        el("div", { class: "insight-top" }, el("span", { class: `sev ${a.severity}`, text: a.severity }), el("span", { text: `${a.title} · ${a.metric}` })),
        el("p", { class: "insight-msg", text: `${a.reason} ${a.recommendation}` })));
    });
    return card;
  }

  function sourceModeLabel(source) {
    const s = state.status;
    if (source === "live") return s && s.in_docker ? "DOCKER VM" : (s && s.in_wsl ? "WSL" : "LIVE HOST");
    return s && s.hosted ? "HOSTED DEMO" : "SAMPLE DATA";
  }

  function buildExportReport(payload) {
    const t = (payload && payload.tools) || {};
    const pick = (k) => {
      const r = t[k];
      if (!r) return null;
      return r.ok ? r.data : { unavailable: r.error || "unavailable", hint: r.hint || null };
    };
    return {
      exported_at: payload && payload.generated_at ? new Date(payload.generated_at * 1000).toISOString() : new Date().toISOString(),
      source: payload ? payload.source : null,
      source_mode: sourceModeLabel(payload && payload.source),
      label: payload ? payload.label : null,
      host_os: (state.status && state.status.host_os) || null,
      environment: (state.status && state.status.environment) || null,
      hardware: {
        system: pick("get_system_info"),
        cpu: pick("get_cpu_info"),
        memory: pick("get_memory_info"),
        storage: pick("get_storage_info"),
        gpu: pick("get_gpu_info"),
        network: pick("get_network_hardware"),
        battery: pick("get_battery_info"),
      },
      insights: (payload && payload.insights) || null,
    };
  }

  function formatSpecsText(payload) {
    const rep = buildExportReport(payload);
    const hw = rep.hardware;
    const na = (v) => (v === null || v === undefined || v === "" ? "Not available" : String(v));
    const out = [
      `Hardware Assistant Report (${rep.source_mode}${rep.label ? " · " + rep.label : ""})`,
      `Collected: ${rep.exported_at}`,
      `Host OS: ${na(rep.host_os)}`,
    ];
    for (const s of SECTIONS) {
      out.push("", `[${s.title.toUpperCase()}]`);
      const r = payload && payload.tools && payload.tools[s.tool];
      if (!r || !r.ok) { out.push(`Unavailable: ${(r && r.error) || "no data"}`); continue; }
      try {
        s.rows(r.data).forEach(([k, v]) => { if (v !== null && v !== undefined && v !== "") out.push(`${k}: ${v}`); });
      } catch (_) { out.push("Unavailable"); }
    }
    if (rep.insights && rep.insights.alerts) {
      out.push("", "[SMART INSIGHTS]");
      if (!rep.insights.alerts.length) out.push(rep.insights.summary);
      else rep.insights.alerts.forEach((a) => out.push(`[${a.severity.toUpperCase()}] ${a.title} (${a.metric}): ${a.reason} ${a.recommendation}`));
    }
    return out.join("\n");
  }

  function flashActionMsg(msg) {
    const elMsg = $("hw-action-msg"); if (!elMsg) return;
    elMsg.textContent = msg;
    setTimeout(() => { if ($("hw-action-msg").textContent === msg) $("hw-action-msg").textContent = ""; }, 2200);
  }

  function renderHardware(payload) {
    const body = $("hw-body"); body.replaceChildren();
    state.lastHardware = payload;
    if ($("hw-actions")) $("hw-actions").hidden = false;
    if (payload.health_score) body.append(buildHealthScoreCard(payload.health_score));
    body.append(buildLiveMonitorCard());
    if (payload.insights) body.append(buildInsightsCard(payload.insights));
    if (payload.root_cause) body.append(buildRootCauseCard(payload.root_cause));
    if (payload.upgrades) body.append(buildUpgradesCard(payload.upgrades));
    body.append(buildBenchmarkCard(payload.benchmark || null, payload.source));
    const cpuR = payload.tools && payload.tools.get_cpu_info;
    if (cpuR && cpuR.ok && cpuR.data && cpuR.data.usage_percent != null) {
      state.cpuHistory.push(cpuR.data.usage_percent);
      if (state.cpuHistory.length > 20) state.cpuHistory.shift();
    }
    for (const s of SECTIONS) body.append(buildCard(s, payload.tools[s.tool]));
    const src = state.status && state.status.sources.find((x) => x.id === payload.source);
    const isLive = payload.source === "live";
    const badge = $("hw-badge");
    badge.hidden = false;
    badge.dataset.kind = isLive ? "live" : "sample";
    badge.textContent = sourceModeLabel(payload.source);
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
    setBusyAsk(state.busy);
  }
  const setBusyAsk = (b) => document.querySelectorAll(".ask").forEach((x) => (x.disabled = b));

  async function loadHardware(fresh = false, scrollToChat = false) {
    const btn = $("refresh"); btn.disabled = true; btn.textContent = "Reading…";
    if (fresh || !$("hw-body").querySelector(".card")) $("hw-body").replaceChildren(...[0, 1, 2, 3].map(() => el("div", { class: "skeleton" })));
    try {
      renderHardware(await api(`/api/hardware?source=${encodeURIComponent(state.source)}${fresh ? "&fresh=true" : ""}`));
      syncCpuPolling();
      if (scrollToChat) {
        switchTab("chat");
        const chatEl = $("chat");
        if (chatEl && typeof chatEl.scrollIntoView === "function") chatEl.scrollIntoView({ behavior: "smooth", block: "start" });
        if (!state.busy && q() && !q().disabled) q().focus({ preventScroll: true });
      }
    }
    catch (e) {
      const retry = el("button", { type: "button", class: "ghost", text: "Try again" }); retry.onclick = () => loadHardware(true, scrollToChat);
      $("hw-body").replaceChildren(el("p", { class: "muted", text: e.message }), retry);
      $("hw-label").textContent = "Couldn't read hardware";
    } finally { btn.disabled = false; btn.textContent = "Read hardware"; }
  }

  function stopCpuPolling() {
    if (state.cpuTimer) { clearInterval(state.cpuTimer); state.cpuTimer = null; }
  }
  function stopLiveMonitoring() {
    state.monitorActive = false;
    if (state.monitorTimer) { clearInterval(state.monitorTimer); state.monitorTimer = null; }
    const btn = $("monitor-toggle"), st = $("monitor-status");
    if (btn) btn.textContent = "Start";
    if (st) { st.className = "sev info"; st.textContent = "PAUSED"; }
  }
  async function pollLiveOnce() {
    if (!state.monitorActive || state.monitorInFlight || document.visibilityState === "hidden") return;
    state.monitorInFlight = true;
    const errEl = $("monitor-err");
    try {
      const res = await api(`/api/live?source=${encodeURIComponent(state.source)}`, {}, 8000);
      if (!state.monitorActive) return;
      state.lastLiveMetrics = res.metrics || null;
      state.lastMonitorAt = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
      if (errEl) errEl.hidden = true;
      const cur = $("live-monitor-card");
      if (cur) cur.replaceWith(buildLiveMonitorCard());
      if (res.cpu && res.cpu.ok && res.cpu.data) {
        if (res.cpu.data.usage_percent != null) {
          state.cpuHistory.push(res.cpu.data.usage_percent);
          if (state.cpuHistory.length > 20) state.cpuHistory.shift();
        }
        const cpuCard = $("hw-body").querySelector('[data-tool="get_cpu_info"]');
        const cpuSec = SECTIONS.find((x) => x.tool === "get_cpu_info");
        if (cpuCard && cpuSec) cpuCard.replaceWith(buildCard(cpuSec, res.cpu));
      }
    } catch (e) {
      if (errEl) { errEl.textContent = e.message || "Polling failed"; errEl.hidden = false; }
    } finally {
      state.monitorInFlight = false;
    }
  }
  function startLiveMonitoring() {
    if (state.monitorTimer) { clearInterval(state.monitorTimer); state.monitorTimer = null; }
    state.monitorActive = true;
    const btn = $("monitor-toggle"), st = $("monitor-status");
    if (btn) btn.textContent = "Stop";
    if (st) { st.className = "sev healthy"; st.textContent = "ACTIVE"; }
    pollLiveOnce();
    state.monitorTimer = setInterval(pollLiveOnce, state.monitorIntervalMs);
  }
  function syncCpuPolling() {
    stopCpuPolling();
    if (state.source !== "live") { stopLiveMonitoring(); return; }
  }

  /* ---------- setup & controls ---------- */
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
      s.sources.filter((x) => x.id !== "demo_noroot").forEach((x) => { const o = el("option", { value: x.id, text: x.label, title: x.description }); if (!x.available) { o.disabled = true; o.text += ` (${x.reason || "unavailable"})`; } src.append(o); });
      s.engines.forEach((x) => {
        const o = el("option", { value: x.id, text: ENGINE_OPTION_LABEL[x.id] || x.label });
        if (x.available === false) { o.disabled = true; o.text += ` (${x.reason || "unavailable"})`; }
        eng.append(o);
      });
      state.source = s.default_source; src.value = state.source; eng.value = state.engine; $("q").maxLength = s.max_message_chars || 500;
      const restart = (why) => { const had = !!log().querySelector(".msg"); newChat(false); if (had) addSystem(`${why}. Started a new conversation.`); };
      src.onchange = () => { state.source = src.value; state.cpuHistory = []; stopCpuPolling(); restart(`Switched to “${src.selectedOptions[0].text}”`); loadHardware(); };
      eng.onchange = () => { state.engine = eng.value; restart(`Response Mode: ${eng.selectedOptions[0].text}`); };
      SUGGESTIONS.forEach((t) => { const b = el("button", { type: "button", text: t }); b.onclick = () => ask(t); $("suggest").append(b); });
      setBusy(false); loadHardware();
    } catch (e) {
      banner(e.message, () => location.reload());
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
  $("refresh").addEventListener("click", () => loadHardware(true, true));
  if ($("copy-hw")) $("copy-hw").addEventListener("click", async () => {
    if (!state.lastHardware) return;
    try {
      await navigator.clipboard.writeText(formatSpecsText(state.lastHardware));
      flashActionMsg("Specs copied");
    } catch (_) {
      flashActionMsg("Copy failed");
    }
  });
  document.querySelectorAll(".tabs button").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));
  window.addEventListener("pagehide", () => { stopCpuPolling(); stopLiveMonitoring(); });
  window.addEventListener("offline", () => banner("You're offline. Messages will fail until the connection is back.", null, "net"));
  window.addEventListener("online", () => clearBanner("net"));

  init();
})();
