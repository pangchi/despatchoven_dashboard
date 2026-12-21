"use strict";
/* Ovens overview: one card per oven, live values from /api/v1/ovens, 2 h sparkline per oven. */
const $ = (id) => document.getElementById(id);

async function api(path) {
  const r = await fetch("/api/v1" + path, { credentials: "same-origin", headers: { "X-Requested-With": "p3-dashboard" } });
  if (r.status === 401) { location.href = "/login?next=/"; throw new Error("unauthorized"); }
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}
const fmt = (v, d = 1) => (v === null || v === undefined || Number.isNaN(v)) ? "–" : Number(v).toFixed(d);
const dur = (s) => { s = Math.max(0, s | 0); return `${String(s / 3600 | 0).padStart(2, "0")}:${String((s % 3600) / 60 | 0).padStart(2, "0")}`; };
function tag(el, text, cls) {      // keeps marker classes such as oc-state
  el.textContent = text;
  el.classList.remove("ok", "bad", "warn");
  el.classList.add("tag");
  if (cls) el.classList.add(cls);
}
let names = {};

function paint(o) {
  const card = $("oven-" + o.oven.id);
  if (!card) { location.reload(); return; }           // oven list changed in Settings
  const q = (c) => card.querySelector(c), d = o.data, st = q(".oc-state");
  names[o.oven.id] = o.oven.name;
  card.classList.toggle("offline", o.oven.enabled && !o.comm_ok);
  card.classList.toggle("disabled", !o.oven.enabled);
  card.classList.remove("alarm", "running");
  if (!o.oven.enabled) tag(st, "disabled");
  else if (!o.comm_ok) { tag(st, o.comm_error ? "offline" : "connecting…", o.comm_error ? "bad" : ""); st.title = o.comm_error || ""; }
  else tag(st, o.run && o.run.id ? "running" : (d && d.state) || "online", o.run && o.run.id ? "warn" : "ok");
  if (!d || !o.comm_ok) {
    q(".oc-val").textContent = "–"; q(".oc-mode").textContent = "–"; q(".oc-run").textContent = o.oven.enabled ? "No data" : "Not being read";
    q(".oc-flags").replaceChildren();
    return;
  }
  q(".oc-val").textContent = d.sensor_break ? "OPEN" : fmt(d.pv);
  q(".oc-units").textContent = o.units ? " " + o.units : "";
  q(".oc-sp").textContent = fmt(d.sp);
  q(".oc-pw").textContent = fmt(d.power, 0) + " %";
  q(".oc-bar").style.width = Math.min(100, Math.max(0, d.power || 0)) + "%";
  let mode = d.mode_label || "–";
  if (d.current_mode === 4) {
    mode += ` · #${d.selected_profile} ${d.profile_status_label} · seg ${d.active_segment}`;
    const tm = d.timing;
    if (tm && tm.progress != null) mode += ` · ${Math.round(tm.progress)} %`;
    if (tm && tm.eta) mode += ` · ends ~${new Date(tm.eta).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
  }
  else if (d.current_mode === 3) mode += d.timer_status ? " · running · " + dur(d.timer_remaining) + " left" : " · stopped";
  else if (d.current_mode === 2) mode += d.manual_status ? " · running" : " · stopped";
  q(".oc-mode").textContent = mode;
  const r = o.run || {};
  q(".oc-run").textContent = r.id
    ? `Run #${r.id} · ${runTitle(r)}${r.label ? " · " + r.label : ""} · ${fmtDur((Date.now() - new Date(r.started_at)) / 1000)}`
    : (r.next_label ? `Next run: ${r.next_label}` : "No run in progress");
  const flags = [];
  if (d.hl_tripped) flags.push(["HIGH LIMIT", "bad"]);
  if (d.sensor_break) flags.push(["TC open", "bad"]);
  for (let i = 0; i < 5; i++) if (d.alarm_bits & (1 << i)) flags.push([`Alarm ${i + 1}`, "warn"]);
  if (d.profile_status === 2) flags.push(["Held", "warn"]);
  q(".oc-flags").replaceChildren(...flags.map(([t, c]) => { const s = document.createElement("span"); tag(s, t, c); return s; }));
  card.classList.toggle("alarm", flags.some((f) => f[1] === "bad"));
  card.classList.toggle("running", !!r.id);
}

async function refresh() {
  let res;
  try { res = await api("/ovens"); } catch (e) { tag($("conn"), "server unreachable", "bad"); return; }
  const en = res.ovens.filter((o) => o.oven.enabled), ok = en.filter((o) => o.comm_ok).length;
  if (res.paused) tag($("conn"), "paused: " + res.paused, "warn");
  else tag($("conn"), `${ok}/${en.length} ovens online`, ok === en.length ? "ok" : (ok ? "warn" : "bad"));
  tag($("dbtag"), res.db_ok ? "DB ok" : "DB error", res.db_ok ? "ok" : "bad");
  if (res.db_error) $("dbtag").title = res.db_error;
  const ids = res.ovens.map((o) => String(o.oven.id)).join(",");
  const shown = [...document.querySelectorAll(".ovencard")].map((c) => c.dataset.id).join(",");
  if (ids !== shown) { location.reload(); return; }
  res.ovens.forEach(paint);
}

async function charts() {
  const now = Date.now();
  for (const card of document.querySelectorAll(".ovencard")) {
    try {
      const res = await api(`/telemetry?oven=${card.dataset.id}&minutes=120&max_points=240`);
      const rows = res.rows.map((r) => ({ t: Date.parse(r.ts), pv: r.pv, sp: r.sp, hl: r.hl_pv, pw: r.power }));
      // a newly added oven has only a few minutes of data: span what there is (at least 10 min)
      const t1 = Date.parse(res.end), t0 = Math.max(Date.parse(res.start), Math.min(rows.length ? rows[0].t : t1, t1 - 600000));
      drawChart(card.querySelector(".oc-chart"), rows, t0, t1, { mini: true, height: 70, empty: "No data in the last 2 h" });
    } catch (e) { /* card shows status */ }
  }
}

async function events() {
  try {
    const ev = await api("/events?limit=30");
    names = { ...names, ...(ev.ovens || {}) };
    $("events").replaceChildren(...ev.events.map((e) => eventRow(e, { ovens: names })));
  } catch (e) { /* ignore */ }
}

refresh(); charts(); events();
setInterval(refresh, 2000);
setInterval(charts, 30000);
setInterval(events, 15000);
window.addEventListener("resize", charts);
