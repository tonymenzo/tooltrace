/* tooltrace viewer. One script, no library, no build step.

   TooltraceViewer.mount(element, {data} | {url}, options) -> handle

   The viewer lives inside `element`, at whatever size that is, under one
   root class (`tooltrace`). It defines one global (`TooltraceViewer`), adds
   no inline script, style attribute or handler attribute, uses no eval, and
   `handle.destroy()` removes everything it added. See docs/EMBEDDING.md.

   The design is tooltrace's own; the typeface and the shapes of its boxes,
   graph nodes and edges are hylo's. */
(function (global) {
"use strict";

const SVGNS = "http://www.w3.org/2000/svg";
const HEAD_CHARS = 2048;      // a result's recorded head (docs/FORMAT.md)
const CHUNK = 40;             // sequence items created per step
const ROW_H = 26;             // a file row
const SHELL = new Set(["Bash", "shell", "exec_command", "local_shell", "shell_command", "unified_exec", "container.exec"]);

// ── small helpers ──────────────────────────────────────────────────────
function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  if (attrs) for (const k in attrs) {
    const v = attrs[k];
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k === "style") for (const p in v) el.style.setProperty(p, v[p]);
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat(3)) if (c != null && c !== false) el.append(c instanceof Node ? c : String(c));
  return el;
}
function s(tag, attrs, ...children) {
  const el = document.createElementNS(SVGNS, tag);
  if (attrs) for (const k in attrs) { const v = attrs[k]; if (v == null) continue; if (k === "text") el.textContent = v; else el.setAttribute(k, v); }
  for (const c of children.flat()) if (c) el.append(c);
  return el;
}
function push(m, k, v) { let l = m.get(k); if (!l) m.set(k, l = []); l.push(v); }
function tparse(v) { if (v == null) return null; if (typeof v === "number") return v; const t = Date.parse(v); return isNaN(t) ? null : t / 1000; }
function txt(v) { return v == null ? "" : typeof v === "string" ? v : JSON.stringify(v, null, 2); }
function oneLine(v) { return txt(v).replace(/\s+/g, " ").trim(); }
function clip(v, n) { v = String(v ?? ""); return v.length > n ? v.slice(0, n - 1) + "…" : v; }
function base(p) { return String(p || "").split("/").pop(); }
function num(n) { return Number(n || 0).toLocaleString("en-US"); }
function plural(n, w) { return `${num(n)} ${w}${n === 1 ? "" : "s"}`; }
function fmtBytes(b) { if (b == null) return "—"; const u = ["B", "kB", "MB", "GB", "TB"]; let i = 0, v = b; while (v >= 1000 && i < 4) { v /= 1000; i++; } return (i ? v.toFixed(v < 10 ? 1 : 0) : v) + " " + u[i]; }
function fmtDur(x) { if (x == null || isNaN(x)) return ""; if (x < 1) return Math.round(x * 1000) + " ms"; if (x < 60) return x.toFixed(x < 10 ? 1 : 0) + " s"; const m = Math.floor(x / 60), r = Math.round(x % 60); if (m < 60) return m + " min " + String(r).padStart(2, "0") + " s"; return Math.floor(m / 60) + " h " + String(m % 60).padStart(2, "0") + " min"; }
function fmtShort(x) { if (x < 60) return Math.round(x) + " s"; const m = Math.floor(x / 60); return m < 60 ? m + " min" : Math.floor(m / 60) + " h " + String(m % 60).padStart(2, "0"); }
function fmtOffset(d) { d = Math.max(0, d); const hh = Math.floor(d / 3600), mm = Math.floor(d % 3600 / 60), ss = Math.floor(d % 60); return "+" + (hh ? hh + ":" + String(mm).padStart(2, "0") : mm) + ":" + String(ss).padStart(2, "0"); }
function fmtAbs(t) { return t == null ? "" : new Date(t * 1000).toISOString().replace("T", " ").replace(/\.\d+Z$/, " UTC"); }
function fmtClock(t) { return t == null ? "" : new Date(t * 1000).toISOString().slice(11, 19) + " UTC"; }
function shortModel(m) { return String(m || "").replace(/^claude-/, ""); }
function cmdText(c) { let t = String(c || "").trim(); for (let i = 0; i < 3; i++) { const m = t.match(/^cd\s+("[^"]*"|'[^']*'|\S+)\s*(&&|;)\s*/); if (!m) break; t = t.slice(m[0].length); } return t; }
function tailPath(p, n) { p = String(p || ""); return p.length > n ? "…" + p.slice(-(n - 1)) : p; }
function valStr(v) { if (typeof v === "string") return v; const flat = JSON.stringify(v); return flat.length <= 100 ? flat : JSON.stringify(v, null, 1); }
function pretty(text) {
  const t = (text || "").trim();
  if ((t.startsWith("{") || t.startsWith("[")) && t.length < 400000) { try { return JSON.stringify(JSON.parse(t), null, 2); } catch (_) { /* a cut head is not JSON */ } }
  return text || "";
}

// ── mount ──────────────────────────────────────────────────────────────
function mount(el, source, options) {
  if (!(el instanceof Element)) throw new TypeError("TooltraceViewer.mount: the first argument is an element");
  options = Object.assign({}, options);
  const ac = new AbortController();
  const root = h("div", { class: "tooltrace" + (options.tokens === "host" ? " tt-host-tokens" : "") + (options.page ? " tt-page" : "") + (options.bar === "sub" ? " tt-subbar" : "") });
  let inst = null, dead = false;
  const state = { tab: "agents", agent: null, open: new Set(), prov: null, file: null, tools: false };
  const handle = {
    element: root,
    /** Open a node: c-…, cmd-…, ag-…, m-…, f-<sha256 prefix>, or a tab's name. False when the trace has none. */
    open(id) { return inst ? inst.go(String(id || "").replace(/^#/, ""), { silent: true }) : false; },
    /** "dark" (the default), "light", or "auto" (follow the system). */
    setTheme(t) { if (t === "light" || t === "auto") root.dataset.theme = t; else delete root.dataset.theme; if (inst) inst.themeChanged(); },
    /** Show other data (a session still running), keeping the tab, the agent and what is open. */
    setData(data) { if (dead) return; if (inst) inst.dispose(); inst = create(root, data || {}, options, state, ac.signal); },
    /** Remove the viewer and every listener it added. */
    destroy() { if (dead) return; dead = true; ac.abort(); if (inst) inst.dispose(); inst = null; root.remove(); },
    ready: null,
  };
  if (options.theme) handle.setTheme(options.theme);
  el.append(root);
  source = source || {};
  if (source.data) { handle.setData(source.data); handle.ready = Promise.resolve(handle); }
  else if (source.url) {
    root.append(h("div", { class: "tt-empty tt-loading", text: "Loading the trace" }));
    handle.ready = fetch(source.url, { signal: ac.signal, credentials: "same-origin" })
      .then(r => { if (!r.ok) throw new Error(`${r.status} ${r.statusText}`); return r.json(); })
      .then(d => { handle.setData(d); return handle; })
      .catch(err => { if (!dead) root.replaceChildren(h("div", { class: "tt-empty tt-error", text: `The trace could not be loaded: ${err.message}` })); throw err; });
    handle.ready.catch(() => {});
  } else { handle.setData({}); handle.ready = Promise.resolve(handle); }
  return handle;
}

// ── one viewer over one set of data ────────────────────────────────────
function create(root, D, O, S, mountSignal) {
  const ac = new AbortController();
  mountSignal.addEventListener("abort", () => ac.abort(), { signal: ac.signal });
  const on = (target, type, fn, opts) => target.addEventListener(type, fn, Object.assign({ signal: ac.signal }, opts));
  const timers = new Set();
  const later = (fn, ms) => { const t = setTimeout(() => { timers.delete(t); fn(); }, ms); timers.add(t); return t; };
  const observers = [];

  // data and indexes
  const META = D.meta || {}, NODES = D.nodes || [], EDGES = D.edges || [];
  const FILES = D.files || { dirs: [], rows: [] };
  const byId = new Map(), outE = new Map(), inE = new Map();
  for (const n of NODES) { byId.set(n.id, n); n._t0 = tparse(n.ts_start || n.ts); n._t1 = tparse(n.ts_end) ?? n._t0; }
  for (const e of EDGES) { push(outE, e.from, e); push(inE, e.to, e); }
  const byTime = (a, b) => (a._t0 ?? 0) - (b._t0 ?? 0);
  const agents = NODES.filter(n => n.kind === "agent");
  const acts = NODES.filter(n => n.kind === "call" || n.kind === "command").sort(byTime);
  const msgs = NODES.filter(n => n.kind === "message").sort(byTime);
  const childCalls = new Map();
  // the calls a script made, by the command that ran the script
  const ranCalls = new Map();
  const fromScript = n => n.kind === "call" && n.origin && n.origin.kind === "script";
  const scriptName = n => { const p = n.origin && n.origin.script; return p ? String(p).split("/").pop() : "a script"; };
  for (const n of acts) if (n.kind === "call" && n.parent && byId.has(n.parent)) push(childCalls, n.parent, n);
  for (const n of acts) if (fromScript(n) && n.ran_by && byId.has(n.ran_by)) push(ranCalls, n.ran_by, n);
  const FROWS = (FILES.rows || []).map((r, i) => ({ i, path: (FILES.dirs[r[0]] ? FILES.dirs[r[0]] + "/" : "") + r[1], bytes: r[2], sha: r[3], mtime: r[4], origin: r[5], gen: r[6], basis: r[7], node: r[8], copied: !!r[9], present: !!r[10], before: !!r[11], red: !!r[12] }));
  const rowsByNode = new Map(), rowsByGen = new Map(), rowByPath = new Map();
  for (const r of FROWS) { if (r.node) push(rowsByNode, r.node, r); if (r.gen) push(rowsByGen, r.gen, r); if (r.present) rowByPath.set(r.path, r); }
  let T0 = null, T1 = null;
  for (const n of NODES) if (n._t0 != null) { T0 = T0 == null ? n._t0 : Math.min(T0, n._t0); T1 = T1 == null ? n._t1 : Math.max(T1, n._t1); }
  if (T0 == null) { T0 = 0; T1 = 1; }
  if (T1 <= T0) T1 = T0 + 1;

  // the agent tree in spawn order, and what each agent did
  const kids = new Map(), depth = new Map(), order = [];
  const visible = agents.filter(a => a.id !== "@system");
  for (const a of visible) push(kids, a.parent && byId.has(a.parent) && a.parent !== a.id ? a.parent : null, a);
  for (const l of kids.values()) l.sort((x, y) => (x.external ? 0 : 1) - (y.external ? 0 : 1) || (x._t0 ?? 9e15) - (y._t0 ?? 9e15));
  (function walk(p, d) { for (const a of kids.get(p) || []) { if (depth.has(a.id)) continue; depth.set(a.id, d); order.push(a); walk(a.id, d + 1); } })(null, 0);
  const loose = visible.filter(a => !depth.has(a.id));   // parents that form a cycle
  for (const a of loose) { depth.set(a.id, 0); order.push(a); }
  const stats = new Map(agents.map(a => [a.id, { calls: 0, cmds: 0, tools: 0, failed: 0, inN: 0, outN: 0 }]));
  for (const n of acts) { const st = stats.get(n.agent); if (!st) continue; n.kind === "call" ? st.calls++ : n.builtin ? st.tools++ : st.cmds++; if (isFail(n)) st.failed++; }
  for (const m of msgs) { if (m.event === "spawn") continue; stats.get(m.from) && stats.get(m.from).outN++; stats.get(m.to) && stats.get(m.to).inN++; }

  // an agent with no end recorded was last seen at its last call, command or message
  for (const a of agents) if (!a.ts_end && a._t0 != null) {
    let last = a._t0;
    for (const n of acts) if (n.agent === a.id && n._t1 > last) last = n._t1;
    for (const m of msgs) if ((m.from === a.id || m.to === a.id) && m._t0 > last) last = m._t0;
    a._t1 = last;
  }

  function label(id) { const a = byId.get(id); return a ? (a.label || id) : (id || "?"); }
  function isFail(n) { return n.ok === false && !n.pending; }
  function isShell(n) { return SHELL.has(n.tool); }
  function itemKind(n) { return n.kind === "message" ? "message" : n.kind === "call" ? "call" : n.builtin ? "harness" : "shell"; }
  function agentStart(id) { const a = byId.get(id); return a && a._t0 != null ? a._t0 : T0; }
  function off(t, from) { return t == null ? "" : fmtOffset(t - (from ?? T0)); }
  function agentState(a) {
    if (a.external) return ["human", "ext"];
    if (a.ts_end || a.terminated) return ["ended", "ended"];
    return META.live ? ["running", "live"] : ["no end recorded", "open"];
  }
  function fileEdges(n) { return (outE.get(n.id) || []).filter(e => (e.kind === "used" || e.kind === "generated") && byId.has(e.to)); }
  function bodyText(m) {
    if (m.event === "spawn") return m.initial_message || "";
    const b = m.body;
    if (b && typeof b === "object") return b.note && typeof b.note === "string" ? b.note : Object.entries(b).map(([k, v]) => `${k}: ${valStr(v)}`).join("\n");
    return txt(b);
  }

  // ── skeleton ─────────────────────────────────────────────────────────
  const $ = {};
  const uid = "tt" + Math.random().toString(36).slice(2, 8);   // SVG markers are referenced by id
  const title = O.title || META.title || META.session || "trace";
  // The top bar's tabs are lowercase, as in hylo's; titles inside a view are capitalised.
  const TABS = [["agents", "agents"], ["prov", "provenance"], ["timeline", "timeline"], ["files", "files"]];
  $.tabs = h("nav", { class: "tt-tabs", role: "tablist", "aria-label": "View" }, TABS.map(([k, t], i) =>
    h("button", { type: "button", role: "tab", "data-tab": k, title: `${t} (${i + 1})`, text: t, onclick: () => setTab(k) })));
  $.stats = h("span", { class: "tt-stats" });
  $.notesBtn = h("button", { type: "button", class: "tt-ghost tt-warnbtn", "aria-haspopup": "dialog", "aria-expanded": "false", hidden: true });
  $.runBtn = h("button", { type: "button", class: "tt-ghost", "aria-haspopup": "dialog", "aria-expanded": "false", title: "The run: harness, models, toolkits, span, files, failures", text: "Run" });
  $.findIn = O.find === false ? null : h("input", { type: "search", class: "tt-input tt-find-in", placeholder: "Find an agent, call or id", title: "Find an agent by name, calls by tool, anything by its id (g)",
    role: "combobox", "aria-label": "Find an agent, call or id", "aria-autocomplete": "list", "aria-expanded": "false", "aria-controls": uid + "-find", autocomplete: "off", spellcheck: "false" });
  $.findList = h("div", { class: "tt-findlist", id: uid + "-find", role: "listbox", "aria-label": "Matches", hidden: true });
  $.theme = O.themeToggle ? h("button", { type: "button", class: "tt-ghost", title: "Light or dark theme", "aria-label": "Light or dark theme", text: "◐", onclick: toggleTheme }) : null;
  $.top = h("header", { class: "tt-top" },
    h("div", { class: "tt-bar-left" },
      O.brand === false ? null : [h("span", { class: "tt-mark", "aria-hidden": "true" }), h("span", { class: "tt-wordmark" }, "tool", h("span", { class: "tt-wm-accent", text: "trace" })),
        h("span", { class: "tt-slash", "aria-hidden": "true", text: "/" }), h("span", { class: "tt-title", title, text: title })],
      $.tabs),
    h("div", { class: "tt-bar-right" }, $.findIn, $.stats, $.notesBtn, $.runBtn, $.theme));
  $.notes = h("div", { class: "tt-popover", role: "dialog", "aria-label": "Export notes", hidden: true });
  $.run = h("div", { class: "tt-popover tt-narrow", role: "dialog", "aria-label": "The run", hidden: true });
  $.views = {};
  $.main = h("main", { class: "tt-main" });
  $.tip = h("div", { class: "tt-tip", role: "tooltip", hidden: true });
  root.replaceChildren($.top, $.main, $.notes, $.run, $.findList, $.tip);

  function pane(cls) {
    const body = h("div", { class: "tt-pane-body" });
    return { el: h("section", { class: "tt-pane " + (cls || "") }, body), body };
  }
  function paneTitle(text) { return h("h2", { class: "tt-pane-title", text }); }
  function seg(items, opts) {
    // items: [[value, label, title?]]; opts.multi: each button toggles; else one is chosen
    const el = h("div", { class: "tt-seg" + (opts.multi ? " tt-multi" : ""), role: opts.multi ? "group" : "radiogroup", "aria-label": opts.label });
    const paint = () => { for (const b of el.children) { const onNow = opts.multi ? opts.get().has(b.dataset.v) : String(opts.get()) === b.dataset.v; b.classList.toggle("on", onNow); b.setAttribute(opts.multi ? "aria-pressed" : "aria-checked", onNow ? "true" : "false"); } };
    for (const [v, t, tip] of items) el.append(h("button", { type: "button", role: opts.multi ? null : "radio", "data-v": String(v), title: tip, text: t, onclick: () => { opts.set(String(v)); paint(); } }));
    paint();
    el.paint = paint;
    return el;
  }
  function toggle(text, get, set, swatch) {
    const b = h("button", { type: "button", class: "tt-toggle", role: "switch" }, h("span", { class: "tt-switch", "aria-hidden": "true" }), swatch ? h("span", { class: "tt-swatch tt-sw-" + swatch, "aria-hidden": "true" }) : null, text);
    const paint = () => { b.classList.toggle("on", !!get()); b.setAttribute("aria-checked", get() ? "true" : "false"); };
    on(b, "click", () => { set(!get()); paint(); });
    paint(); b.paint = paint;
    return b;
  }
  function showTip(ev, text) {
    const r = root.getBoundingClientRect();
    $.tip.textContent = text; $.tip.hidden = false;
    const w = $.tip.offsetWidth, hh = $.tip.offsetHeight;
    $.tip.style.left = Math.max(4, Math.min(ev.clientX - r.left + 14, r.width - w - 6)) + "px";
    $.tip.style.top = Math.max(4, Math.min(ev.clientY - r.top + 16, r.height - hh - 6)) + "px";
  }
  function hideTip() { $.tip.hidden = true; }
  function toast(msg) {
    const t = h("div", { class: "tt-toast", role: "status", text: msg });
    root.append(t); later(() => t.remove(), 4000);
  }
  /** A canvas whose world is dragged to pan and wheeled to zoom (shift: pan), with the arrow keys and + and -. */
  function panzoom(canvas, world, v, onChange) {
    const apply = () => { world.style.transform = `translate(${v.x}px,${v.y}px) scale(${v.k})`; if (onChange) onChange(v); };
    let drag = null;
    const pz = {
      v, apply, dragged: false,
      fit(maxK) {
        const cw = canvas.clientWidth || 600, ch = canvas.clientHeight || 400;
        v.k = Math.max(0.25, Math.min(maxK || 1, (cw - 40) / v.w, (ch - 40) / v.h));
        v.x = Math.max(20, (cw - v.w * v.k) / 2); v.y = Math.max(20, (ch - v.h * v.k) / 2) * (v.h * v.k < ch ? 0.6 : 1);
        apply();
      },
      zoom(f, mx, my) { if (mx == null) { mx = canvas.clientWidth / 2; my = canvas.clientHeight / 2; } const k2 = Math.min(2.5, Math.max(0.2, v.k * f)); v.x = mx - (mx - v.x) * (k2 / v.k); v.y = my - (my - v.y) * (k2 / v.k); v.k = k2; apply(); },
    };
    on(canvas, "pointerdown", e => { if (e.button !== 0) return; drag = { x: e.clientX, y: e.clientY, vx: v.x, vy: v.y, moved: false }; });
    on(global, "pointermove", e => { if (!drag) return; const dx = e.clientX - drag.x, dy = e.clientY - drag.y; if (!drag.moved && Math.abs(dx) + Math.abs(dy) < 4) return; drag.moved = true; canvas.classList.add("tt-drag"); v.x = drag.vx + dx; v.y = drag.vy + dy; apply(); });
    on(global, "pointerup", () => { if (drag && drag.moved) { pz.dragged = true; later(() => { pz.dragged = false; }, 0); } drag = null; canvas.classList.remove("tt-drag"); });
    on(canvas, "wheel", e => {
      e.preventDefault();
      const r = canvas.getBoundingClientRect();
      if (e.shiftKey) { v.x -= e.deltaY; v.y -= e.deltaX; apply(); return; }
      pz.zoom(Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.0016)), e.clientX - r.left, e.clientY - r.top);
    }, { passive: false });
    on(canvas, "keydown", e => {
      if (e.target !== canvas) return;
      const d = { ArrowLeft: [40, 0], ArrowRight: [-40, 0], ArrowUp: [0, 40], ArrowDown: [0, -40] }[e.key];
      if (d) { e.preventDefault(); v.x += d[0]; v.y += d[1]; apply(); }
      else if (e.key === "+" || e.key === "=") pz.zoom(1.2); else if (e.key === "-") pz.zoom(1 / 1.2); else if (e.key === "0") pz.fit(1);
    });
    return pz;
  }

  // ── header: the run's facts and the exporter's notes in popovers ─────
  const C = META.counts || {};
  const nAgents = agents.filter(a => !a.external).length;
  const nCalls = C.calls ?? acts.filter(n => n.kind === "call").length;
  const nFailed = C.failed_calls ?? acts.filter(n => n.kind === "call" && isFail(n)).length;
  const nCmds = C.commands ?? acts.filter(n => n.kind === "command").length;
  $.stats.textContent = [plural(nAgents, "agent"), plural(nCalls, "call") + (nFailed ? ` (${num(nFailed)} failed)` : ""), plural(nCmds, "command"), fmtDur(T1 - T0)].join(" · ");
  (function header() {
    const harness = [...new Set(agents.map(a => a.harness).filter(Boolean))].join(", ") || "—";
    const models = [...new Set(agents.map(a => a.model).filter(Boolean))].map(shortModel).join(", ") || "—";
    const kitMap = new Map(); for (const n of acts) if (n.kind === "call" && n.toolkit) { const v = kitMap.get(n.toolkit) || new Set(); if (n.version) v.add(n.version); kitMap.set(n.toolkit, v); }
    const kitStr = [...kitMap].map(([k, v]) => v.size ? `${k}@${[...v].join(", ")}` : `${k} (version not recorded)`).join("; ") || "—";
    const facts = [
      ["State", META.live ? "Running when this was read" : META.complete === false ? "Incomplete (see the notes)" : "Complete"],
      ["Harness", harness], ["Models", models], ["Toolkits", kitStr],
      ["Span", NODES.length ? `${fmtAbs(T0).slice(0, 16)} UTC · ${fmtDur(T1 - T0)}` : "—"],
      ["Agents", num(nAgents)],
      ["Tool calls", num(nCalls) + (nFailed ? ` · ${num(nFailed)} failed` : "") + (C.pending_calls ? ` · ${num(C.pending_calls)} without a result` : "")],
      ["Commands", num(nCmds)],
      ["Files", `${num(C.files ?? FROWS.length)}${C.unknown_origin ? ` · ${num(C.unknown_origin)} of unknown origin` : ""}${C.before_trace ? ` · ${num(C.before_trace)} older than the run` : ""}`],
      ["Record", [META.exporter, META.exported_at ? fmtAbs(tparse(META.exported_at)) : null].filter(Boolean).join(" · ") || "—"],
    ];
    $.stats.title = facts.map(([k, v]) => `${k}: ${v}`).join("\n");
    const failures = acts.filter(isFail);
    const failList = h("ul", { class: "tt-fails" });
    const fill = all => failList.replaceChildren(...failures.slice(0, all ? failures.length : 6).map(n => { const what = n.kind === "call" ? n.tool : oneLine(cmdText(n.command)), why = oneLine(n.error || (n.output && n.output.head) || "failed"); return h("li", null,
      h("button", { type: "button", class: "tt-link", title: what, text: clip(what, 200), onclick: () => { closePops(); go(n.id); } }),
      h("span", { class: "tt-muted", text: label(n.agent) }), h("span", { class: "tt-bad", title: clip(why, 600), text: clip(why, 240) })); }),
      failures.length > 6 ? h("li", { class: "tt-all" }, h("button", { type: "button", class: "tt-more-link", text: all ? "Show fewer" : `Show all ${num(failures.length)}`, onclick: e => { e.stopPropagation(); fill(!all); } })) : "");
    fill(false);
    $.run.replaceChildren(h("dl", { class: "tt-facts" }, facts.flatMap(([k, v]) => [h("dt", { text: k }), h("dd", { text: v })])),
      h("h3", { class: "tt-pop-h", text: `Failures (${num(failures.length)})` }), failures.length ? failList : h("div", { class: "tt-muted", text: "No call or command failed." }));
    const w = META.warnings || [];
    if (w.length || META.complete === false) {
      $.notesBtn.hidden = false;
      $.notesBtn.textContent = (META.live ? "Running · " : META.complete === false ? "Incomplete · " : "") + plural(w.length, "note");
      $.notes.replaceChildren(h("h3", { class: "tt-pop-h", text: "Export notes" }), w.length ? h("ul", { class: "tt-notes" }, w.map(x => h("li", { text: x }))) : h("div", { class: "tt-muted", text: "None." }));
    }
    for (const [btn, box] of [[$.runBtn, $.run], [$.notesBtn, $.notes]]) on(btn, "click", () => { const show = box.hidden; closePops(); box.hidden = !show; btn.setAttribute("aria-expanded", show ? "true" : "false"); });
    on(document, "click", e => { if (!e.target.closest || !e.target.closest(".tt-popover, .tt-ghost")) closePops(); });
  })();
  function closePops() { for (const [btn, box] of [[$.runBtn, $.run], [$.notesBtn, $.notes]]) { box.hidden = true; btn.setAttribute("aria-expanded", "false"); } }

  function toggleTheme() {
    const dark = getComputedStyle(root).colorScheme === "dark";
    if (dark) root.dataset.theme = "light"; else delete root.dataset.theme;
    if (O.page) { if (dark) document.body.dataset.theme = "light"; else delete document.body.dataset.theme; }
    try { localStorage.setItem("tooltrace-theme", dark ? "light" : "dark"); } catch (_) { /* no storage from file:// in some browsers */ }
    themeChanged();
  }
  function themeChanged() { if (S.tab === "timeline") renderTimeline(); }

  // ── agents: the graph ────────────────────────────────────────────────
  // Cards in spawn order, indented by depth; elbows for who spawned whom;
  // arcs on the right for who wrote to whom. The shapes are hylo's graph
  // nodes: a rounded card, a state dot before the name, thin rounded edges.
  const A = { kinds: new Set(["call", "shell", "harness", "message"]), q: "", tool: "", failed: false, items: [], rendered: 0, io: null, sentinel: null, from: T0 };
  const AW = 284, AH = 76, INDENT = 40, VGAP = 20;
  // the tools layer: a chip per tool under a card's facts. A chip's width is
  // reckoned from its text (the face is monospace), so a card's height is
  // known before it is drawn and the layout never measures the page.
  const TOOL_CAP = 8, TCH = 18, TGAP = 4, TCW = 6.6, TOOLS_MIN_K = 0.85;
  const toolsOf = new Map();   // agent -> [[tool, uses, failed]], the most used first
  for (const n of acts) {
    const k = toolKey(n); if (!k || !stats.has(n.agent)) continue;
    let m = toolsOf.get(n.agent); if (!m) toolsOf.set(n.agent, m = new Map());
    const v = m.get(k) || [k, 0, 0]; v[1]++; if (isFail(n)) v[2]++; m.set(k, v);
  }
  for (const [a, m] of toolsOf) toolsOf.set(a, [...m.values()].sort((x, y) => y[1] - x[1] || (x[0] < y[0] ? -1 : 1)));
  const toolRowsCache = new Map();
  const G = { pos: new Map(), view: { x: 20, y: 20, k: 1, w: 100, h: 100 }, tree: true, msg: true, pz: null };
  $.gCards = h("div", { class: "tt-acards" });
  $.gEdges = s("svg", { class: "tt-aedges", "aria-hidden": "true" });
  $.gWorld = h("div", { class: "tt-world" }, $.gEdges, $.gCards);
  $.gCanvas = h("div", { class: "tt-canvas tt-graph-canvas", tabindex: "0", "aria-label": "Agent graph: drag to pan, scroll to zoom" }, $.gWorld);
  $.zPct = h("span", { class: "tt-zpct", text: "100%" });
  $.tree = h("div", { class: "tt-tree", role: "tree", "aria-label": "Agents" });
  const toolsTog = toggle("Tools", () => S.tools, v => { S.tools = v; renderGraph(); renderTree(); fitGraph(); });
  toolsTog.classList.add("tt-keep");   // the list of a narrow container has it too
  toolsTog.title = "The tools each agent called, with how often";
  const graphPane = pane("tt-graph-pane");
  graphPane.body.append(h("div", { class: "tt-bar" }, paneTitle("Agents"),
    toggle("Hierarchy", () => G.tree, v => { G.tree = v; renderGraph(); }, "tree"), toggle("Messages", () => G.msg, v => { G.msg = v; renderGraph(); }, "msg"), toolsTog,
    h("span", { class: "tt-grow" }),
    h("div", { class: "tt-seg tt-zoom" }, h("button", { type: "button", "aria-label": "Zoom out", title: "Zoom out", text: "−", onclick: () => G.pz.zoom(1 / 1.2) }), $.zPct, h("button", { type: "button", "aria-label": "Zoom in", title: "Zoom in", text: "+", onclick: () => G.pz.zoom(1.2) }), h("button", { type: "button", text: "Fit", title: "The whole graph", onclick: () => G.pz.fit(1.1) }))),
    $.gCanvas, $.tree);
  const workPane = pane("tt-seq-pane");
  $.views.agents = h("div", { class: "tt-view tt-v-agents tt-solo", "data-view": "agents" }, graphPane.el, workPane.el);
  G.pz = panzoom($.gCanvas, $.gWorld, G.view, v => { $.zPct.textContent = Math.round(v.k * 100) + "%"; });

  function rounded(pts, r) {
    // a polyline with its corners rounded, as hylo routes its edges
    let d = `M${pts[0][0]},${pts[0][1]}`;
    for (let i = 1; i < pts.length - 1; i++) {
      const [x0, y0] = pts[i - 1], [x1, y1] = pts[i], [x2, y2] = pts[i + 1];
      const a = Math.min(r, Math.hypot(x1 - x0, y1 - y0) / 2), b = Math.min(r, Math.hypot(x2 - x1, y2 - y1) / 2);
      const ux = Math.sign(x1 - x0), uy = Math.sign(y1 - y0), vx = Math.sign(x2 - x1), vy = Math.sign(y2 - y1);
      d += ` L${x1 - ux * a},${y1 - uy * a} Q${x1},${y1} ${x1 + vx * b},${y1 + vy * b}`;
    }
    const e = pts[pts.length - 1];
    return d + ` L${e[0]},${e[1]}`;
  }
  function toolRows(aid) {
    // an agent's chips, packed into rows of the card's width
    let rows = toolRowsCache.get(aid);
    if (rows) return rows;
    const list = toolsOf.get(aid) || [], shown = list.slice(0, TOOL_CAP);
    rows = [];
    let x = 0;
    const put = (item, w) => { if (!rows.length || x + w > AW - 26) { rows.push([]); x = 0; } rows[rows.length - 1].push(item); x += w + TGAP; };
    for (const t of shown) put(t, 21 + (Math.min(t[0].length, 24) + num(t[1]).length) * TCW + (t[2] ? 13 + num(t[2]).length * TCW : 0));
    if (list.length > shown.length) put(list.length - shown.length, 8 + (6 + String(list.length - shown.length).length) * TCW);
    toolRowsCache.set(aid, rows);
    return rows;
  }
  function toolsHeight(aid) { const r = toolRows(aid).length; return r ? 8 + r * TCH + (r - 1) * TGAP : 0; }
  function toolChip(aid, t) {
    if (typeof t === "number") return h("button", { type: "button", class: "tt-tchip tt-tmore", "data-agent": aid, title: "Open this agent: the Tool list has them all", text: `+${t} more` });
    return h("button", { type: "button", class: "tt-tchip" + (t[2] ? " tt-fail" : ""), "data-agent": aid, "data-tool": t[0], "aria-pressed": "false",
      title: `${t[0]}: ${plural(t[1], t[0] === "shell" ? "command" : "call")}${t[2] ? `, ${num(t[2])} failed` : ""}. Show them.` },
      h("span", { class: "tt-tname", text: t[0] }), h("span", { class: "tt-tn", text: num(t[1]) }),
      t[2] ? h("span", { class: "tt-tfail" }, h("i", { class: "tt-dot st-bad", "aria-hidden": "true" }), num(t[2])) : null);
  }
  function openTool(aid, tool) {
    // a chip opens its agent with the work filtered to that tool; the chip of the filter in force clears it
    if (!tool) return openAgent(aid);
    return openAgent(aid, { reset: true, tool: S.agent === aid && A.tool === tool ? "" : tool });
  }
  function markTools() {
    for (const box of [$.gCards, $.tree]) for (const c of box.querySelectorAll(".tt-tchip[data-tool]")) {
      const onNow = c.dataset.agent === S.agent && !!A.tool && c.dataset.tool === A.tool;
      c.classList.toggle("on", onNow); c.setAttribute("aria-pressed", onNow ? "true" : "false");
    }
  }
  function agentCard(a, p) {
    const st = stats.get(a.id) || {}, [stateText, stateCls] = agentState(a);
    const sub = a.external ? "the request" : [shortModel(a.model), a.engine].filter(Boolean).join(" · ") || a.id;
    return h("button", { type: "button", class: "tt-acard tt-" + stateCls + (S.agent === a.id ? " sel" : ""), "data-id": a.id, "aria-pressed": S.agent === a.id ? "true" : "false",
      style: { left: p.x + "px", top: p.y + "px", width: AW + "px", height: p.h + "px", "padding-bottom": p.h > AH ? 7 + p.h - AH + "px" : null }, title: `${a.label || a.id} (${a.id})` },
      h("span", { class: "tt-a-top" }, h("span", { class: "tt-dot st-" + stateCls, "aria-hidden": "true" }), h("span", { class: "tt-a-name", text: a.label || a.id }), h("span", { class: "tt-a-state", text: stateText })),
      h("span", { class: "tt-a-sub", text: sub }),
      a.external ? h("span", { class: "tt-a-stats" }, h("span", { text: plural(st.outN, "message") }))
        : h("span", { class: "tt-a-stats" },
          h("span", null, h("i", { class: "tt-sq tt-sq-call", "aria-hidden": "true" }), `${num(st.calls)} calls`),
          h("span", null, h("i", { class: "tt-sq tt-sq-shell", "aria-hidden": "true" }), `${num(st.cmds)} shell`),
          st.failed ? h("span", { class: "tt-bad", text: `${num(st.failed)} failed` }) : null,
          a._t0 != null && a._t1 > a._t0 ? h("span", { class: "tt-a-dur", text: fmtShort(a._t1 - a._t0) }) : null),
      st.inN + st.outN ? h("span", { class: "tt-a-badge", title: `${st.inN} received, ${st.outN} sent`, text: `↓${st.inN} ↑${st.outN}` }) : null);
  }
  function renderGraph() {
    G.pos.clear();
    let y = 0;
    for (const a of order) { const d = depth.get(a.id), ht = AH + (S.tools ? toolsHeight(a.id) : 0); G.pos.set(a.id, { x: d * INDENT + (d ? 20 : 0), y, h: ht }); y += ht + VGAP + (a.external ? 10 : 0); }
    let right = 0; for (const p of G.pos.values()) right = Math.max(right, p.x + AW);
    const svg = $.gEdges;
    svg.textContent = "";
    svg.append(s("defs", null, s("marker", { id: uid + "-arr", viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 6.5, markerHeight: 6.5, orient: "auto-start-reverse" }, s("path", { class: "tt-arrow", d: "M0,1 L10,5 L0,9 z" }))));
    if (G.tree) {
      for (const a of order) {
        const p = a.parent && G.pos.get(a.parent), q = G.pos.get(a.id);
        if (!p || !q) continue;
        const x = p.x + 18;
        svg.append(s("path", { class: "tt-e-tree", d: rounded([[x, p.y + p.h], [x, q.y + AH / 2], [q.x, q.y + AH / 2]], 10) }));
      }
      const user = order.find(a => a.id === "@user"), top = order.find(a => !a.external && !(a.parent && G.pos.has(a.parent)));
      if (user && top) { const p = G.pos.get(user.id), q = G.pos.get(top.id); svg.append(s("path", { class: "tt-e-tree tt-e-user", d: `M${p.x + 18},${p.y + p.h} L${q.x + 18},${q.y}` })); }
    }
    let lanes = 0;
    if (G.msg) {
      // one arc per pair of agents, on the right, with the count and an arrowhead for each direction used
      const pairs = new Map();
      for (const m of msgs) {
        if (m.event === "spawn" || !G.pos.has(m.from) || !G.pos.has(m.to) || m.from === m.to) continue;
        const [a, b] = G.pos.get(m.from).y <= G.pos.get(m.to).y ? [m.from, m.to] : [m.to, m.from];
        const v = pairs.get(a + "|" + b) || { a, b, down: 0, up: 0 }; m.from === a ? v.down++ : v.up++; pairs.set(a + "|" + b, v);
      }
      const list = [...pairs.values()].sort((u, w) => (G.pos.get(u.b).y - G.pos.get(u.a).y) - (G.pos.get(w.b).y - G.pos.get(w.a).y));
      lanes = list.length;
      list.forEach((pr, lane) => {
        const p = G.pos.get(pr.a), q = G.pos.get(pr.b), n = pr.down + pr.up;
        const y1 = p.y + AH / 2 + 7, y2 = q.y + AH / 2 - 7, bx = right + 22 + lane * 18;
        const path = s("path", { class: "tt-e-msg", "stroke-width": Math.min(2.4, 1 + Math.log2(n) * 0.35), d: rounded([[p.x + AW, y1], [bx, y1], [bx, y2], [q.x + AW, y2]], 10),
          "marker-end": pr.down ? `url(#${uid}-arr)` : null, "marker-start": pr.up ? `url(#${uid}-arr)` : null });
        path.append(s("title", { text: `${label(pr.a)} → ${label(pr.b)}: ${pr.down}; ${label(pr.b)} → ${label(pr.a)}: ${pr.up}` }));
        const text = String(n), w = text.length * 6.4 + 12, ly = (y1 + y2) / 2;
        svg.append(path, s("g", { class: "tt-e-badge", transform: `translate(${bx - w / 2},${ly - 8})` }, s("rect", { width: w, height: 16, rx: 8 }), s("text", { x: w / 2, y: 11.5, "text-anchor": "middle", text })));
      });
    }
    const dims = { w: right + (lanes ? 30 + lanes * 18 : 0), h: Math.max(AH, y - VGAP) };
    svg.setAttribute("width", dims.w); svg.setAttribute("height", dims.h);
    // a card's chips are beside it in the document, over its lower part: a button holds no buttons
    $.gCards.replaceChildren(...order.flatMap(a => {
      const p = G.pos.get(a.id);
      return p.h > AH ? [agentCard(a, p), h("div", { class: "tt-atools", role: "group", "aria-label": `Tools ${a.label || a.id} called`, style: { left: p.x + 13 + "px", top: p.y + AH + "px", width: AW - 26 + "px" } },
        toolRows(a.id).map(r => h("div", { class: "tt-trow" }, r.map(t => toolChip(a.id, t)))))] : [agentCard(a, p)];
    }));
    markTools();
    if (!order.length) $.gCards.append(h("div", { class: "tt-empty tt-graph-empty", text: "No agents in this trace." }));
    G.view.w = dims.w; G.view.h = dims.h;
  }
  on($.gCards, "click", e => {
    if (G.pz.dragged) return;
    const t = e.target.closest(".tt-tchip"); if (t) { openTool(t.dataset.agent, t.dataset.tool); return; }
    const c = e.target.closest(".tt-acard"); if (c) openAgent(c.dataset.id);
  });
  on($.tree, "click", e => { const t = e.target.closest(".tt-tchip"); if (t) openTool(t.dataset.agent, t.dataset.tool); });
  function fitGraph() {
    // The whole graph, as large as fits. With the tools drawn the cards are tall, and a long
    // run would shrink past reading: it stops at a size that reads and starts from the top.
    G.pz.fit(1);
    const v = G.view, cw = $.gCanvas.clientWidth || 600;
    const k = Math.min(TOOLS_MIN_K, (cw - 40) / v.w);
    if (S.tools && v.k < k) { v.k = k; v.x = Math.max(20, (cw - v.w * k) / 2); v.y = 20; G.pz.apply(); }
  }
  let refitT = 0;
  function refitGraph() { clearTimeout(refitT); requestAnimationFrame(fitGraph); refitT = later(fitGraph, 240); }
  function markSelected() {
    for (const c of $.gCards.querySelectorAll(".tt-acard")) { const sel = c.dataset.id === S.agent; c.classList.toggle("sel", sel); c.setAttribute("aria-pressed", sel ? "true" : "false"); }
    for (const c of $.tree.querySelectorAll(".tt-node")) {
      const sel = c.dataset.id === S.agent; c.classList.toggle("sel", sel); c.setAttribute("aria-selected", sel ? "true" : "false");
      if (sel && $.tree.clientHeight) { const r = c.getBoundingClientRect(), t = $.tree.getBoundingClientRect(); if (r.top < t.top) $.tree.scrollTop -= t.top - r.top + 4; else if (r.bottom > t.bottom) $.tree.scrollTop += r.bottom - t.bottom + 4; }
    }
    markTools();
  }
  function closeAgent(silent) {
    S.agent = null; $.seq = null; $.q = null;
    if (A.io) { A.io.disconnect(); A.io = null; }
    $.views.agents.classList.add("tt-solo");
    workPane.body.textContent = "";
    markSelected(); refitGraph();
    if (!silent) notify(null);
  }

  // the same agents as a list, which a narrow container shows in place of the graph
  function agentNode(a) {
    const st = stats.get(a.id) || {}, [stateText, stateCls] = agentState(a);
    const sub = a.external ? plural(st.outN, "message")
      : [plural(st.calls, "call"), `${num(st.cmds)} shell`, shortModel(a.model) || a.engine || a.id].join(" · ");
    return h("button", { type: "button", class: "tt-node" + (S.agent === a.id ? " sel" : ""), role: "treeitem", "data-id": a.id, "aria-selected": S.agent === a.id ? "true" : "false", title: a.id, onclick: () => openAgent(a.id) },
      h("span", { class: "tt-node-l1" }, h("span", { class: "tt-dot st-" + stateCls, "aria-hidden": "true" }), h("span", { class: "tt-node-name", text: a.label || a.id }),
        st.failed ? h("span", { class: "tt-bad", text: `${num(st.failed)} failed` }) : null,
        h("span", { class: "tt-node-state", text: stateText })),
      h("span", { class: "tt-node-l2" }, h("span", { class: "tt-node-sub", text: sub }),
        a._t0 != null && a._t1 > a._t0 && !a.external ? h("span", { class: "tt-node-dur", text: fmtDur(a._t1 - a._t0) }) : null));
  }
  function nodeTools(a) {
    const rows = S.tools ? toolRows(a.id) : [];
    return rows.length ? h("div", { class: "tt-ntools", role: "group", "aria-label": `Tools ${a.label || a.id} called` }, rows.flat().map(t => toolChip(a.id, t))) : null;
  }
  function renderTree() {
    const done = new Set();
    const build = parent => (kids.get(parent) || []).filter(a => !done.has(a.id)).map(a => {
      done.add(a.id);
      const below = build(a.id);
      return h("div", { class: "tt-branch", role: "none" }, agentNode(a), nodeTools(a), below.length ? h("div", { class: "tt-kids", role: "group" }, below) : null);
    });
    const top = build(null).concat(loose.filter(a => !done.has(a.id)).map(a => h("div", { class: "tt-branch", role: "none" }, agentNode(a), nodeTools(a))));
    $.tree.replaceChildren(...(top.length ? top : [h("div", { class: "tt-empty", text: "No agents in this trace." })]));
    markTools();
  }
  on($.tree, "keydown", e => {
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    const list = [...$.tree.querySelectorAll(".tt-node")], i = list.indexOf(document.activeElement);
    const next = list[i + (e.key === "ArrowDown" ? 1 : -1)];
    if (next) { e.preventDefault(); next.focus(); }
  });

  // ── agents: one agent's work in order ────────────────────────────────
  function agentItems(aid) {
    const items = [], a = byId.get(aid);
    for (const n of acts) if (n.agent === aid && !(n.kind === "call" && n.parent && byId.has(n.parent))) items.push(n);
    for (const m of msgs) {
      if (m.event === "spawn") { if (m.from === aid) items.push(m); continue; }
      if (m.from === aid || m.to === aid) items.push(m);
    }
    items.sort(byTime);
    const brief = a && a.spawn && byId.get(a.spawn);
    // hylo also delivers the brief as the child's first message: show it once
    if (brief && brief.initial_message) {
      const i = items.findIndex(m => m.kind === "message" && m.event === "send" && m.to === aid && m.from === brief.from && txt(m.body).trim() === String(brief.initial_message).trim());
      if (i >= 0) items.splice(i, 1);
    }
    return { brief: brief && (brief.initial_message || brief.role_prompt || brief.toolkits) ? brief : null, items };
  }
  function toolKey(n) { return n.kind === "call" ? n.tool : n.kind === "command" ? (isShell(n) ? "shell" : n.tool) : ""; }
  const hayCache = new Map();
  function hay(n) {
    let v = hayCache.get(n.id);
    if (v === undefined) {
      v = [n.id, n.tool, n.toolkit, n.command, bodyText(n), n.error, (n.paths || []).join(" "), n.args ? JSON.stringify(n.args) : "",
        n.result ? n.result.head : "", n.output ? n.output.head : "",
        fileEdges(n).map(e => (byId.get(e.to).paths || []).join(" ")).join(" ")].filter(Boolean).join("\n").toLowerCase();
      hayCache.set(n.id, v);
    }
    return v;
  }
  function passes(n) {
    if (!A.kinds.has(itemKind(n))) return false;
    if (A.failed && !isFail(n)) return false;
    if (A.tool && toolKey(n) !== A.tool) return false;
    if (A.q && !hay(n).includes(A.q)) return false;
    return true;
  }

  function openAgent(aid, opts) {
    opts = opts || {};
    const a = byId.get(aid);
    if (!a || a.kind !== "agent") return false;
    if (S.tab !== "agents") setTab("agents", true);
    if (S.agent !== aid || opts.reset) { A.q = ""; A.tool = ""; A.failed = false; if (opts.reset) A.kinds = new Set(["call", "shell", "harness", "message"]); }
    if (opts.tool != null) A.tool = opts.tool;
    const was = $.views.agents.classList.contains("tt-solo");
    S.agent = aid;
    $.views.agents.classList.remove("tt-solo");
    markSelected();
    renderAgentHead(a);
    renderSeq(opts.target);
    if (was) refitGraph();
    if (!opts.silent) notify(aid);
    return true;
  }
  function renderAgentHead(a) {
    const st = stats.get(a.id) || {}, [stateText] = agentState(a);
    const partners = new Map();
    for (const m of msgs) { if (m.event === "spawn") continue; const o = m.from === a.id ? m.to : m.to === a.id ? m.from : null; if (o && o !== a.id) partners.set(o, (partners.get(o) || 0) + 1); }
    $.q = h("input", { type: "search", class: "tt-input", placeholder: "Search this agent's work", "aria-label": "Search this agent's work" });
    $.q.value = A.q;
    let tmr = 0;
    on($.q, "input", () => { clearTimeout(tmr); tmr = later(() => { A.q = $.q.value.trim().toLowerCase(); renderSeq(); }, 150); });
    $.toolSel = h("select", { class: "tt-select", "aria-label": "Tool" }, h("option", { value: "", text: "All tools" }),
      (toolsOf.get(a.id) || []).map(([k, c]) => h("option", { value: k, text: `${k} (${c})` })));
    $.toolSel.value = A.tool;
    on($.toolSel, "change", () => { A.tool = $.toolSel.value; renderSeq(); markTools(); });
    const kinds = seg([["call", "Tool calls"], ["shell", "Shell"], ["harness", "Harness", "The harness's own tools: Read, Grep, Skill, ToolSearch"], ["message", "Messages"]],
      { multi: true, label: "Kinds shown", get: () => A.kinds, set: v => { A.kinds.has(v) ? A.kinds.delete(v) : A.kinds.add(v); renderSeq(); } });
    const failed = toggle("Failed only", () => A.failed, v => { A.failed = v; renderSeq(); });
    $.expand = h("button", { type: "button", class: "tt-btn tt-expand", text: "Expand all" });
    on($.expand, "click", () => {
      const opening = $.expand.textContent === "Expand all";
      for (const n of A.items) if (n.kind !== "message") opening ? S.open.add(n.id) : S.open.delete(n.id);
      const top = $.seqScroll.scrollTop; renderSeq(); $.seqScroll.scrollTop = top;
    });
    $.count = h("span", { class: "tt-count" });
    $.seq = h("div", { class: "tt-seq" });
    $.seqScroll = h("div", { class: "tt-scroll tt-seq-scroll", tabindex: "0", "aria-label": "Work in order" }, $.seq);
    workPane.body.replaceChildren(
      h("div", { class: "tt-seq-head" },
        h("h2", null, h("span", { class: "tt-seq-name", text: a.label || a.id }), h("span", { class: "tt-tag", text: stateText }),
          h("button", { type: "button", class: "tt-btn tt-close", text: "Close", title: "Back to the full graph", onclick: () => closeAgent() })),
        h("div", { class: "tt-sub" }, [shortModel(a.model), a.engine, a.harness].filter(Boolean).join(" · "),
          a.parent && byId.has(a.parent) ? [" · spawned by ", h("button", { type: "button", class: "tt-link", text: label(a.parent), onclick: () => openAgent(a.parent) })] : null,
          h("span", { class: "tt-agent-id", text: a.id })),
        a.external ? null : h("div", { class: "tt-seq-facts" },
          h("span", null, h("b", { text: num(st.calls) }), " tool calls"), h("span", null, h("b", { text: num(st.cmds) }), " shell commands"),
          h("span", null, h("b", { text: num(st.tools) }), " harness"),
          h("span", { class: st.failed ? "tt-bad" : "" }, h("b", { text: num(st.failed) }), " failed"),
          h("span", null, h("b", { text: num(st.inN) }), " received · ", h("b", { text: num(st.outN) }), " sent"),
          a._t0 != null ? h("span", null, fmtAbs(a._t0).slice(0, 16), " · ", h("b", { text: fmtDur((a._t1 ?? a._t0) - a._t0) || "—" })) : null),
        partners.size ? h("div", { class: "tt-chips" }, h("span", { class: "tt-chips-h", text: "Messages with" }), [...partners].map(([o, c]) =>
          h("button", { type: "button", class: "tt-chip tt-chip-link", title: `${c} message${c === 1 ? "" : "s"} with ${label(o)}`, onclick: () => { if (byId.has(o) && o !== "@system") openAgent(o); } }, label(o), h("span", { class: "tt-muted", text: " " + c })))) : null),
      h("div", { class: "tt-bar tt-seq-bar" }, $.q, kinds, $.toolSel, failed, h("span", { class: "tt-grow" }), $.count, $.expand),
      $.seqScroll);
  }
  function renderSeq(target) {
    if (A.io) { A.io.disconnect(); A.io = null; }
    const aid = S.agent; if (!aid || !$.seq) return;
    const { brief, items } = agentItems(aid);
    const list = items.filter(passes);
    Object.assign(A, { items: list, rendered: 0, from: agentStart(aid) });
    $.seq.textContent = "";
    const filtered = A.q || A.tool || A.failed || A.kinds.size < 4;
    $.count.textContent = filtered ? `${num(list.length)} of ${num(items.length)}` : plural(items.length, "item");
    const boxes = list.filter(n => n.kind !== "message");
    $.expand.textContent = boxes.length && boxes.every(n => S.open.has(n.id)) ? "Collapse all" : "Expand all";
    if (brief && A.kinds.has("message") && !A.q && !A.tool && !A.failed) $.seq.append(messageCard(brief, aid, true));
    if (!list.length) $.seq.append(h("div", { class: "tt-empty", text: items.length ? "Nothing matches these filters." : "No recorded work for this agent." }));
    A.sentinel = h("div", { class: "tt-sentinel" });
    $.seq.append(A.sentinel);
    const upto = target ? list.findIndex(n => n.id === target) : -1;
    appendChunk(Math.max(CHUNK, upto + 8));
    if (typeof IntersectionObserver === "function") {
      A.io = new IntersectionObserver(es => { if (es.some(e => e.isIntersecting)) appendChunk(CHUNK); }, { root: $.seqScroll, rootMargin: "1200px" });
      A.io.observe(A.sentinel);
    } else appendChunk(list.length);
    if (!target) $.seqScroll.scrollTop = 0;
  }
  function appendChunk(n) {
    const end = Math.min(A.items.length, A.rendered + n);
    const frag = document.createDocumentFragment();
    for (let i = A.rendered; i < end; i++) { const it = A.items[i]; frag.append(it.kind === "message" ? messageCard(it, S.agent, false) : box(it)); }
    A.sentinel.before(frag);
    A.rendered = end;
    if (end >= A.items.length) {
      A.sentinel.textContent = "";
      const a = byId.get(S.agent);
      if (a && a.terminated && !$.seq.querySelector(".tt-endmark")) A.sentinel.before(h("div", { class: "tt-endmark", text: `Terminated ${off(tparse(a.terminated.ts) ?? a._t1, A.from)}${a.terminated.by ? " by " + label(a.terminated.by) : ""}` }));
      if (A.io) { A.io.disconnect(); A.io = null; }
    } else A.sentinel.textContent = `${num(A.items.length - end)} more below`;
  }

  // ── the box: a tool call, a shell command, a harness tool ────────────
  function stateOf(n) {
    if (n.pending) return ["running", "run", "No result was recorded: the call was still running, or the run ended first"];
    if (n.rejected) return ["refused", "bad", "The harness refused this before the toolkit ran"];
    if (n.ok === false) return [n.exit_code != null ? `failed \u00b7 exit ${n.exit_code}` : "failed", "bad", null];
    if (n.ok == null) return ["no result", "run", "The transcript ends before this returned"];
    return [n.exit_code != null && n.kind === "command" ? `ok \u00b7 exit ${n.exit_code}` : "ok", "ok", null];
  }
  function box(n, opts) {
    opts = opts || {};
    const call = n.kind === "call", kind = itemKind(n), [stText, stCls, stTip] = stateOf(n);
    const el = h("article", { class: `tt-box tt-${kind}` + (fromScript(n) ? " tt-scripted" : "") + (stCls === "bad" ? " tt-fail" : stCls === "run" ? " tt-pending" : ""), "data-id": n.id });
    const isOpen = () => S.open.has(n.id) || !!opts.open;
    const titleText = call ? (n.tool || "call") : isShell(n) ? "shell" : (n.tool || "command");
    const kit = call ? (n.toolkit || "toolkit not recorded") + (n.version ? "@" + n.version : "") : kind === "harness" ? "harness" : (n.sources || [n.source]).filter(Boolean).join(" + ");
    const head = h("button", { type: "button", class: "tt-box-title", "aria-expanded": isOpen() ? "true" : "false", title: opts.open ? null : "Expand or collapse" },
      opts.open ? null : h("span", { class: "tt-chev", "aria-hidden": "true", text: "\u25b8" }), titleText);
    const from = agentStart(n.agent);
    const body = h("div", { class: "tt-box-body" });
    el.append(head,
      h("span", { class: "tt-box-kit", title: call && !n.version ? "The toolkit's version was not recorded for this call" : null, text: kit }),
      h("div", { class: "tt-box-meta" },
        h("span", { class: "tt-state", title: stTip }, h("span", { class: "tt-dot st-" + stCls, "aria-hidden": "true" }), stText),
        h("span", { title: fmtAbs(n._t0), text: `${off(n._t0, from)} \u00b7 ${fmtClock(n._t0)}` }),
        n.ts_end && n._t1 > n._t0 ? h("span", { title: "From when it was asked to when it returned", text: fmtDur(n._t1 - n._t0) }) : null,
        n.background ? h("span", { class: "tt-tag", text: "background" }) : null,
        fromScript(n) ? h("span", { class: "tt-tag tt-from-script", title: "Called by a script the agent ran, not by the agent itself", text: "\u25C7 from " + scriptName(n) }) : null,
        ranCalls.has(n.id) ? h("span", { class: "tt-tag tt-from-script", title: "Tool calls the script this command ran made", text: "\u25C7 " + plural(ranCalls.get(n.id).length, "tool call") }) : null,
        opts.agent ? h("span", { class: "tt-muted", text: label(n.agent) }) : null,
        h("span", { class: "tt-grow" }),
        h("button", { type: "button", class: "tt-id", title: "Copy a link to this", text: n.id, onclick: () => copyLink(n.id) })),
      body);
    const paint = () => { const o = isOpen(); el.classList.toggle("open", o); head.setAttribute("aria-expanded", o ? "true" : "false"); body.replaceChildren(...(o ? boxOpen(n) : boxClosed(n))); };
    on(head, "click", () => { if (opts.open) return; S.open.has(n.id) ? S.open.delete(n.id) : S.open.add(n.id); paint(); });
    paint();
    return el;
  }
  function argPairs(args) { return args && typeof args === "object" ? Object.entries(args).filter(([, v]) => v != null) : []; }
  function row(k, v, cls) { return h("div", { class: "tt-row" }, h("span", { class: "tt-k", text: k }), h("span", { class: "tt-v " + (cls || ""), text: v })); }
  function boxClosed(n) {
    const out = [];
    const outs = fileEdges(n).filter(e => e.kind === "generated");
    const other = (rowsByGen.get(n.id) || []).filter(r => !r.node).length;
    const written = () => outs.slice(0, 3).map(e => { const f = byId.get(e.to); return `${base((f.paths || [])[0])} (${f.sha256 ? f.sha256.slice(0, 6) : "no hash"}, ${fmtBytes(f.bytes)})`; }).join(";  ")
      + (outs.length > 3 || other ? `${outs.length ? ";  " : ""}+${num(Math.max(0, outs.length - 3) + other)} more` : "") + (outs.some(e => e.inferred) || (!outs.length && other) ? "  (inferred)" : "");
    if (n.kind === "call") {
      const pairs = argPairs(n.args);
      if (pairs.length) out.push(row("Args", pairs.map(([k, v]) => `${k} = ${clip(oneLine(valStr(v)), 70)}`).join(";  ")));
      if (n.pending) out.push(row("Result", "no result recorded", "tt-warn"));
      else if (isFail(n)) out.push(row("Result", "failed: " + oneLine(n.error || (n.result && n.result.head) || ""), "tt-bad"));
      else if (n.result && n.result.head) out.push(row("Result", oneLine(n.result.head)));
      if (outs.length || other) out.push(row("Output", written()));
      const kc = (childCalls.get(n.id) || []).length;
      if (kc) out.push(row("Jobs", `${kc} inner call${kc === 1 ? "" : "s"}`));
    } else {
      out.push(h("div", { class: "tt-cmdline", text: isShell(n) ? cmdText(n.command) : n.command }));
      if (isFail(n) && n.output && n.output.head) out.push(row("Output", oneLine(n.output.head), "tt-bad"));
      if (outs.length || other) out.push(row("Wrote", written()));
    }
    return out;
  }
  function sec(titleText, meta, ...content) { return h("section", { class: "tt-sec" }, h("div", { class: "tt-sec-h" }, h("span", { text: titleText }), meta ? h("span", { class: "tt-sec-meta", text: meta }) : null), content); }
  function fold(text, opts) {
    // text in a block that shows its start and says how much more there is
    opts = opts || {};
    const lines = text.split("\n"), maxLines = opts.lines || 16, maxChars = opts.chars || 2400;
    const long = lines.length > maxLines + 2 || text.length > maxChars + 200;
    const pre = h("pre", { class: "tt-pre" + (opts.cls ? " " + opts.cls : "") });
    const wrap = h("div", { class: "tt-code" }, pre);
    if (!long) { pre.textContent = text || "(empty)"; return wrap; }
    let shown = lines.slice(0, maxLines).join("\n"); if (shown.length > maxChars) shown = shown.slice(0, maxChars);
    const hiddenChars = text.length - shown.length, hiddenLines = lines.length - shown.split("\n").length;
    if (hiddenChars < 160) { pre.textContent = text; return wrap; }   // not worth a fold
    const btn = h("button", { type: "button", class: "tt-more" });
    const set = all => {
      pre.textContent = all ? text : shown; wrap.classList.toggle("tt-clipped", !all);
      btn.textContent = all ? "Show less" : `Show all: ${num(hiddenChars)} more characters${hiddenLines > 0 ? ` on ${num(hiddenLines)} more lines` : ""}`;
      btn.setAttribute("aria-expanded", all ? "true" : "false");
    };
    let all = false; on(btn, "click", () => { all = !all; set(all); });
    set(false); wrap.append(btn);
    return wrap;
  }
  function headNote(d) {
    // how much of a result or an output the record holds
    if (!d) return null;
    const got = (d.head || "").length;
    if (typeof d.chars === "number" && d.chars > got) return `the first ${num(got)} of ${num(d.chars)} characters; the rest is not in the record`;
    if (d.chars == null && got >= HEAD_CHARS) return `the first ${num(got)} characters; the record does not say how many more there were`;
    return null;
  }
  function hashLine(sha) {
    if (!sha) return null;
    const b = h("button", { type: "button", class: "tt-hash", title: "The sha256 of the full text" });
    let full = false; const set = () => { b.textContent = "sha256 " + (full ? sha : sha.slice(0, 12) + "…"); b.setAttribute("aria-expanded", full ? "true" : "false"); };
    on(b, "click", () => { full = !full; set(); }); set();
    return b;
  }
  function argsGrid(args) {
    const g = h("div", { class: "tt-args" });
    for (const [k, v] of argPairs(args)) {
      const full = valStr(v), cut = /\.\.\.\[truncated (\d+) chars\]$/.exec(full);
      const cell = h("div", { class: "tt-arg-v" });
      if (full.length > 320 || full.split("\n").length > 6) cell.append(fold(full, { lines: 5, chars: 300, cls: "tt-plain" }));
      else cell.textContent = full;
      if (cut) cell.append(h("div", { class: "tt-warn", text: `Cut when it was recorded: ${num(+cut[1])} more characters are not in the trace.` }));
      g.append(h("div", { class: "tt-arg-k", text: k }), cell);
    }
    return g;
  }
  function boxOpen(n) {
    const out = [], call = n.kind === "call";
    if (n.pending) out.push(h("div", { class: "tt-warn", text: "No result was recorded: the call was still running when this was read, or the run ended first." }));
    if (n.rejected) out.push(h("div", { class: "tt-warn", text: "The harness refused this request before the toolkit ran, so there is no toolkit call." }));
    if (call) {
      if (isFail(n) && n.error) out.push(sec("Error", null, fold(n.error, { cls: "tt-bad" })));
      out.push(sec("Arguments", null, argPairs(n.args).length ? argsGrid(n.args) : h("div", { class: "tt-muted", text: "None." })));
      const r = n.result;
      if (r && !n.pending && !(isFail(n) && n.error && (r.head || "").trim() === String(n.error).trim()))
        out.push(sec("Result", headNote(r), fold(pretty(r.head)), hashLine(r.sha256)));
    } else {
      if (n.description) out.push(h("div", { class: "tt-muted", text: n.description }));
      out.push(sec(isShell(n) ? "Command" : "Request", null, fold(n.command || "", { cls: isShell(n) ? "tt-shell" : "", lines: 30, chars: 6000 })));
      if (n.script) {
        const r = rowByPath.get(n.script.path);
        const wrap = h("div", { class: "tt-files" }, fileChip({ path: n.script.path, paths: [n.script.path], sha: n.script.sha256, bytes: n.script.bytes, node: r && r.node, row: r, origin: r && r.origin }, "run"));
        wireChips(wrap);
        out.push(sec("Script", n.script.changed_since ? "changed since: its hash was taken at export" : null, wrap));
      }
      if (n.output) out.push(sec("Output", headNote(n.output), fold(n.output.head || ""), hashLine(n.output.sha256)));
    }
    out.push(...filesSection(n));
    const links = linksSection(n);
    if (links) out.push(links);
    const kc = childCalls.get(n.id) || [];
    if (kc.length) out.push(sec(`Inner calls (${kc.length})`, null, h("div", { class: "tt-inner" }, kc.map(c => box(c)))));
    const rc = ranCalls.get(n.id) || [];
    if (rc.length) {
      const bad = rc.filter(isFail).length;
      out.push(sec(`Tool calls its script made (${rc.length}${bad ? `, ${bad} failed` : ""})`, null,
        h("div", { class: "tt-ran" }, rc.map(c => h("button", { type: "button", class: "tt-link tt-ran-call" + (isFail(c) ? " tt-bad" : ""), title: c.id, text: c.tool || c.id, onclick: () => go(c.id) })))));
    }
    if (fromScript(n)) {
      const by = n.ran_by && byId.get(n.ran_by);
      out.push(h("div", { class: "tt-muted" }, "Called by the script ", h("span", { class: "tt-mono", title: n.origin.script || null, text: scriptName(n) }),
        by ? [", run by ", h("button", { type: "button", class: "tt-link", text: by.id, onclick: () => go(by.id) })] : ", not by the agent itself"));
    }
    if (n.parent && byId.has(n.parent)) out.push(h("div", { class: "tt-muted" }, "Launched by ", h("button", { type: "button", class: "tt-link", text: `${byId.get(n.parent).tool} ${n.parent}`, onclick: () => go(n.parent) })));
    if (n.writes_unmatched) out.push(sec("Wrote, since rewritten", null, h("div", { class: "tt-muted", text: n.writes_unmatched.join(", ") })));
    out.push(h("div", { class: "tt-actions" },
      h("button", { type: "button", class: "tt-btn", text: "Trace provenance", onclick: () => openProv(n.id) }),
      h("button", { type: "button", class: "tt-btn", text: "Copy link", onclick: () => copyLink(n.id) }),
      h("span", { class: "tt-faint", text: [fmtAbs(n._t0), n.cwd ? "cwd " + n.cwd : null, n.attributed_by && n.kind === "command" ? "agent by " + n.attributed_by : null].filter(Boolean).join(" \u00b7 ") })));
    return out;
  }

  // files of a call or command: chips that open to the whole entry
  function fileInfo(e) { const f = byId.get(e.to); const rows = rowsByNode.get(f.id) || []; return { path: (f.paths || [])[0] || f.id, paths: f.paths || [], sha: f.sha256, bytes: f.bytes, mtime: f.mtime, node: f.id, origin: f.origin, present: f.present, row: rows.find(r => r.present) || rows[0], inferred: !!e.inferred, basis: e.basis }; }
  function fileChip(info, io) {
    const p = info.path, cut = p.lastIndexOf("/");
    const b = h("button", { type: "button", class: "tt-file tt-" + io + (info.inferred ? " tt-inferred" : ""), "aria-expanded": "false",
      title: `${(info.paths && info.paths.length ? info.paths : [p]).join("\n")}${info.inferred ? "\ninferred: " + (info.basis || "") : ""}` },
      h("span", { class: "tt-io", text: io }),
      h("span", { class: "tt-fpath" }, cut >= 0 ? h("span", { class: "tt-fdir", text: p.slice(0, cut + 1) }) : null, h("span", { class: "tt-fbase", text: base(p) })),
      h("span", { class: "tt-fhash", text: info.sha ? info.sha.slice(0, 8) : "no hash" }),
      h("span", { class: "tt-fsize" }, fmtBytes(info.bytes), info.inferred ? h("span", { class: "tt-tag tt-inferred", text: "inferred" }) : null));
    b._info = info;
    return b;
  }
  function wireChips(wrap) {
    // a file's whole entry opens under its row
    on(wrap, "click", ev => {
      const chip = ev.target.closest(".tt-file"); if (!chip || !wrap.contains(chip)) return;
      const open = chip.getAttribute("aria-expanded") === "true";
      if (open) { if (chip._card) chip._card.remove(); chip._card = null; }
      else { chip._card = fileCard(chip._info); chip.after(chip._card); }
      chip.setAttribute("aria-expanded", open ? "false" : "true");
    });
  }
  function fileCard(info) {
    const r = info.row;
    const canOpen = !!O.onOpenFile || !!(r && r.copied);
    return h("div", { class: "tt-filecard" },
      h("dl", { class: "tt-kv" },
        h("dt", { text: "Path" }), h("dd", { text: info.paths && info.paths.length > 1 ? info.paths.join("\n") : info.path }),
        h("dt", { text: "sha256" }), h("dd", { text: info.sha || "Not hashed (over the hash limit, or no sandbox)" }),
        h("dt", { text: "Size" }), h("dd", { text: info.bytes != null ? `${fmtBytes(info.bytes)} (${num(info.bytes)} bytes)` : "—" }),
        info.mtime ? [h("dt", { text: "Modified" }), h("dd", { text: info.mtime })] : null,
        info.origin ? [h("dt", { text: "Origin" }), h("dd", { text: originText(info.origin, r, info) })] : null),
      h("div", { class: "tt-actions" },
        h("button", { type: "button", class: "tt-btn", disabled: !canOpen, title: canOpen ? "Open the file" : "The record holds no copy of this file", text: "Open", onclick: () => openFile(info) }),
        info.node ? h("button", { type: "button", class: "tt-btn", text: "Trace provenance", onclick: () => openProv(info.node) }) : null,
        r ? h("button", { type: "button", class: "tt-btn", text: "Show in Files", onclick: () => showFileRow(r) }) : null));
  }
  function originText(origin, r, info) {
    const t = { recorded: "Recorded: a call listed it, or a tool wrote it by name", inferred: "Inferred from its time and where it is", unknown: "Unknown: nothing in the trace accounts for it" }[origin] || origin;
    const basis = (info && info.basis) || (r && r.basis);
    return t + (basis && origin !== "unknown" ? ` (${basis})` : "") + (r && r.before ? "; it is older than the run" : "");
  }
  function filesSection(n) {
    const fe = fileEdges(n);
    const outs = fe.filter(e => e.kind === "generated"), ins = fe.filter(e => e.kind === "used");
    const other = (rowsByGen.get(n.id) || []).filter(r => !r.node);
    const res = [];
    const group = (name, edges, io) => {
      if (!edges.length) return;
      const FOLD = 12, rows = edges.map(e => fileChip(fileInfo(e), io));
      const wrap = h("div", { class: "tt-files" });
      const set = all => wrap.replaceChildren(...rows.slice(0, all ? rows.length : FOLD),
        rows.length > FOLD ? h("button", { type: "button", class: "tt-more-link", text: all ? "Show fewer" : `Show all ${rows.length}`, onclick: () => set(!all) }) : "");
      set(false); wireChips(wrap);
      res.push(sec(`${name} (${edges.length})`, null, wrap));
    };
    group("Files written", outs, "out"); group("Files read", ins, "in");
    if (other.length) res.push(sec(`Other files written, inferred (${num(other.length)})`, null, h("div", { class: "tt-muted" }, "In its window and the directories it names. ",
      h("button", { type: "button", class: "tt-link", text: "List them in Files", onclick: () => showFilesOf(n.id) }))));
    return res;
  }
  function linksSection(n) {
    // what this used, by who made it; and who used what it made
    const from = new Map(), to = new Map();
    for (const e of fileEdges(n)) {
      const f = byId.get(e.to);
      if (e.kind === "used") for (const g of inE.get(f.id) || []) if (g.kind === "generated" && g.from !== n.id && byId.has(g.from)) push(from, g.from, f);
      if (e.kind === "generated") for (const u of inE.get(f.id) || []) if (u.kind === "used" && u.from !== n.id && byId.has(u.from)) push(to, u.from, f);
    }
    if (!from.size && !to.size) return null;
    const list = (m, word) => m.size ? h("div", { class: "tt-chips tt-links" }, h("span", { class: "tt-chips-h", text: `${word} (${m.size})` }),
      [...m].sort((x, y) => byTime(byId.get(x[0]), byId.get(y[0]))).slice(0, 30).map(([id, fl]) => { const a = byId.get(id); return h("button", { type: "button", class: "tt-chip tt-chip-link", title: `${a.id} \u00b7 ${label(a.agent)}\n${[...new Set(fl.map(f => (f.paths || [])[0]))].join("\n")}`, onclick: () => go(id) },
        a.kind === "call" ? a.tool : clip(oneLine(cmdText(a.command)), 36), h("span", { class: "tt-muted", text: " " + label(a.agent) })); }),
      m.size > 30 ? h("span", { class: "tt-muted", text: `+${m.size - 30} more, in Provenance` }) : null) : null;
    return sec("Links", null, list(from, "Inputs made by"), list(to, "Outputs used by"));
  }
  function openFile(info) {
    const r = info.row;
    const arg = { path: info.path, sha256: info.sha || null, bytes: info.bytes ?? null, node: info.node || null, copied: r && r.copied ? "files/" + r.path : null, present: r ? r.present : !!info.present };
    if (O.onOpenFile && O.onOpenFile(arg) !== false) return;
    if (arg.copied) global.open((O.filesBase || "") + arg.copied.split("/").map(encodeURIComponent).join("/"), "_blank", "noopener");
  }
  function copyLink(id) {
    let url = "#" + id;
    if (O.hash) { url = global.location.href.split("#")[0] + "#" + id; try { history.replaceState(null, "", "#" + id); } catch (_) { /* a sandboxed frame */ } }
    if (O.linkFor) url = O.linkFor(id) || url;
    try { navigator.clipboard.writeText(url).catch(() => {}); } catch (_) { /* no clipboard from file:// */ }
    if (O.onNavigate) O.onNavigate(id, { tab: S.tab, kind: (byId.get(id) || {}).kind || null, copied: true });
  }

  // ── messages ─────────────────────────────────────────────────────────
  function richText(str, cls) {
    const el = h("div", { class: "tt-msg-body " + (cls || "") });
    for (const p of String(str).split(/(`[^`\n]+`|\*\*[^*\n]+\*\*)/g)) {
      if (!p) continue;
      if (p.startsWith("`") && p.endsWith("`") && p.length > 2) el.append(h("code", { text: p.slice(1, -1) }));
      else if (p.startsWith("**") && p.endsWith("**") && p.length > 4) el.append(h("b", { text: p.slice(2, -2) }));
      else el.append(p);
    }
    return el;
  }
  function toolkitText(t) {
    if (typeof t === "string") return t;
    if (Array.isArray(t)) return t.map(x => typeof x === "string" ? x : JSON.stringify(x)).join(", ");
    if (t && typeof t === "object") return Object.entries(t).map(([k, v]) => v && v.bundles && v.bundles.length ? `${k} (${v.bundles.join(", ")})` : k).join("; ");
    return "";
  }
  function messageCard(m, aid, isBrief) {
    const spawn = m.event === "spawn", sys = m.from === "@system";
    const dir = isBrief ? "brief" : m.from === aid ? "out" : "in";
    const el = h("article", { class: `tt-msg tt-${dir}` + (sys ? " tt-sys" : ""), "data-id": m.id });
    const kind = isBrief ? (m.initial_message ? "Brief" : "Role") : spawn ? "Spawned" : sys ? "Notice" : dir === "out" ? "Sent" : "Received";
    const who = id => byId.has(id) && id !== "@system" ? h("button", { type: "button", class: "tt-link", text: label(id), onclick: () => openAgent(id) }) : h("b", { text: label(id) });
    el.append(h("div", { class: "tt-msg-head" }, h("span", { class: "tt-msg-kind", text: kind }),
      isBrief ? (m.from ? h("span", null, "from ", who(m.from)) : h("span", { text: "set by the harness" }))
        : spawn ? h("span", null, who(m.to), m.model ? " \u00b7 " + shortModel(m.model) : "")
          : dir === "out" ? h("span", null, "to ", who(m.to)) : h("span", null, "from ", who(m.from)),
      h("span", { class: "tt-grow" }), h("span", { class: "tt-muted", title: fmtAbs(m._t0), text: `${off(m._t0, agentStart(aid))} \u00b7 ${fmtClock(m._t0)}` })));
    const text = bodyText(m);
    if (text) {
      const lines = text.split("\n"), long = text.length > 700 || lines.length > 8;
      if (!long) el.append(richText(text));
      else {
        const shown = lines.slice(0, 8).join("\n").slice(0, 700);
        const holder = h("div"), btn = h("button", { type: "button", class: "tt-more-link" });
        let all = false; const set = () => { holder.replaceChildren(richText(all ? text : shown)); btn.textContent = all ? "Show less" : `Show all (${num(text.length - shown.length)} more characters)`; btn.setAttribute("aria-expanded", all ? "true" : "false"); };
        on(btn, "click", () => { all = !all; set(); }); set();
        el.append(holder, btn);
      }
    }
    if (spawn || isBrief) {
      if (m.toolkits) el.append(h("div", { class: "tt-muted", text: "Toolkits: " + toolkitText(m.toolkits) }));
      if (m.role_prompt) {
        const btn = h("button", { type: "button", class: "tt-more-link", "aria-expanded": "false", text: `Role prompt (${num(m.role_prompt.length)} characters)` });
        let shown = null;
        on(btn, "click", () => { if (shown) { shown.remove(); shown = null; } else { shown = richText(m.role_prompt, "tt-role"); el.append(shown); } btn.setAttribute("aria-expanded", shown ? "true" : "false"); });
        el.append(btn);
      }
    }
    return el;
  }

  function cssEsc(v) { return global.CSS && CSS.escape ? CSS.escape(v) : String(v).replace(/["\\]/g, "\\$&"); }
  function focusItem(id, silent) {
    const n = byId.get(id); if (!n) return false;
    let aid = n.kind === "message" ? (byId.has(n.to) && n.event !== "spawn" && n.to !== "@system" ? n.to : n.from) : n.agent;
    let target = id;
    if (n.kind === "call" && n.parent && byId.has(n.parent)) { target = n.parent; S.open.add(n.parent); }
    if (n.kind === "message" && n.event === "spawn") { aid = n.to; target = null; }
    if (!aid || !byId.has(aid)) { if (n.kind !== "message") { openProv(id, silent); return true; } return false; }
    if (n.kind !== "message") S.open.add(id);
    openAgent(aid, { target, silent: true, reset: true });
    requestAnimationFrame(() => {
      const el = $.seq && ($.seq.querySelector(`[data-id="${cssEsc(id)}"]`) || (target && $.seq.querySelector(`[data-id="${cssEsc(target)}"]`)) || $.seq.querySelector(".tt-brief"));
      if (!el) return;
      el.scrollIntoView({ block: "center" });
      el.classList.add("tt-hl"); later(() => el.classList.remove("tt-hl"), 2400);
    });
    if (!silent) notify(id);
    return true;
  }

  // ── provenance ───────────────────────────────────────────────────────
  const P = { up: 3, down: 1, view: { x: 16, y: 16, k: 1, w: 100, h: 100 } };
  const PW = 236, PH = 56, PGX = 64, PGY = 10, CAP = 40;
  $.pCards = h("div", { class: "tt-pcards" });
  $.pEdges = s("svg", { class: "tt-pedges", "aria-hidden": "true" });
  $.pWorld = h("div", { class: "tt-world" }, $.pEdges, $.pCards);
  $.pCanvas = h("div", { class: "tt-canvas", tabindex: "0", "aria-label": "Provenance graph" }, $.pWorld);
  $.pInfo = h("span", { class: "tt-count" });
  const provPane = pane("tt-prov-pane");
  provPane.body.append(h("div", { class: "tt-bar" }, paneTitle("Provenance"),
    h("span", { class: "tt-lbl", text: "Inputs" }), seg([[1, "1"], [2, "2"], [3, "3"], [6, "6"], [99, "All"]], { label: "Steps of inputs", get: () => P.up, set: v => { P.up = +v; renderProv(); } }),
    h("span", { class: "tt-lbl", text: "Used by" }), seg([[0, "0"], [1, "1"], [2, "2"], [99, "All"]], { label: "Steps of uses", get: () => P.down, set: v => { P.down = +v; renderProv(); } }),
    h("span", { class: "tt-grow" }), $.pInfo,
    h("div", { class: "tt-seg" }, h("button", { type: "button", "aria-label": "Zoom out", text: "\u2212", onclick: () => zoomProv(1 / 1.25) }), h("button", { type: "button", "aria-label": "Zoom in", text: "+", onclick: () => zoomProv(1.25) }), h("button", { type: "button", text: "Fit", onclick: () => fitProv() }))),
    $.pCanvas);
  const provSide = pane("tt-side");
  $.pSide = h("div", { class: "tt-scroll", tabindex: "0" }); provSide.body.append($.pSide);
  $.views.prov = h("div", { class: "tt-view tt-v-prov", "data-view": "prov" }, provPane.el, provSide.el);

  const PZ = panzoom($.pCanvas, $.pWorld, P.view);
  function applyProv() { PZ.apply(); }
  function fitProv() { PZ.fit(1); }
  function zoomProv(f) { PZ.zoom(f); }
  on($.pCards, "click", e => { if (PZ.dragged) return; const c = e.target.closest(".tt-pcard"); if (c) { S.prov = c.dataset.id; notify(S.prov); renderProv(true); } });
  function upstream(id) {
    const n = byId.get(id); if (!n) return [];
    if (n.kind === "file") return (inE.get(id) || []).filter(e => e.kind === "generated").map(e => [e.from, e]);
    if (n.kind === "call" || n.kind === "command") return (outE.get(id) || []).filter(e => e.kind === "used" || e.kind === "child_of").map(e => [e.to, e]);
    if (n.kind === "message") return (inE.get(id) || []).filter(e => e.kind === "sent").map(e => [e.from, e]);
    return (inE.get(id) || []).filter(e => e.kind === "spawned").map(e => [e.from, e]);
  }
  function downstream(id) {
    const n = byId.get(id); if (!n) return [];
    if (n.kind === "file") return (inE.get(id) || []).filter(e => e.kind === "used").map(e => [e.from, e]);
    if (n.kind === "call" || n.kind === "command") return (outE.get(id) || []).filter(e => e.kind === "generated").map(e => [e.to, e]).concat((inE.get(id) || []).filter(e => e.kind === "child_of").map(e => [e.from, e]));
    if (n.kind === "message") return (outE.get(id) || []).filter(e => e.kind === "received").map(e => [e.to, e]);
    return (outE.get(id) || []).filter(e => e.kind === "spawned").map(e => [e.to, e]);
  }
  function openProv(id, silent) { S.prov = id; setTab("prov", true); if (!silent) notify(id); }
  function provText(n) {
    const ag = n.agent ? label(n.agent) : "";
    if (n.kind === "call") return [`Tool call \u00b7 ${n.toolkit || "?"}`, n.tool, `${ag} \u00b7 ${off(n._t0)}${isFail(n) ? " \u00b7 failed" : ""}`];
    if (n.kind === "command") return [isShell(n) ? "Shell" : n.tool, oneLine(cmdText(n.command)), `${ag} \u00b7 ${off(n._t0)}${isFail(n) ? " \u00b7 failed" : ""}`];
    if (n.kind === "file") { const p = (n.paths || [])[0] || n.id; const d = p.includes("/") ? p.slice(0, p.lastIndexOf("/")) : ""; return ["File", base(p), `${d ? tailPath(d, 30) + " \u00b7 " : ""}${fmtBytes(n.bytes)} \u00b7 ${n.sha256 ? n.sha256.slice(0, 7) : "no hash"}`]; }
    if (n.kind === "agent") return ["Agent", n.label || n.id, shortModel(n.model) || ""];
    return [n.event === "spawn" ? "Spawn" : "Message", `${label(n.from)} \u2192 ${label(n.to)}`, clip(oneLine(bodyText(n)), 80)];
  }
  function renderProv(keepView) {
    $.pCards.textContent = ""; $.pEdges.textContent = "";
    const f = S.prov && byId.get(S.prov);
    if (!f) {
      $.pInfo.textContent = "";
      $.pEdges.setAttribute("width", 0); $.pEdges.setAttribute("height", 0);
      $.pCards.append(h("div", { class: "tt-empty tt-prov-empty", text: "Choose a file, a call or a command to see what it came from and what used it: Trace provenance in a box, or a file in Files." }));
      $.pSide.replaceChildren(h("div", { class: "tt-empty", text: "Nothing selected." }));
      Object.assign(P.view, { x: 16, y: 16, k: 1, w: 100, h: 100 }); applyProv();
      return;
    }
    const layer = new Map([[f.id, 0]]), edges = [];
    let fr = [f.id];
    for (let d = 1; d <= P.up && fr.length; d++) { const nx = []; for (const id of fr) for (const [o, e] of upstream(id)) { edges.push(e); if (!layer.has(o)) { layer.set(o, -d); nx.push(o); } } fr = nx; }
    fr = [f.id];
    for (let d = 1; d <= P.down && fr.length; d++) { const nx = []; for (const id of fr) for (const [o, e] of downstream(id)) { edges.push(e); if (!layer.has(o)) { layer.set(o, d); nx.push(o); } } fr = nx; }
    const cols = new Map(); for (const [id, l] of layer) if (byId.has(id)) push(cols, l, byId.get(id));
    const keys = [...cols.keys()].sort((a, b) => a - b);
    const pos = new Map(); let rows = 0, hidden = 0;
    keys.forEach((k, ci) => {
      const list = cols.get(k).sort((a, b) => a.kind.localeCompare(b.kind) || byTime(a, b));
      list.slice(0, CAP).forEach((n, ri) => pos.set(n.id, { x: ci * (PW + PGX), y: 24 + ri * (PH + PGY), n }));
      hidden += Math.max(0, list.length - CAP); rows = Math.max(rows, Math.min(CAP, list.length));
      $.pEdges.append(s("text", { class: "tt-pcol", x: ci * (PW + PGX) + 2, y: 12, text: (k < 0 ? (k === -1 ? "Inputs" : `Inputs, step ${-k}`) : k === 0 ? "Selected" : (k === 1 ? "Used by" : `Used by, step ${k}`)) + (list.length > CAP ? ` (${CAP} of ${list.length})` : "") }));
    });
    const w = Math.max(PW, keys.length * (PW + PGX) - PGX), hgt = 30 + rows * (PH + PGY);
    $.pEdges.setAttribute("width", w); $.pEdges.setAttribute("height", hgt);
    const seen = new Set();
    for (const e of edges) {
      const key = e.kind + "|" + e.from + "|" + e.to; if (seen.has(key)) continue; seen.add(key);
      let a = pos.get(e.from), b = pos.get(e.to); if (!a || !b) continue;
      if (layer.get(e.from) > layer.get(e.to)) [a, b] = [b, a];
      const x1 = a.x + PW, y1 = a.y + PH / 2, x2 = b.x, y2 = b.y + PH / 2;
      $.pEdges.append(s("path", { class: "tt-pedge" + (e.inferred ? " tt-inf" : "") + (e.from === f.id || e.to === f.id ? " tt-on" : ""), d: `M${x1},${y1} C${x1 + PGX / 2},${y1} ${x2 - PGX / 2},${y2} ${x2},${y2}` }));
    }
    for (const [id, p] of pos) {
      const [kind, t, sub] = provText(p.n);
      $.pCards.append(h("button", { type: "button", class: `tt-pcard tt-p-${p.n.kind}${isFail(p.n) ? " tt-fail" : ""}${id === f.id ? " sel" : ""}`, "data-id": id, style: { left: p.x + "px", top: p.y + "px" }, title: `${t}\n${sub}` },
        h("span", { class: "tt-pk", text: kind }), h("span", { class: "tt-pt", text: t }), h("span", { class: "tt-ps", text: sub })));
    }
    $.pInfo.textContent = `${plural(layer.size, "node")}${hidden ? ` \u00b7 ${hidden} not drawn` : ""} \u00b7 dashed is inferred`;
    P.view.w = w; P.view.h = hgt;
    if (!keepView) fitProv(); else applyProv();
    renderSide($.pSide, f);
  }
  function renderSide(side, n) {
    if (n.kind === "call" || n.kind === "command") {
      side.replaceChildren(box(n, { open: true, agent: true }), h("div", { class: "tt-actions" }, h("button", { type: "button", class: "tt-btn", text: "Show in the agent's work", onclick: () => focusItem(n.id) })));
    } else if (n.kind === "file") side.replaceChildren(...fileSide(n, null));
    else if (n.kind === "message") side.replaceChildren(messageCard(n, n.to, false), h("div", { class: "tt-actions" }, h("button", { type: "button", class: "tt-btn", text: "Show in the agent's work", onclick: () => focusItem(n.id) })));
    else side.replaceChildren(h("h3", { class: "tt-side-h", text: n.label || n.id }), h("div", { class: "tt-muted", text: [shortModel(n.model), n.engine, n.id].filter(Boolean).join(" \u00b7 ") }),
      h("div", { class: "tt-actions" }, h("button", { type: "button", class: "tt-btn", text: "Open this agent", onclick: () => openAgent(n.id) })));
  }
  function actLi(id, e) {
    const a = byId.get(id); if (!a) return h("li", { text: id });
    return h("li", null, h("button", { type: "button", class: "tt-link", text: a.kind === "call" ? a.tool : clip(oneLine(cmdText(a.command)), 80), onclick: () => go(id) }),
      h("span", { class: "tt-muted", text: ` ${label(a.agent)} \u00b7 ${off(a._t0)} ` }), e && e.inferred ? h("span", { class: "tt-tag tt-inferred", title: e.basis || "", text: "inferred" }) : null);
  }
  function fileSide(n, rowOnly) {
    const rows = n ? (rowsByNode.get(n.id) || []) : [rowOnly];
    const r0 = rowOnly || rows.find(r => r.present) || rows[0];
    const path = n ? (n.paths || [])[0] : rowOnly.path, shaFull = n ? n.sha256 : rowOnly.sha;
    const present = n ? n.present : rowOnly.present, origin = n ? n.origin : rowOnly.origin;
    const info = { path, paths: n ? n.paths : [path], sha: shaFull, bytes: n ? n.bytes : rowOnly.bytes, node: n ? n.id : null, row: r0, present };
    const canOpen = !!O.onOpenFile || !!(r0 && r0.copied);
    const gens = n ? (inE.get(n.id) || []).filter(e => e.kind === "generated").map(e => [e.from, e]) : (rowOnly.gen ? [[rowOnly.gen, { inferred: true, basis: rowOnly.basis }]] : []);
    const users = n ? (inE.get(n.id) || []).filter(e => e.kind === "used") : [];
    const userList = h("ul", { class: "tt-linklist" });
    const fillUsers = all => userList.replaceChildren(...users.slice(0, all ? users.length : 12).map(e => actLi(e.from, e)), users.length > 12 ? h("li", null, h("button", { type: "button", class: "tt-more-link", text: all ? "Show fewer" : `Show all ${num(users.length)}`, onclick: () => fillUsers(!all) })) : "");
    fillUsers(false);
    return [
      h("h3", { class: "tt-side-h", text: base(path) }),
      h("dl", { class: "tt-kv" },
        h("dt", { text: "Path" }), h("dd", { text: n && n.paths && n.paths.length > 1 ? n.paths.join("\n") : path }),
        h("dt", { text: "sha256" }), h("dd", { text: shaFull || "Not hashed (over the hash limit, or no sandbox)" }),
        h("dt", { text: "Size" }), h("dd", { text: `${fmtBytes(info.bytes)}${info.bytes != null ? ` (${num(info.bytes)} bytes)` : ""}` }),
        h("dt", { text: "Modified" }), h("dd", { text: (n ? n.mtime : rowOnly.mtime) || "—" }),
        h("dt", { text: "Origin" }), h("dd", { class: "tt-o-" + origin, text: originText(origin, r0) }),
        h("dt", { text: "In the sandbox" }), h("dd", { text: present ? "Yes, this version" : "No: not there, or changed since" }),
        h("dt", { text: "Copy" }), h("dd", { text: r0 && r0.copied ? "files/" + r0.path + (r0.red ? " (names redacted in the copy; the hash is of the original)" : "") : present ? "Not copied (the record copies files a call or command names, up to its size limit)" : "Not copied" })),
      h("div", { class: "tt-actions" },
        h("button", { type: "button", class: "tt-btn", disabled: !canOpen, title: canOpen ? "Open the file" : "The record holds no copy of this file", text: "Open", onclick: () => openFile(info) }),
        n ? h("button", { type: "button", class: "tt-btn", text: "Trace provenance", onclick: () => openProv(n.id) }) : null,
        r0 && S.tab !== "files" ? h("button", { type: "button", class: "tt-btn", text: "Show in Files", onclick: () => showFileRow(r0) }) : null),
      h("h3", { class: "tt-sec-h", text: `Generated by (${gens.length})` }),
      gens.length ? h("ul", { class: "tt-linklist" }, gens.map(([id, e]) => actLi(id, e))) : h("div", { class: "tt-muted", text: "Nothing in the trace." }),
      h("h3", { class: "tt-sec-h", text: `Used by (${num(users.length)})` }),
      users.length ? userList : h("div", { class: "tt-muted", text: "Nothing in the trace." }),
    ];
  }

  // ── timeline ─────────────────────────────────────────────────────────
  const TL = { view: [T0 - (T1 - T0) * 0.01, T1 + (T1 - T0) * 0.01], kinds: new Set(["call", "shell", "harness", "message"]), failed: false, w: 800 };
  const LBL = 168, LH = 40, AX = 26;
  $.tl = s("svg", { class: "tt-tl", role: "img", "aria-label": "Timeline: a lane per agent" });
  $.tlScroll = h("div", { class: "tt-scroll tt-tl-scroll", tabindex: "0" }, $.tl);
  const tlPane = pane("tt-tl-pane");
  tlPane.body.append(h("div", { class: "tt-bar" }, paneTitle("Timeline"),
    seg([["call", "Tool calls"], ["shell", "Shell"], ["harness", "Harness"], ["message", "Messages"]], { multi: true, label: "Kinds shown", get: () => TL.kinds, set: v => { TL.kinds.has(v) ? TL.kinds.delete(v) : TL.kinds.add(v); renderTimeline(); } }),
    toggle("Failed only", () => TL.failed, v => { TL.failed = v; renderTimeline(); }),
    h("span", { class: "tt-grow" }), h("span", { class: "tt-count", text: "Scroll to zoom, drag to pan, click to open" }),
    h("div", { class: "tt-seg" }, h("button", { type: "button", "aria-label": "Zoom out", text: "\u2212", onclick: () => zoomT((TL.view[0] + TL.view[1]) / 2, 1 / 0.6) }), h("button", { type: "button", "aria-label": "Zoom in", text: "+", onclick: () => zoomT((TL.view[0] + TL.view[1]) / 2, 0.6) }), h("button", { type: "button", text: "Fit", onclick: () => { TL.view = [T0 - (T1 - T0) * 0.01, T1 + (T1 - T0) * 0.01]; renderTimeline(); } }))),
    $.tlScroll);
  $.views.timeline = h("div", { class: "tt-view tt-v-timeline", "data-view": "timeline" }, tlPane.el);
  function tx(t) { return LBL + (t - TL.view[0]) / (TL.view[1] - TL.view[0]) * (TL.w - LBL - 12); }
  function renderTimeline() {
    const svg = $.tl; TL.w = Math.max(420, $.tlScroll.clientWidth - 2);
    const lanes = order, idx = new Map(lanes.map((a, i) => [a.id, i]));
    const H = AX + lanes.length * LH + 8;
    svg.setAttribute("width", TL.w); svg.setAttribute("height", H); svg.textContent = "";
    lanes.forEach((a, i) => svg.append(s("rect", { class: "tt-lane" + (i % 2 ? " tt-alt" : "") + (a.id === S.agent ? " sel" : ""), x: 0, y: AX + i * LH, width: TL.w, height: LH })));
    const ax = s("g", { class: "tt-ax" });
    const span = TL.view[1] - TL.view[0], target = span / Math.max(2, (TL.w - LBL) / 110);
    const step = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200].find(x => x >= target) || 14400;
    for (let t = Math.ceil((TL.view[0] - T0) / step) * step + T0; t <= TL.view[1]; t += step) { const x = tx(t); if (x < LBL) continue; ax.append(s("line", { x1: x, x2: x, y1: AX - 6, y2: H }), s("text", { x: x + 4, y: 14, text: off(t) })); }
    svg.append(ax);
    lanes.forEach((a, i) => {
      const y = AX + i * LH;
      if (a._t0 != null && !a.external) { const x0 = Math.max(LBL, tx(a._t0)), x1 = Math.min(TL.w, tx(a.ts_end || a.terminated ? a._t1 : T1)); if (x1 > x0) svg.append(s("rect", { class: "tt-alive", x: x0, y: y + 5, width: x1 - x0, height: LH - 10, rx: 3 })); }
      const g = s("g", { class: "tt-lane-label", "data-agent": a.id });
      g.append(s("rect", { class: "tt-lanehit", x: 0, y, width: LBL - 6, height: LH }), s("text", { class: "tt-lname", x: 12 + depth.get(a.id) * 9, y: y + 17, text: clip(a.label || a.id, 19) }), s("text", { class: "tt-lsub", x: 12 + depth.get(a.id) * 9, y: y + 31, text: clip(shortModel(a.model) || (a.external ? "human" : ""), 22) }));
      svg.append(g);
    });
    const marks = s("g");
    for (const n of acts) {
      const k = itemKind(n);
      if (!TL.kinds.has(k) || (TL.failed && !isFail(n)) || !idx.has(n.agent) || n._t0 == null || n._t1 < TL.view[0] || n._t0 > TL.view[1]) continue;
      const y = AX + idx.get(n.agent) * LH, call = k === "call";
      const x0 = Math.max(LBL, tx(n._t0)), x1 = Math.min(TL.w, tx(n._t1));
      if (x1 < LBL) continue;
      marks.append(s("rect", { class: "tt-m-" + k + (isFail(n) ? " tt-m-bad" : n.pending ? " tt-m-run" : ""), x: x0, y: y + (call ? 9 : k === "shell" ? 22 : 30), width: Math.max(2, x1 - x0), height: call ? 11 : k === "shell" ? 6 : 3, rx: 1, "data-id": n.id }));
    }
    svg.append(marks);
    if (TL.kinds.has("message") && !TL.failed) {
      for (const m of msgs) {
        if (m._t0 == null || m._t0 < TL.view[0] || m._t0 > TL.view[1]) continue;
        const a = idx.get(m.from), b = idx.get(m.to); if (a == null || b == null || a === b) continue;
        const x = tx(m._t0), y1 = AX + a * LH + LH / 2, y2 = AX + b * LH + LH / 2;
        if (x < LBL) continue;
        svg.append(s("path", { class: "tt-m-msg", d: `M${x},${y1} C${x + 12},${y1} ${x + 12},${y2} ${x},${y2}` }), s("circle", { class: "tt-m-dot", cx: x, cy: y2, r: 3, "data-id": m.id }));
      }
    }
  }
  let raf = 0; const pend = new Set();
  function schedule(fn) { pend.add(fn); if (!raf) raf = requestAnimationFrame(() => { raf = 0; const p = [...pend]; pend.clear(); p.forEach(f => f()); }); }
  function zoomT(t, f) { const span = Math.min((T1 - T0) * 1.5, Math.max(1, (TL.view[1] - TL.view[0]) * f)); const fr = (t - TL.view[0]) / (TL.view[1] - TL.view[0]); TL.view = [t - fr * span, t - fr * span + span]; schedule(renderTimeline); }
  (function wireTimeline() {
    const svg = $.tl; let drag = null;
    on(svg, "pointerdown", e => { drag = { x: e.clientX, v: TL.view.slice(), moved: false }; });
    on(global, "pointermove", e => { if (!drag) return; const dx = e.clientX - drag.x; if (Math.abs(dx) > 3) drag.moved = true; if (!drag.moved) return; const dt = dx / (TL.w - LBL - 12) * (drag.v[1] - drag.v[0]); TL.view = [drag.v[0] - dt, drag.v[1] - dt]; schedule(renderTimeline); });
    on(global, "pointerup", () => { if (drag) later(() => { drag = null; }, 0); });
    on(svg, "click", e => {
      if (drag && drag.moved) return;
      const id = e.target.getAttribute && e.target.getAttribute("data-id"); if (id) { go(id); return; }
      const ag = e.target.closest && e.target.closest("[data-agent]"); if (ag) openAgent(ag.getAttribute("data-agent"));
    });
    on(svg, "mousemove", e => {
      const id = e.target.getAttribute && e.target.getAttribute("data-id"); if (!id) return hideTip(); const n = byId.get(id); if (!n) return hideTip();
      showTip(e, n.kind === "message" ? `${label(n.from)} \u2192 ${label(n.to)}\n${clip(oneLine(bodyText(n)), 200)}`
        : `${n.kind === "call" ? (n.toolkit || "?") + " \u00b7 " + n.tool : isShell(n) ? "shell" : n.tool}${isFail(n) ? " \u00b7 failed" : ""}\n${clip(n.kind === "call" ? argPairs(n.args).map(([k, v]) => `${k} = ${clip(oneLine(valStr(v)), 50)}`).join("; ") : oneLine(n.command), 200)}\n${label(n.agent)} \u00b7 ${off(n._t0)} \u00b7 ${fmtDur(n._t1 - n._t0)}`);
    });
    on(svg, "mouseleave", hideTip);
    on(svg, "wheel", e => { e.preventDefault(); const r = svg.getBoundingClientRect(), x = e.clientX - r.left; const t = x > LBL ? TL.view[0] + (x - LBL) / (TL.w - LBL - 12) * (TL.view[1] - TL.view[0]) : (TL.view[0] + TL.view[1]) / 2; zoomT(t, Math.exp(e.deltaY * 0.0015)); }, { passive: false });
  })();

  // ── files ────────────────────────────────────────────────────────────
  const F = { q: "", origin: "", named: false, sort: "path", rows: [], last: "" };
  const COLS = [["path", "Path"], ["size", "Size"], ["sha", "sha256"], ["origin", "Origin"], ["gen", "Generated by"]];
  $.fq = h("input", { type: "search", class: "tt-input", placeholder: "Path, hash prefix or call id", "aria-label": "Filter files" });
  $.fInfo = h("span", { class: "tt-count" });
  $.fHead = h("div", { class: "tt-frow tt-fhead", role: "row" }, COLS.map(([k, t]) => k === "path" || k === "size" ? h("button", { type: "button", role: "columnheader", "data-sort": k, title: `Sort by ${t.toLowerCase()}`, text: t, onclick: () => { F.sort = k; renderFiles(); } }) : h("span", { role: "columnheader", text: t })));
  $.fBody = h("div", { class: "tt-fbody", role: "rowgroup" });
  $.fScroll = h("div", { class: "tt-scroll tt-fscroll", tabindex: "0", role: "table", "aria-label": "Files" }, $.fHead, $.fBody);
  const filesPane = pane("tt-files-pane");
  const originSeg = seg([["", "Any"], ["recorded", "Recorded"], ["inferred", "Inferred"], ["unknown", "Unknown"], ["absent", "Absent", "Named by a call, and not in the sandbox now"]], { label: "Origin", get: () => F.origin, set: v => { F.origin = v; renderFiles(); } });
  const namedTog = toggle("Named by a call or command", () => F.named, v => { F.named = v; renderFiles(); });
  filesPane.body.append(h("div", { class: "tt-bar" }, paneTitle("Files"), $.fq, h("span", { class: "tt-lbl", text: "Origin" }), originSeg, namedTog, h("span", { class: "tt-grow" }), $.fInfo), $.fScroll);
  const fileSidePane = pane("tt-side");
  $.fSide = h("div", { class: "tt-scroll", tabindex: "0" }); fileSidePane.body.append($.fSide);
  $.views.files = h("div", { class: "tt-view tt-v-files", "data-view": "files" }, filesPane.el, fileSidePane.el);
  let fqT = 0;
  on($.fq, "input", () => { clearTimeout(fqT); fqT = later(() => { F.q = $.fq.value.trim().toLowerCase(); renderFiles(); }, 120); });
  on($.fScroll, "scroll", () => drawFiles(), { passive: true });
  on($.fBody, "click", e => { const el = e.target.closest(".tt-frow"); if (el) selectFile(F.rows[+el.dataset.i]); });
  on($.fScroll, "keydown", e => {
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    e.preventDefault();
    const cur = F.rows.findIndex(r => r.i === S.file), i = Math.max(0, Math.min(F.rows.length - 1, cur + (e.key === "ArrowDown" ? 1 : -1)));
    if (F.rows[i]) { selectFile(F.rows[i]); const top = i * ROW_H, sc = $.fScroll; if (top < sc.scrollTop) sc.scrollTop = top; else if (top + ROW_H * 2 > sc.scrollTop + sc.clientHeight) sc.scrollTop = top + ROW_H * 2 - sc.clientHeight; drawFiles(); }
  });
  function renderFiles() {
    const q = F.q, og = F.origin;
    let rows = FROWS.filter(r => (!q || r.path.toLowerCase().includes(q) || (r.sha && r.sha.startsWith(q)) || (r.gen && r.gen === q)) && (!F.named || r.node) && (!og || (og === "absent" ? !r.present : r.present && r.origin === og)));
    if (F.sort === "size") rows = rows.slice().sort((a, b) => (b.bytes || 0) - (a.bytes || 0));
    F.rows = rows; F.last = "";
    $.fInfo.textContent = `${num(rows.length)} of ${plural(FROWS.length, "file")}`;
    for (const b of $.fHead.querySelectorAll("[data-sort]")) b.classList.toggle("on", b.dataset.sort === F.sort);
    $.fBody.style.height = rows.length * ROW_H + "px";
    originSeg.paint(); namedTog.paint();
    if ($.fq.value.trim().toLowerCase() !== F.q) $.fq.value = F.q;
    drawFiles();
    if (S.file == null || !FROWS[S.file]) $.fSide.replaceChildren(h("div", { class: "tt-empty", text: FROWS.length ? "Select a file to see its hash, its origin, and the calls that wrote and read it." : "The record lists no files: it was made without a sandbox." }));
  }
  function drawFiles() {
    const box = $.fScroll, rows = F.rows;
    const top = Math.max(0, box.scrollTop - ROW_H), a = Math.max(0, Math.floor(top / ROW_H) - 12), b = Math.min(rows.length, Math.ceil((top + box.clientHeight) / ROW_H) + 12);
    const key = a + ":" + b + ":" + S.file;
    if (F.last === key) return; F.last = key;
    const frag = document.createDocumentFragment();
    for (let i = a; i < b; i++) {
      const r = rows[i], g = r.gen && byId.get(r.gen), o = r.present ? (r.origin || "unknown") : "absent";
      frag.append(h("div", { class: "tt-frow" + (S.file === r.i ? " sel" : ""), role: "row", "data-i": i, style: { top: i * ROW_H + "px" } },
        h("span", { role: "cell", class: "tt-fpath", title: r.path }, r.path.includes("/") ? h("span", { class: "tt-fdir", text: r.path.slice(0, r.path.lastIndexOf("/") + 1) }) : null, h("span", { class: "tt-fbase", text: base(r.path) })),
        h("span", { role: "cell", class: "tt-num", text: fmtBytes(r.bytes) }), h("span", { role: "cell", class: "tt-muted", text: r.sha ? r.sha.slice(0, 8) : "no hash" }),
        h("span", { role: "cell", class: "tt-o-" + o, text: o[0].toUpperCase() + o.slice(1) }),
        h("span", { role: "cell", class: "tt-muted", text: g ? (g.kind === "call" ? g.tool : clip(oneLine(cmdText(g.command)), 60)) + " \u00b7 " + label(g.agent) : r.before ? "Older than the run" : "" })));
    }
    $.fBody.replaceChildren(frag);
  }
  function selectFile(r, silent) {
    if (!r) return;
    S.file = r.i;
    for (const el of $.fBody.querySelectorAll(".tt-frow")) el.classList.toggle("sel", F.rows[+el.dataset.i] === r);
    const node = r.node && byId.get(r.node);
    $.fSide.replaceChildren(...fileSide(node || null, node ? null : r));
    if (!silent && r.sha) notify("f-" + r.sha.slice(0, 12));
  }
  function showFileRow(r, silent) {
    Object.assign(F, { q: "", origin: "", named: false, sort: "path" });
    S.file = r.i;
    setTab("files", true);
    const i = F.rows.indexOf(r);
    if (i >= 0) { $.fScroll.scrollTop = Math.max(0, i * ROW_H - $.fScroll.clientHeight / 2); drawFiles(); }
    selectFile(r, silent);
  }
  function showFilesOf(id) { Object.assign(F, { q: id.toLowerCase(), origin: "", named: false }); S.file = null; setTab("files", true); }

  // ── tabs and routing ─────────────────────────────────────────────────
  for (const k in $.views) $.main.append($.views[k]);
  function setTab(t, silent) {
    if (!$.views[t]) t = "agents";
    S.tab = t;
    for (const b of $.tabs.children) { const sel = b.dataset.tab === t; b.classList.toggle("on", sel); b.setAttribute("aria-selected", sel ? "true" : "false"); }
    for (const k in $.views) $.views[k].classList.toggle("on", k === t);
    if (t === "agents") refitGraph();
    else if (t === "prov") renderProv();
    else if (t === "timeline") renderTimeline();
    else if (t === "files") { renderFiles(); if (S.file != null && FROWS[S.file]) selectFile(FROWS[S.file], true); }
    if (!silent) notify(t === "agents" ? S.agent : t === "prov" ? S.prov : null);
  }
  function notify(id) {
    if (O.hash) { try { history.replaceState(null, "", id ? "#" + id : global.location.pathname + global.location.search); } catch (_) { /* a sandboxed frame */ } }
    if (O.onNavigate) O.onNavigate(id || null, { tab: S.tab, kind: id ? ((byId.get(id) || {}).kind || (String(id).startsWith("f-") ? "file" : null)) : null });
  }
  function resolveAnchor(id) {
    if (byId.has(id)) return { id };
    if (/^f-[0-9a-f]{4,}$/i.test(id)) {
      const p = id.slice(2).toLowerCase();
      for (const n of NODES) if (n.kind === "file" && n.sha256 && n.sha256.startsWith(p)) return { id: n.id };
      const r = FROWS.find(x => x.sha && x.sha.startsWith(p)); if (r) return { row: r };
    }
    if (/^(c|cmd)-/.test(id) && id.length >= 6) for (const n of acts) if (n.id.startsWith(id)) return { id: n.id };
    if (/^m-/.test(id)) { const k = "m-" + id.slice(2).replace(/^msg-/, ""); if (byId.has(k)) return { id: k }; }
    // the harness's id for a tool use (toolu_…, call_…, <agent>:item_3), as a host's own log has it
    for (const n of acts) if (n.tool_use_id && n.tool_use_id === id) return { id: n.id };
    return null;
  }
  function go(id, opts) {
    opts = opts || {};
    if (!id) { if (S.tab !== "agents") setTab("agents", true); closeAgent(opts.silent); return true; }
    if ($.views[id]) { setTab(id, opts.silent); return true; }
    const r = resolveAnchor(id);
    if (!r) { toast(`There is no ${id} in this trace.`); return false; }
    if (r.row) { showFileRow(r.row, opts.silent); return true; }
    const n = byId.get(r.id);
    if (n.kind === "agent") return n.id === "@system" ? false : openAgent(n.id, { silent: opts.silent });
    if (n.kind === "file") { openProv(n.id, opts.silent); return true; }
    return focusItem(n.id, opts.silent);
  }

  // ── find: anything by its id, an agent by name, calls by tool ────────
  const FIND_CAP = 30;
  const FIND = { list: [], at: 0 };
  function findMatches(text) {
    const raw = text.trim().replace(/^#/, ""), q = raw.toLowerCase(), out = [], seen = new Set();
    if (!q) return out;
    const add = (id, n, r) => { if (id !== "@system" && !seen.has(id)) { seen.add(id); out.push({ id, n, row: r }); } };
    const addRow = r => add("f-" + r.sha.slice(0, 12), null, r);
    // a whole id, as go() reads it: a pasted link lands on its node
    const hit = resolveAnchor(raw);
    if (hit) hit.row ? addRow(hit.row) : add(hit.id, byId.get(hit.id));
    for (const a of order) if (a.id.toLowerCase().includes(q) || String(a.label || "").toLowerCase().includes(q)) add(a.id, a);
    if (q.length >= 2) {
      for (const n of NODES) if (n.kind !== "agent" && n.id.toLowerCase().startsWith(q)) add(n.id, n);
      if (/^f-[0-9a-f]+$/.test(q)) { const p = q.slice(2); for (const r of FROWS) if (!r.node && r.sha && r.sha.startsWith(p)) addRow(r); }
    }
    for (const n of acts) if (String(toolKey(n) || "").toLowerCase().includes(q) || String(n.tool || "").toLowerCase().includes(q)) add(n.id, n);
    return out;
  }
  function findRow(m, i) {
    // the kind, the id, and a line that says which one it is
    const n = m.n;
    let kind, main, rest = "";
    if (!n || n.kind === "file") { kind = "File"; main = n ? (n.paths || [])[0] || n.id : m.row.path; }
    else if (n.kind === "agent") { kind = "Agent"; main = n.label || n.id; rest = n.external ? "the request" : shortModel(n.model) || n.engine || ""; }
    else if (n.kind === "message") { kind = n.event === "spawn" ? "Spawn" : "Message"; main = `${label(n.from)} \u2192 ${label(n.to)}`; rest = clip(oneLine(bodyText(n)), 120); }
    else {
      kind = { call: "Call", shell: "Shell", harness: "Harness" }[itemKind(n)];
      main = n.kind === "call" ? n.tool || "call" : isShell(n) ? "shell" : n.tool || "command";
      rest = [label(n.agent), off(n._t0), n.kind === "command" && isShell(n) ? clip(oneLine(cmdText(n.command)), 120) : ""].filter(Boolean).join(" \u00b7 ");
    }
    return h("div", { class: "tt-find-row", role: "option", id: `${uid}-f${i}`, "data-i": i, "aria-selected": "false" },
      h("span", { class: "tt-find-k", text: kind }), h("span", { class: "tt-find-id", text: m.id }),
      h("span", { class: "tt-find-t", title: main }, h("b", { text: main }), rest ? " " + rest : null,
        n && n.kind !== "agent" && isFail(n) ? h("span", { class: "tt-bad", text: " failed" }) : null));
  }
  function placeFind() {
    const r = root.getBoundingClientRect(), b = $.findIn.getBoundingClientRect();
    const w = Math.min(620, r.width - 12);
    $.findList.style.width = w + "px";
    $.findList.style.left = Math.max(6, Math.min(b.left - r.left, r.width - w - 6)) + "px";
    $.findList.style.top = b.bottom - r.top + 6 + "px";
  }
  function markFind(scroll) {
    const rows = $.findList.querySelectorAll(".tt-find-row");
    rows.forEach((el, i) => el.setAttribute("aria-selected", i === FIND.at ? "true" : "false"));
    const cur = rows[FIND.at];
    if (cur) $.findIn.setAttribute("aria-activedescendant", cur.id); else $.findIn.removeAttribute("aria-activedescendant");
    if (cur && scroll) cur.scrollIntoView({ block: "nearest" });
  }
  function renderFind() {
    const all = findMatches($.findIn.value);
    if (!$.findIn.value.trim()) return closeFind();
    FIND.list = all.slice(0, FIND_CAP); FIND.at = 0;
    $.findList.replaceChildren(...FIND.list.map(findRow),
      all.length ? (all.length > FIND_CAP ? h("div", { class: "tt-find-note", text: `${num(all.length - FIND_CAP)} more. Type more to narrow.` }) : "")
        : h("div", { class: "tt-find-note", text: "No agent, tool or id matches." }));
    closePops();
    $.findList.hidden = false; $.findIn.setAttribute("aria-expanded", "true");
    placeFind(); markFind(); $.findList.scrollTop = 0;
  }
  function closeFind() {
    if (!$.findIn) return;
    FIND.list = []; $.findList.hidden = true; $.findList.textContent = "";
    $.findIn.setAttribute("aria-expanded", "false"); $.findIn.removeAttribute("aria-activedescendant");
  }
  function pickFind(i) {
    const m = FIND.list[i]; if (!m) return;
    if (go(m.id) === false) return;
    $.findIn.value = ""; closeFind(); $.findIn.blur();
  }
  if ($.findIn) {
    on($.findIn, "input", renderFind);
    on($.findIn, "focus", () => { if ($.findIn.value.trim()) renderFind(); });
    on($.findIn, "blur", closeFind);
    on($.findIn, "keydown", e => {
      const open = !$.findList.hidden;
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        if (!open) { renderFind(); return; }
        const n = FIND.list.length; if (n) { FIND.at = (FIND.at + (e.key === "ArrowDown" ? 1 : n - 1)) % n; markFind(true); }
      } else if (e.key === "Enter") { e.preventDefault(); if (!open) renderFind(); pickFind(FIND.at); }
      else if (e.key === "Escape") { e.preventDefault(); if (open || $.findIn.value) { $.findIn.value = ""; closeFind(); } else $.findIn.blur(); }
    });
    on($.findList, "mousedown", e => e.preventDefault());   // the box keeps the focus, so the list stays for the click
    on($.findList, "click", e => { const el = e.target.closest(".tt-find-row"); if (el) pickFind(+el.dataset.i); });
  }

  on(O.page ? document : root, "keydown", e => {
    if (e.metaKey || e.ctrlKey || e.altKey || e.target.closest("input,select,textarea")) return;
    const t = { 1: "agents", 2: "prov", 3: "timeline", 4: "files" }[e.key];
    if (t) { setTab(t); return; }
    if (e.key === "Escape") { closePops(); return; }
    if (e.key === "/" || e.key === "g") {
      // "/" is the search of the view in front where it has one; "g" is the find box, from anywhere
      const own = e.key === "g" ? null : S.tab === "agents" && $.q && $.q.isConnected ? $.q : S.tab === "files" ? $.fq : null;
      const box = own || $.findIn;
      if (box) { e.preventDefault(); box.focus(); if (box === $.findIn) box.select(); }
    }
  });
  if (O.hash) on(global, "hashchange", () => { const id = decodeURIComponent(global.location.hash.slice(1)); if (id) go(id, { silent: true }); });
  if (typeof ResizeObserver === "function") {
    let w = 0;
    const ro = new ResizeObserver(() => { const nw = root.clientWidth; if (nw === w) return; w = nw; schedule(() => { if (S.tab === "timeline") renderTimeline(); else if (S.tab === "files") { F.last = ""; drawFiles(); } else if (S.tab === "agents") fitGraph(); if ($.findIn && !$.findList.hidden) placeFind(); }); });
    ro.observe(root); observers.push(ro);
  }

  // ── start ────────────────────────────────────────────────────────────
  renderGraph(); renderTree();
  const keep = { tab: S.tab, agent: S.agent };
  if (keep.agent && byId.has(keep.agent)) {
    openAgent(keep.agent, { silent: true });
    // the same data again, or more of it (a running session): stay where the reader was
    if (S.place && S.place.agent === keep.agent && $.seqScroll) { if (S.place.n > A.rendered) appendChunk(S.place.n - A.rendered); $.seqScroll.scrollTop = S.place.top; }
  } else S.agent = null;
  S.place = null;
  // a reader typing in the find box when the data was replaced goes on typing
  if (S.find != null && $.findIn) { $.findIn.value = S.find; $.findIn.focus(); }
  S.find = null;
  setTab(keep.tab, true);
  fitGraph();
  if (O.hash && global.location.hash.length > 1) go(decodeURIComponent(global.location.hash.slice(1)), { silent: true });
  else if (O.open) go(String(O.open).replace(/^#/, ""), { silent: true });

  return {
    go, themeChanged,
    dispose() {
      S.place = S.agent && $.seqScroll && $.seq ? { agent: S.agent, n: A.rendered, top: $.seqScroll.scrollTop } : null;
      S.find = $.findIn && document.activeElement === $.findIn ? $.findIn.value : null;
      ac.abort(); for (const t of timers) clearTimeout(t); timers.clear(); if (raf) cancelAnimationFrame(raf); if (A.io) A.io.disconnect(); for (const o of observers) o.disconnect(); root.textContent = "";
    },
  };
}

// ── the one global, and the standalone page ────────────────────────────
const api = { mount, version: "1" };
global.TooltraceViewer = api;
if (typeof document !== "undefined") {
  const start = () => {
    const el = document.querySelector("[data-tooltrace-standalone]"), src = document.getElementById("tooltrace-data");
    if (!el || !src || api.standalone) return;
    let theme = null;
    try { theme = localStorage.getItem("tooltrace-theme"); } catch (_) { /* no storage */ }
    api.standalone = mount(el, { data: JSON.parse(src.textContent) }, { hash: true, page: true, themeToggle: true, theme });
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start, { once: true }); else start();
}
})(typeof window !== "undefined" ? window : globalThis);
