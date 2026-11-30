/* ThermoBench dashboard: polls /api/state + /api/history, renders component cards,
   control widgets, param editors, and a temperature chart. */
"use strict";

const POLL_MS = 1000;
let specs = {};          // component descriptions from /api/components
let lastState = null;
let lastDiagram = "";    // last rendered scenario SVG (avoids needless DOM churn)
let activeTab = "plant"; // remembered across reloads

const TABS = ["plant", "components", "trends", "connections"];

async function api(path, opts) {
  const r = await fetch(path, opts);
  const j = await r.json().catch(() => ({ ok: false, error: "HTTP " + r.status }));
  if (!j.ok) throw new Error(j.error || ("HTTP " + r.status));
  return j;
}

function showError(msg) {
  const el = document.getElementById("error");
  if (!msg) { el.classList.add("hidden"); return; }
  el.textContent = msg;
  el.classList.remove("hidden");
}

function fmt(v) {
  if (typeof v === "boolean") return v ? "true" : "false";
  if (typeof v === "number") return Math.abs(v) >= 100 ? v.toFixed(0) : v.toFixed(2);
  return String(v);
}

function fmtTime(s) {
  s = Math.floor(s);
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), ss = s % 60;
  return [h, m, ss].map(x => String(x).padStart(2, "0")).join(":");
}

async function post(path, body) {
  try {
    await api(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
    showError(null);
    await refresh();
  } catch (e) { showError(e.message); }
}

async function refresh() {
  try {
    const st = await api("/api/state");
    lastState = st;
    render(st);
    // the drawing and the chart are only fetched while their tab is visible
    if (activeTab === "plant") await refreshDiagram();
    if (activeTab === "trends") await refreshChart();
    showError(null);
  } catch (e) { showError(e.message); }
}

async function refreshChart() {
  try {
    drawChart(await api("/api/history"));
  } catch (e) { /* chart is optional */ }
}

function setTab(name, remember = true) {
  if (!TABS.includes(name)) name = "plant";
  activeTab = name;
  if (remember) { try { localStorage.setItem("tb-tab", name); } catch (e) {} }
  for (const btn of document.querySelectorAll(".tabs .tab")) {
    const on = btn.dataset.tab === name;
    btn.classList.toggle("active", on);
    btn.setAttribute("aria-selected", on ? "true" : "false");
  }
  for (const panel of document.querySelectorAll(".tabpanel")) {
    panel.classList.toggle("active", panel.dataset.tab === name);
  }
  // load what the newly shown tab needs
  if (name === "plant") refreshDiagram();
  if (name === "trends") refreshChart();
}

async function refreshDiagram() {
  try {
    const r = await fetch("/api/diagram.svg", { cache: "no-store" });
    const svg = await r.text();
    if (svg === lastDiagram) return;
    lastDiagram = svg;
    const host = document.getElementById("diagram");
    if (host) host.innerHTML = svg;
  } catch (e) { /* diagram is optional */ }
}

// Cards are built once and then updated in place. Rebuilding them on every poll would
// close an open params panel and steal the focus from whatever is being edited.
const cards = new Map();      // component id -> { el, signature, sensors, controls, params }
let cardOrder = [];           // component ids, in the order they were laid out
let lastConns = "";
const openParams = new Set(); // params panels the user opened, kept across rebuilds
let specsRev = 0;             // bumped when the component descriptions arrive

function render(st) {
  document.getElementById("sim-name").textContent = st.status.name;
  const badge = document.getElementById("badge");
  badge.textContent = st.status.running ? "RUNNING" : "STOPPED";
  badge.className = "badge " + (st.status.running ? "run" : "stop");
  document.getElementById("sim-time").textContent = fmtTime(st.status.sim_time);
  document.getElementById("dt").textContent = st.status.dt;

  const host = document.getElementById("components");
  const ids = Object.keys(st.components);
  if (ids.length !== cardOrder.length || ids.some((id, i) => id !== cardOrder[i])) {
    host.innerHTML = "";                       // another scenario: lay the cards out again
    cards.clear();
    cardOrder = ids;
    for (const cid of ids) host.appendChild(buildCard(cid, st.components[cid]));
  }
  for (const cid of ids) updateCard(cid, st.components[cid]);

  const conns = document.getElementById("connections");
  const html = st.connections.map(c => `<li>${c.from} &rarr; ${c.to}</li>`).join("");
  if (html !== lastConns) { lastConns = html; conns.innerHTML = html; }
}

function signature(comp) {
  return [specsRev, comp.type, Object.keys(comp.sensors).join(","),
          Object.keys(comp.controls).join(","), Object.keys(comp.params).join(",")].join("|");
}

function buildCard(cid, comp) {
  const desc = specs[cid] || {};
  const card = document.createElement("div");
  card.className = "card comp";
  card.innerHTML = `<h3>${cid}<span class="type">${comp.type}</span></h3>`;
  const entry = { el: card, signature: signature(comp),
                  sensors: new Map(), controls: new Map(), params: new Map() };

  const sTable = document.createElement("table");
  sTable.className = "sensors";
  for (const name of Object.keys(comp.sensors)) {
    const spec = (desc.sensors || {})[name] || {};
    const tr = document.createElement("tr");
    tr.innerHTML = `<td>${name}</td><td class="val"></td><td class="unit">${spec.unit || ""}</td>`;
    entry.sensors.set(name, tr.querySelector("td.val"));
    sTable.appendChild(tr);
  }
  card.appendChild(sTable);

  const ctrlBox = document.createElement("div");
  ctrlBox.className = "controls";
  for (const name of Object.keys(comp.controls)) {
    const spec = (desc.controls || {})[name] || {};
    const w = renderControl(cid, name, comp.controls[name], spec);
    entry.controls.set(name, w.set);
    ctrlBox.appendChild(w.row);
  }
  card.appendChild(ctrlBox);

  const det = document.createElement("details");
  det.className = "params";
  det.innerHTML = "<summary>params (internal)</summary>";
  det.open = openParams.has(cid);
  det.addEventListener("toggle", () => {
    if (det.open) openParams.add(cid); else openParams.delete(cid);
  });
  const pBox = document.createElement("div");
  pBox.className = "params-list";
  for (const name of Object.keys(comp.params)) {
    const spec = (desc.params || {})[name] || {};
    const w = renderParam(cid, name, comp.params[name], spec);
    entry.params.set(name, w.set);
    pBox.appendChild(w.row);
  }
  det.appendChild(pBox);
  card.appendChild(det);

  cards.set(cid, entry);
  return card;
}

function updateCard(cid, comp) {
  const entry = cards.get(cid);
  if (!entry) return;
  if (entry.signature !== signature(comp)) {    // the component changed shape: rebuild it
    entry.el.replaceWith(buildCard(cid, comp));
    return;
  }
  for (const [name, cell] of entry.sensors) {
    const text = fmt(comp.sensors[name]);
    if (cell.textContent !== text) cell.textContent = text;
  }
  for (const [name, set] of entry.controls) set(comp.controls[name]);
  for (const [name, set] of entry.params) set(comp.params[name]);
}

function renderControl(cid, name, val, spec) {
  const row = document.createElement("div");
  row.className = "ctrl-row";
  const label = document.createElement("label");
  label.textContent = name;
  label.title = spec.description || name;
  row.appendChild(label);

  let setValue;
  if (spec.kind === "bool" && spec.momentary) {
    // pulsed control: hold the button to pulse, quick click = 1s pulse
    const btn = document.createElement("button");
    btn.textContent = "pulse";
    const send = (v, dur) => post(`/api/components/${cid}/controls/${name}`,
      dur ? { value: v, duration: dur } : { value: v });
    btn.addEventListener("pointerdown", e => { e.preventDefault(); send(true); });
    btn.addEventListener("pointerup", () => send(false));
    btn.addEventListener("pointerleave", () => send(false));
    btn.addEventListener("click", () => send(true, 1.0));
    row.appendChild(btn);
    const state = document.createElement("span");
    state.className = "unit";
    state.textContent = val ? "active" : "";
    row.appendChild(state);
    setValue = v => { state.textContent = v ? "active" : ""; };
  } else if (spec.kind === "bool") {
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = !!val;
    cb.addEventListener("change", () =>
      post(`/api/components/${cid}/controls/${name}`, { value: cb.checked }));
    row.appendChild(cb);
    setValue = v => { if (document.activeElement !== cb) cb.checked = !!v; };
  } else {
    const inp = document.createElement("input");
    inp.type = spec.kind === "number" ? "number" : "text";
    if (spec.kind === "number") { inp.step = "any"; if (spec.min !== null && spec.min !== undefined) inp.min = spec.min; if (spec.max !== null && spec.max !== undefined) inp.max = spec.max; }
    inp.value = val;
    inp.addEventListener("change", () =>
      post(`/api/components/${cid}/controls/${name}`, { value: inp.value }));
    row.appendChild(inp);
    const u = document.createElement("span");
    u.className = "unit";
    u.textContent = spec.unit || "";
    row.appendChild(u);
    setValue = v => { if (document.activeElement !== inp) inp.value = v; };
  }
  return { row, set: setValue };
}

function renderParam(cid, name, val, spec) {
  const row = document.createElement("div");
  row.className = "ctrl-row";
  const label = document.createElement("label");
  label.textContent = name;
  label.title = spec.description || name;
  row.appendChild(label);
  const inp = document.createElement("input");
  inp.type = spec.kind === "number" ? "number" : "text";
  if (spec.kind === "number") inp.step = "any";
  inp.value = val;
  inp.addEventListener("change", () =>
    post(`/api/components/${cid}/params/${name}`, { value: inp.value }));
  row.appendChild(inp);
  const u = document.createElement("span");
  u.className = "unit";
  u.textContent = spec.unit || "";
  row.appendChild(u);
  return { row, set: v => { if (document.activeElement !== inp) inp.value = v; } };
}

// ---- chart -----------------------------------------------------------------
const PALETTE = ["#4da3ff", "#4caf7d", "#ffb84d", "#e06060", "#b48cff", "#4dd0e1",
                 "#f06292", "#aed581", "#ff8a65", "#90a4ae"];

function drawChart(hist) {
  const canvas = document.getElementById("chart");
  const ctx = canvas.getContext("2d");
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (canvas.width !== w * dpr) { canvas.width = w * dpr; canvas.height = h * dpr; }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);

  const t = hist.t || [];
  const series = hist.series || {};
  const keys = Object.keys(series).filter(k =>
    /(temperature|supply_temp|slab_temp)$/.test(k) &&
    series[k].every(v => typeof v === "number"));
  if (!t.length || !keys.length) return;

  let tmin = t[0], tmax = t[t.length - 1];
  let vmin = Infinity, vmax = -Infinity;
  for (const k of keys) for (const v of series[k]) { if (v < vmin) vmin = v; if (v > vmax) vmax = v; }
  if (tmax === tmin) tmax = tmin + 1;
  if (vmax - vmin < 1) { vmin -= 1; vmax += 1; }
  const pad = { l: 44, r: 8, t: 8, b: 20 };
  const X = i => pad.l + (t[i] - tmin) / (tmax - tmin) * (w - pad.l - pad.r);
  const Y = v => pad.t + (1 - (v - vmin) / (vmax - vmin)) * (h - pad.t - pad.b);

  ctx.strokeStyle = "#2c3540";
  ctx.fillStyle = "#8494a3";
  ctx.font = "10px ui-monospace, monospace";
  ctx.lineWidth = 1;
  for (let g = 0; g <= 4; g++) {
    const v = vmin + (vmax - vmin) * g / 4;
    const y = Y(v);
    ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(w - pad.r, y); ctx.stroke();
    ctx.fillText(v.toFixed(0) + "°", 4, y + 3);
  }
  ctx.fillText(fmtTime(tmin), pad.l, h - 6);
  ctx.fillText(fmtTime(tmax), w - pad.r - 40, h - 6);

  const legend = document.getElementById("legend");
  legend.innerHTML = "";
  keys.forEach((k, i) => {
    const color = PALETTE[i % PALETTE.length];
    ctx.strokeStyle = color;
    ctx.lineWidth = 2;
    ctx.beginPath();
    series[k].forEach((v, j) => { const x = X(j), y = Y(v); j ? ctx.lineTo(x, y) : ctx.moveTo(x, y); });
    ctx.stroke();
    const item = document.createElement("span");
    item.innerHTML = `<span class="swatch" style="background:${color}"></span>${k}`;
    legend.appendChild(item);
  });
}

// ---- wire up buttons ---------------------------------------------------------
window.addEventListener("DOMContentLoaded", () => {
  document.getElementById("btn-start").addEventListener("click", () => post("/api/sim/start"));
  document.getElementById("btn-stop").addEventListener("click", () => post("/api/sim/stop"));
  document.getElementById("btn-restart").addEventListener("click", () => post("/api/sim/restart", { run: true }));
  document.getElementById("btn-step10").addEventListener("click", () => post("/api/sim/step", { steps: 10 }));
  document.getElementById("btn-step100").addEventListener("click", () => post("/api/sim/step", { steps: 100 }));
  for (const btn of document.querySelectorAll(".tabs .tab")) {
    btn.addEventListener("click", () => setTab(btn.dataset.tab));
  }
  let saved = "plant";
  try { saved = localStorage.getItem("tb-tab") || "plant"; } catch (e) {}
  // ?tab=components opens a specific tab (deep link; also used by the screenshot service)
  const wanted = new URLSearchParams(location.search).get("tab");
  setTab(wanted || saved, !wanted);
  api("/api/components").then(j => { specs = j.components; specsRev++; }).catch(() => {});
  refresh();
  setInterval(refresh, POLL_MS);
});
