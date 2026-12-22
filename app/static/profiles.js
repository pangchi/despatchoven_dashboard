"use strict";
const $ = (id) => document.getElementById(id);
const el = (tag, props = {}, ...kids) => {
  const e = Object.assign(document.createElement(tag), props);
  kids.flat().forEach((k) => k != null && e.append(k));
  return e;
};
const KIND = document.body.dataset.kind, LEVEL = document.body.dataset.level;
const IS_PW_SETTINGS = KIND === "password";
const OVEN = document.body.dataset.oven || "1";           // every call is about this oven
const withOven = (path) => path + (path.includes("?") ? "&" : "?") + "oven=" + OVEN;
let dir = null;          // directory from the server
let cur = null;          // profile being edited (working copy)
let orig = null;         // as read from the controller (JSON string) - null for a new profile
let isNew = false, vtimer = null;

const TYPES = { ramp_time: "Ramp (time)", ramp_rate: "Ramp (rate)", step: "Step", dwell: "Dwell", hold: "Hold",
  loop: "Loop", join: "Join profile", end: "End", repeat_end: "Repeat, then end" };
const END_ACTIONS = ["Control off", "Hold last setpoint", "Control off, keep events"];
// Event names come from Settings > Profile events (EVENT_NAMES). For the standard names a short
// description of what the output usually does on a Despatch oven is shown too.
const EVENT_DESC = {
  "cooling": "cooling fan (or cooling-water solenoid on inert models): faster cool-down, low setpoints",
  "end of cycle": "signals that the profile has finished (spare relay on some revisions)",
  "unused": "no output wired to it on a standard LCC/LCD1-16 (Despatch C-244 relay table: relay 2 unused)",
  "n2 purge": "high-flow nitrogen purge valve: displaces oxygen before heating",
  "n2 maintain": "low-flow nitrogen valve: keeps an inert atmosphere during ramps and soaks",
  "end of cycle / door": "end of cycle, or damper / door interlock (custom wiring)",
};
const EVENT_NAMES = [1, 2, 3, 4, 5].map((n) => ((document.body.dataset.events || "").split("|")[n - 1] || "").trim());
const evName = (n) => EVENT_NAMES[n - 1] || "";
const evTitle = (n) => `Event ${n}` + (evName(n) ? ` – ${evName(n)}` : "") +
  (EVENT_DESC[evName(n).toLowerCase()] ? `: ${EVENT_DESC[evName(n).toLowerCase()]}` : "");
function drawEventLegend() {
  const box = $("evlegend"); if (!box) return;
  const items = [1, 2, 3, 4, 5].map((n) => {
    const d = EVENT_DESC[evName(n).toLowerCase()];
    return el("div", { className: "ev" }, el("span", { className: "evno", textContent: n }),
      el("b", { textContent: evName(n) || `Event ${n}` }), d ? el("span", { className: "muted", textContent: " – " + d }) : "");
  });
  box.replaceChildren(el("div", { className: "evhead" }, el("b", { textContent: "Events" }),
    el("span", { className: "muted small", textContent: " – each ticked event is on for that whole segment and switches the relay set to that event (Output configuration). On an End segment it stays on after the profile only with “Control off, keep events” or “Hold last setpoint”." }),
    IS_PW_SETTINGS ? el("a", { className: "small", href: "/settings#sec_events", textContent: " Rename…" }) : ""), ...items);
}
const HOLD_TYPES = ["Off", "Above SP", "Below SP", "Band (±)"];

async function call(path, method = "GET", body) {
  const opt = { method, credentials: "same-origin", headers: { "X-Requested-With": "p3-dashboard" } };
  if (body !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
  const r = await fetch(withOven(path), opt);
  if (r.status === 401) { location.href = "/login?next=" + encodeURIComponent("/profiles?oven=" + OVEN); throw new Error("not signed in"); }
  const j = await r.json().catch(() => ({}));
  if (!r.ok) { const e = new Error(j.error || r.statusText); e.problems = j.problems; e.status = r.status; throw e; }
  return j;
}

// ---------------------------------------------------------------- time helpers
const pad = (n) => String(n).padStart(2, "0");
const hms = (s) => { s = Math.max(0, Math.round(+s || 0)); return `${pad(Math.floor(s / 3600))}:${pad(Math.floor(s % 3600 / 60))}:${pad(s % 60)}`; };
function parseHms(v) {
  v = String(v || "").trim(); if (!v) return 0;
  const p = v.split(":").map((x) => Number(x));
  if (p.some((x) => !isFinite(x) || x < 0)) return NaN;
  if (p.length === 3) return p[0] * 3600 + p[1] * 60 + p[2];
  if (p.length === 2) return p[0] * 3600 + p[1] * 60;
  return p[0];
}
const hhmm = (s) => `${pad(Math.floor((+s || 0) / 3600) % 24)}:${pad(Math.floor((+s || 0) % 3600 / 60))}`;
const fromHhmm = (v) => { const [h, m] = String(v || "0:0").split(":").map(Number); return (h || 0) * 3600 + (m || 0) * 60; };
const units = () => (dir && dir.units) || "°";

// ---------------------------------------------------------------- permissions
function writeBlock() {
  if (!dir) return "Reading from the controller…";
  if (KIND !== "password") return "View only – sign in with the password to edit profiles.";
  if (!dir.write_enabled) return "Profile writing is turned off. Turn it on in Settings → Control & safety → Profile writing.";
  if (dir.running) return "A profile is running, held or delayed – stop it before changing profiles.";
  return null;
}
function applyPermissions() {
  const why = writeBlock();
  const b = $("banner");
  b.hidden = !why; b.textContent = why || "";
  if (why && KIND !== "password") {
    b.append(" ", el("a", { href: "/login?next=/profiles", textContent: "Sign in" }));
  } else if (why && !dir.write_enabled) {
    b.append(" ", el("a", { href: "/settings", textContent: "Open Settings" }));
  }
  document.querySelectorAll(".editonly").forEach((x) => { x.disabled = !!why; });
  $("editor").classList.toggle("locked", !!why);
}

// ---------------------------------------------------------------- directory
const cache = {};          // profile number -> profile as read from the oven, or {error}
let readAt = null, reading = false;

function metaText(n) {
  const c = cache[n];
  if (!c) return "…";
  if (c.error) return "⚠ not read – click to retry";
  return `${c.segments.length} seg · ${fmtDur(simulate(c, 25).total)}`;
}
function updateMeta(n) {
  const m = document.querySelector(`#dir li[data-n="${n}"] .meta`);
  if (m) { m.textContent = metaText(n); m.classList.toggle("err", !!(cache[n] && cache[n].error)); }
}
function readStatus(text) { $("readstatus").textContent = text; }

async function loadDir() {
  try { dir = await call("/api/v1/profiles"); }
  catch (e) { $("dir").replaceChildren(el("li", { className: "err", textContent: e.message })); applyPermissions(); return false; }
  if (dir.free_segments == null) {          // e.g. refused while a profile runs
    $("memory").replaceChildren(el("span", { className: "muted small",
      textContent: `${dir.profiles.length} of 64 profiles · ${dir.free_note || "segment memory unavailable"}` }));
  } else {
    const used = dir.max_segments - dir.free_segments;
    $("memory").replaceChildren(
      el("div", { className: "bar" }, el("i", { style: `width:${Math.round(used / dir.max_segments * 100)}%` })),
      el("span", { className: "muted small", textContent: `${used} of ${dir.max_segments} segments used · ${dir.profiles.length} of 64 profiles` }));
  }
  const inDir = new Set(dir.profiles.map((p) => p.number));
  Object.keys(cache).forEach((n) => { if (!inDir.has(+n)) delete cache[n]; });     // deleted elsewhere
  $("dir").replaceChildren(...(dir.profiles.length ? dir.profiles.map((p) => {
    const li = el("li", { tabIndex: 0 }, el("b", { textContent: "#" + p.number }),
      el("span", { className: "pname" }, el("span", { textContent: p.name }), el("span", { className: "meta", textContent: metaText(p.number) })));
    if (dir.selected === p.number) li.append(el("span", { className: "tag", textContent: "selected" }));
    li.dataset.n = p.number;
    li.onclick = () => openProfile(p.number);
    li.onkeydown = (e) => { if (e.key === "Enter") openProfile(p.number); };
    return li;
  }) : [el("li", { className: "muted", textContent: "No profiles in the controller yet." })]));
  markActive();
  applyPermissions();
  return true;
}

/* Read the given profiles from the oven into the cache, one after another (first = first read).
   onFirst(n) runs as soon as the first one has been read, so it can be shown while the rest load. */
async function readProfiles(nums, onFirst) {
  reading = true;
  $("reload").disabled = true;
  for (let i = 0; i < nums.length; i++) {
    const n = nums[i];
    readStatus(`Reading ${i + 1} of ${nums.length} from the oven…`);
    try { cache[n] = await call("/api/v1/profiles/" + n); }
    catch (e) { cache[n] = { error: e.message }; }
    updateMeta(n);
    if (i === 0 && onFirst) onFirst(n);
  }
  reading = false;
  $("reload").disabled = false;
  readAt = new Date();
  const failed = nums.filter((n) => cache[n] && cache[n].error).length;
  readStatus(`Read from the oven at ${readAt.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}` +
    (failed ? ` · ${failed} could not be read` : ""));
}

/* First visit: list, then read every profile; open ?n=, else the profile selected on the oven, else the first. */
async function init() {
  if (!(await loadDir())) return;
  const nums = dir.profiles.map((p) => p.number);
  if (!nums.length) { readStatus(""); return; }
  const want = new URLSearchParams(location.search).get("n");
  const first = [want != null ? +want : null, dir.selected, nums[0]].find((n) => n != null && nums.includes(n));
  const order = [first, ...nums.filter((n) => n !== first)];
  await readProfiles(order, (n) => { if (!cur) openProfile(n); });
}

/* ↻: read everything again; re-open the current profile with the fresh copy unless it has unsaved changes. */
async function reloadAll() {
  if (reading) return;
  Object.keys(cache).forEach((k) => delete cache[k]);
  if (!(await loadDir())) return;
  const nums = dir.profiles.map((p) => p.number);
  const keep = cur && !isNew ? cur.number : null;
  const order = keep != null && nums.includes(keep) ? [keep, ...nums.filter((n) => n !== keep)] : nums;
  await readProfiles(order, (n) => { if (n === keep && !isDirty()) openProfile(n, true); });
  if (!nums.length) readStatus("");
}

function markActive() {
  document.querySelectorAll("#dir li").forEach((li) => li.classList.toggle("on", cur && !isNew && +li.dataset.n === cur.number));
}

// ---------------------------------------------------------------- open / new
function confirmLeave() { return !isDirty() || confirm("Discard unsaved changes to this profile?"); }
async function openProfile(n, quiet) {
  if (!quiet && !confirmLeave()) return;
  let p = cache[n];
  if (!p || p.error) {                       // not read yet (or failed): read it now
    msg("Reading profile #" + n + " from the oven…", "");
    try { p = cache[n] = await call("/api/v1/profiles/" + n); updateMeta(n); }
    catch (e) { cache[n] = { error: e.message }; updateMeta(n); msg(e.message, "err"); return; }
  }
  cur = JSON.parse(JSON.stringify(p)); orig = JSON.stringify(strip(p)); isNew = false;
  render(); msg("", "");
  if (p.events_known === false) msg("This controller does not report segment events – events are shown as off.", "err");
}
function newProfile(base) {
  if (!confirmLeave()) return;
  const usedNums = new Set(dir.profiles.map((p) => p.number));
  let n = 0; while (usedNums.has(n) && n < 64) n++;
  if (n >= 64) { alert("All 64 profile numbers are in use."); return; }
  cur = base ? JSON.parse(JSON.stringify(base)) : {
    name: "NEW", start_signal: 0, start_time: 0, start_day: 11, starting_sp: 1, recovery: 0, recovery_time: 0, abort: 0, cycles: 1,
    segments: [{ type: "ramp_time", a: 1800, b: 100, hold_type: 0, hold_value: 0, events: 0 },
               { type: "dwell", a: 3600, b: 0, hold_type: 0, hold_value: 0, events: 0 },
               { type: "end", a: 0, b: 0, hold_type: 0, hold_value: 0, events: 0 }] };
  cur.number = n; isNew = true; orig = null;
  render();
}
const strip = (p) => ({ name: p.name, start_signal: p.start_signal, start_time: +p.start_time, start_day: p.start_day, starting_sp: p.starting_sp,
  recovery: p.recovery, recovery_time: +p.recovery_time, abort: p.abort, cycles: p.cycles,
  segments: p.segments.map((s) => ({ type: s.type, a: +s.a, b: +s.b, hold_type: s.hold_type, hold_value: +s.hold_value, events: s.events })) });
const isDirty = () => cur && (isNew || JSON.stringify(strip(cur)) !== orig);

// ---------------------------------------------------------------- render
function render() {
  $("empty").hidden = true; $("editor").hidden = false; $("restorebox").hidden = true; $("backupbox").hidden = true;
  $("etitle").textContent = isNew ? "New profile" : `Profile #${cur.number}`;
  const usedNums = new Set(dir.profiles.map((p) => p.number));
  $("h_number").replaceChildren(...Array.from({ length: 64 }, (_, i) => i)
    .filter((i) => !isNew ? i === cur.number : !usedNums.has(i))
    .map((i) => el("option", { value: i, textContent: "#" + i })));
  $("h_number").value = cur.number; $("h_number").disabled = !isNew;
  $("h_name").value = cur.name;
  $("h_inf").checked = cur.cycles >= 10000;
  $("h_cycles").value = cur.cycles >= 10000 ? "" : cur.cycles; $("h_cycles").disabled = $("h_inf").checked;
  $("h_start").value = cur.start_signal;
  $("h_delay").value = hms(cur.start_time);
  $("h_tod").value = hhmm(cur.start_time);
  $("h_day").value = cur.start_day || 11;
  $("h_recovery").value = cur.recovery;
  $("h_rtime").value = hms(cur.recovery_time);
  $("h_abort").value = cur.abort;
  showDeps();
  renderSegs();
  $("dl").href = "data:application/json," + encodeURIComponent(JSON.stringify({ format: "protocol3-profiles", version: 1,
    profiles: [{ number: cur.number, ...strip(cur) }] }, null, 2));
  $("dl").download = `profile-${cur.number}-${cur.name || "unnamed"}.json`;
  $("del").hidden = isNew; $("copy").hidden = isNew; $("run").hidden = isNew;
  markActive(); changed(false);
}
function showDeps() {
  const st = +$("h_start").value;
  $("w_delay").hidden = st !== 1; $("w_tod").hidden = st !== 2; $("w_day").hidden = st !== 2;
  $("w_rtime").hidden = +$("h_recovery").value !== 4;
}

function numInput(val, opts, onchange) {
  const i = el("input", { type: "number", value: val, step: opts.step || "any", className: opts.cls || "narrow" });
  if (opts.min != null) i.min = opts.min; if (opts.max != null) i.max = opts.max;
  i.oninput = () => onchange(i.value === "" ? NaN : +i.value);
  return i;
}
function timeInput(sec, onchange) {
  const i = el("input", { value: hms(sec), className: "mid", placeholder: "hh:mm:ss" });
  i.oninput = () => onchange(parseHms(i.value));
  return i;
}
function selectInput(options, val, onchange) {
  const s = el("select", {}, ...options.map(([v, t]) => el("option", { value: v, textContent: t })));
  s.value = val; s.onchange = () => onchange(s.value);
  return s;
}

function settingsFor(s, i) {
  const set = (k) => (v) => { s[k] = v; changed(); };
  const u = units();
  switch (s.type) {
    case "ramp_time": return [el("span", { textContent: "to " }), numInput(s.b, {}, set("b")), ` ${u} in `, timeInput(s.a, set("a"))];
    case "ramp_rate": return [el("span", { textContent: "to " }), numInput(s.b, {}, set("b")), ` ${u} at `, numInput(s.a, { min: 0.001, max: 9999.9 }, set("a")), ` ${u}/h`];
    case "step": return [el("span", { textContent: "jump to " }), numInput(s.b, {}, set("b")), ` ${u}`];
    case "dwell": return [el("span", { textContent: "hold the setpoint for " }), timeInput(s.a, set("a"))];
    case "hold": {
      const w = [selectInput([[0, "until the operator releases it"], [1, "until a time of day"]], s.a, (v) => { s.a = +v; changed(); renderSegs(); })];
      if (+s.a === 1) { const t = el("input", { type: "time", value: hhmm(s.b), className: "mid" }); t.oninput = () => { s.b = fromHhmm(t.value); changed(); }; w.push(" ", t); }
      return w;
    }
    case "loop": {
      const opts = Array.from({ length: i }, (_, k) => [k + 1, "segment " + (k + 1)]);
      if (!opts.length) return [el("span", { className: "err", textContent: "a loop needs an earlier segment" })];
      if (!(s.b >= 1 && s.b <= i)) s.b = 1;
      return ["back to ", selectInput(opts, s.b, (v) => { s.b = +v; changed(); }), " repeat ", numInput(s.a || 1, { min: 1, max: 9999, step: 1 }, set("a")), " times"];
    }
    case "join": {
      const opts = dir.profiles.filter((p) => p.number !== cur.number).map((p) => [p.number, `#${p.number} ${p.name}`]);
      if (!opts.length) return [el("span", { className: "err", textContent: "no other profile to join" })];
      if (!opts.some(([n]) => n === s.b)) s.b = opts[0][0];
      return ["then run ", selectInput(opts, s.b, (v) => { s.b = +v; changed(); })];
    }
    case "end": return ["then ", selectInput(END_ACTIONS.map((t, k) => [k, t]), s.a, (v) => { s.a = +v; changed(); })];
    case "repeat_end": return ["repeat the profile ", numInput(s.b || 1, { min: 1, max: 9999, step: 1 }, set("b")), " times, then ",
      selectInput(END_ACTIONS.map((t, k) => [k, t]), s.a, (v) => { s.a = +v; changed(); })];
  }
  return [];
}

function renderSegs() {
  drawEventLegend();
  const segs = cur.segments;
  $("segcount").textContent = `${segs.length} segment${segs.length === 1 ? "" : "s"}`;
  $("segs").replaceChildren(...segs.map((s, idx) => {
    const i = idx + 1, isLast = idx === segs.length - 1;
    const typeSel = selectInput(Object.entries(TYPES).filter(([k]) => isLast ? true : !["end", "repeat_end"].includes(k)),
      s.type, (v) => { const old = s.type; s.type = v; defaults(s, old); changed(); renderSegs(); });
    const canHold = ["ramp_time", "ramp_rate", "dwell"].includes(s.type);
    const holdCell = canHold ? [selectInput(HOLD_TYPES.map((t, k) => [k, t]), s.hold_type, (v) => { s.hold_type = +v; if (+v && !s.hold_value) s.hold_value = 5; changed(); renderSegs(); }),
      s.hold_type ? [" ", numInput(s.hold_value, { min: 0.1, cls: "tiny" }, (v) => { s.hold_value = v; changed(); }), " " + units()] : null]
      : [el("span", { className: "muted", textContent: "–" })];
    const ev = el("span", { className: "evs" }, ...[1, 2, 3, 4, 5].map((n) => {
      const cb = el("input", { type: "checkbox", checked: !!(s.events & (1 << (n - 1))), title: evTitle(n) });
      cb.onchange = () => { s.events = cb.checked ? (s.events | (1 << (n - 1))) : (s.events & ~(1 << (n - 1))); changed(); };
      return el("label", { title: evTitle(n) }, cb, String(n));
    }));
    const btn = (t, title, fn, dis) => { const b = el("button", { type: "button", className: "btn tiny editonly", textContent: t, title }); b.onclick = fn; if (dis) b.disabled = true; return b; };
    const move = (d) => { const j = idx + d; [segs[idx], segs[j]] = [segs[j], segs[idx]]; changed(); renderSegs(); };
    const acts = el("span", { className: "segacts" },
      btn("↑", "Move up", () => move(-1), idx === 0 || isLast),
      btn("↓", "Move down", () => move(1), idx >= segs.length - 2),
      btn("+", "Insert a segment after this one", () => { insertSeg(isLast ? idx : idx + 1); }),
      btn("✕", "Delete segment", () => { deleteSeg(idx); }, isLast));
    return el("tr", {}, el("td", { className: "num", textContent: i }), el("td", {}, typeSel),
      el("td", { className: "settings" }, ...settingsFor(s, idx)), el("td", { className: "nowrap" }, ...holdCell),
      el("td", {}, ev), el("td", {}, acts));
  }));
  applyPermissions();
}
const blank = (type) => defaults({ type, a: 0, b: 0, hold_type: 0, hold_value: 0, events: 0 });
function defaults(s, oldType) {
  const sp = s.b;
  const d = { ramp_time: [1800, sp || 100], ramp_rate: [60, sp || 100], step: [0, sp || 100], dwell: [3600, 0], hold: [0, 0],
    loop: [1, 1], join: [0, 0], end: [0, 0], repeat_end: [0, 2] }[s.type];
  if (!["ramp_time", "ramp_rate", "step"].includes(s.type) || !["ramp_time", "ramp_rate", "step"].includes(oldType)) s.b = d[1];
  if (s.type !== oldType) s.a = d[0];
  if (!["ramp_time", "ramp_rate", "dwell"].includes(s.type)) { s.hold_type = 0; s.hold_value = 0; }
  return s;
}

// ---------------------------------------------------------------- header inputs
function readHeader() {
  cur.name = $("h_name").value.trim();
  cur.cycles = $("h_inf").checked ? 10000 : (parseInt($("h_cycles").value, 10) || 0);
  cur.start_signal = +$("h_start").value;
  cur.start_time = cur.start_signal === 1 ? parseHms($("h_delay").value) : cur.start_signal === 2 ? fromHhmm($("h_tod").value) : 0;
  // the controller refuses day 0 even without a timed start: keep a valid day (11 = all week)
  cur.start_day = cur.start_signal === 2 ? +$("h_day").value : (cur.start_day >= 1 && cur.start_day <= 11 ? cur.start_day : 11);
  cur.recovery = +$("h_recovery").value;
  cur.recovery_time = cur.recovery === 4 ? parseHms($("h_rtime").value) : 0;
  cur.abort = +$("h_abort").value;
  if (isNew) cur.number = +$("h_number").value;
}
["h_name", "h_cycles", "h_delay", "h_tod", "h_rtime"].forEach((id) => $(id).addEventListener("input", () => { readHeader(); changed(); }));
["h_start", "h_day", "h_recovery", "h_abort", "h_number"].forEach((id) => $(id).addEventListener("change", () => { readHeader(); showDeps(); changed(); }));
$("h_inf").onchange = () => { $("h_cycles").disabled = $("h_inf").checked; if (!$("h_inf").checked && !$("h_cycles").value) $("h_cycles").value = 1; readHeader(); changed(); };

// ---------------------------------------------------------------- change tracking, validation, preview
function changed(markDirty = true) {
  $("dirty").hidden = !isDirty();
  preview();
  clearTimeout(vtimer); vtimer = setTimeout(validateNow, 350);
}
async function validateNow() {
  if (!cur) return;
  const ownSegs = isNew ? 0 : (JSON.parse(orig || "{}").segments || []).length;
  try {
    const r = await call("/api/v1/profiles/validate", "POST", { number: cur.number, profile: strip(cur),
      existing: dir.profiles.map((p) => p.number).concat([cur.number]), free_segments: dir.free_segments == null ? null : dir.free_segments + ownSegs });
    showProblems(r.problems);
  } catch (e) { showProblems([e.message]); }
}
function showProblems(list) {
  $("problems").replaceChildren(...list.map((p) => el("li", { textContent: p })));
  $("save").dataset.invalid = list.length ? "1" : "";
}

function simulate(p, startSp) {
  const pts = [], notes = [];
  let t = 0, sp = startSp, i = 0, guard = 0;
  const loopsLeft = {};
  const add = (seg) => pts.push({ t: t * 1000, sp, seg });
  while (i < p.segments.length && guard++ < 5000) {
    const s = p.segments[i], n = i + 1;
    add(n);
    if (s.type === "ramp_time") { t += +s.a || 0; sp = +s.b; }
    else if (s.type === "ramp_rate") { t += s.a > 0 ? Math.abs(+s.b - sp) / s.a * 3600 : 0; sp = +s.b; }
    else if (s.type === "step") { sp = +s.b; add(n); }
    else if (s.type === "dwell") { t += +s.a || 0; }
    else if (s.type === "hold") notes.push(`segment ${n} waits ${+s.a === 1 ? "until " + hhmm(s.b) : "for the operator"}`);
    else if (s.type === "loop") {
      if (loopsLeft[i] === undefined) loopsLeft[i] = Math.min(+s.a || 0, 200);
      if (loopsLeft[i] > 0) { loopsLeft[i]--; i = Math.max(0, (+s.b || 1) - 1); continue; }
      delete loopsLeft[i];
    } else if (s.type === "join") { notes.push(`then joins profile #${s.b}`); break; }
    else if (s.type === "end" || s.type === "repeat_end") {
      notes.push(`${s.type === "repeat_end" ? `whole sequence repeats ${s.b}×, ` : ""}then ${END_ACTIONS[+s.a] || "?"}`.replace(/^then/, "Then"));
      break;
    }
    i++;
  }
  pts.push({ t: t * 1000, sp, seg: null });
  if (p.cycles > 1) notes.push(p.cycles >= 10000 ? "profile cycles forever" : `profile runs ${p.cycles}×`);
  return { pts, total: t, notes };
}
function preview() {
  const sim = simulate(cur, 25);
  const rows = sim.pts.map((r) => ({ t: r.t, sp: r.sp, seg: r.seg }));
  drawChart($("preview"), rows, 0, Math.max(1000, sim.total * 1000), { segments: true, elapsed: true, height: 240, noGaps: true, empty: "Nothing to show" });
  $("duration").textContent = `· about ${fmtDur(sim.total)} from 25 ${units()}` + (cur.cycles > 1 ? " per cycle" : "");
  $("pnotes").textContent = sim.notes.join(" · ");
}

// ---------------------------------------------------------------- actions
function msg(t, cls) { $("msg").className = "msg " + (cls || ""); $("msg").textContent = t; }
$("editor").onsubmit = async (e) => {
  e.preventDefault();
  readHeader();
  if ($("save").dataset.invalid && !confirm("The profile has problems (listed above). The controller will refuse it. Send anyway?")) return;
  const target = cur.number;
  const exists = dir.profiles.some((p) => p.number === target);
  if (exists && !isNew) {
    // someone may have changed it on the keypad since it was read: compare with the oven before overwriting
    try {
      const now = await call("/api/v1/profiles/" + target);
      if (JSON.stringify(strip(now)) !== orig &&
          !confirm(`Profile #${target} was changed on the controller since it was read (${readAt ? readAt.toLocaleTimeString() : "earlier"}).\n\nOverwrite those changes with this version?`)) {
        cache[target] = now; updateMeta(target); msg("Not saved. ↻ shows the controller's current version.", "err"); return;
      }
    } catch (e) { /* the save itself will report controller problems */ }
  }
  if (!confirm(`${exists ? "Replace" : "Create"} profile #${target} “${cur.name}” in the controller?` +
    (exists ? "\n\nThe current version is backed up first." : ""))) return;
  $("save").disabled = true; msg("Writing to the controller…", "");
  try {
    const r = await call("/api/v1/profiles/" + target, "PUT", { profile: strip(cur), reason: isNew ? "create" : "edit" });
    cache[target] = r.profile; cur = JSON.parse(JSON.stringify(r.profile)); orig = JSON.stringify(strip(cur)); isNew = false;
    await loadDir(); render();
    msg(`Saved #${target}` + (r.verified ? " and verified by reading it back ✓" : " – read-back did NOT match, please check") +
      (r.backup ? ` · previous version in backup #${r.backup}` : "") + (r.warnings.length ? " · " + r.warnings.join("; ") : ""), r.verified ? "ok" : "err");
  } catch (err) {
    if (err.problems) showProblems(err.problems);
    msg("Not saved: " + err.message, "err");
  }
  applyPermissions();
};
$("revert").onclick = () => {
  if (isNew) { if (confirm("Discard this new profile?")) { cur = null; $("editor").hidden = true; $("empty").hidden = false; } return; }
  if (isDirty() && !confirm("Discard your changes?")) return;
  openProfile(cur.number, true);            // the latest copy read from the oven
};
$("del").onclick = async () => {
  if (!confirm(`Delete profile #${cur.number} “${cur.name}” from the controller?\n\nA backup is kept and it can be restored.`)) return;
  try {
    const r = await call("/api/v1/profiles/" + cur.number, "DELETE");
    delete cache[cur.number];
    cur = null; orig = null; $("editor").hidden = true; $("empty").hidden = false;
    await loadDir(); msg("", ""); alert(`Deleted. Backup #${r.backup} holds a copy (Backups → Restore).`);
  } catch (e) { msg(e.message, "err"); }
};
$("copy").onclick = () => {
  if (!confirmLeave()) return;
  const base = { ...strip(cur) };
  orig = JSON.stringify(strip(cur));   // leave the source untouched
  newProfile(base);
  cur.name = (base.name + "2").slice(0, 8);
  render();
  msg("Copy – choose the number and name, then Save to controller.", "");
};
$("run").onclick = async () => {
  if (isDirty()) { alert("Save the profile first."); return; }
  if (!confirm(`Run profile #${cur.number} “${cur.name}” now?`)) return;
  try {
    await call("/api/v1/control/mode", "POST", { mode: "profile" }).catch((e) => { if (!/running/.test(e.message)) throw e; });
    await call("/api/v1/control/profile", "POST", { action: "run", profile: cur.number });
    msg("Profile started – see the dashboard.", "ok");
  } catch (e) { msg("Could not start: " + e.message, "err"); }
};
$("addseg").onclick = () => insertSeg(Math.max(0, cur.segments.length - 1));

// Loops point at a segment number: keep them on the same segment when segments are inserted or deleted.
function insertSeg(i) {                         // new segment at index i (it becomes number i + 1)
  cur.segments.forEach((s) => { if (s.type === "loop" && +s.b >= i + 1) s.b = +s.b + 1; });
  cur.segments.splice(i, 0, blank("dwell"));
  changed(); renderSegs();
}
function deleteSeg(i) {                         // remove segment number i + 1
  cur.segments.splice(i, 1);
  cur.segments.forEach((s) => { if (s.type === "loop" && +s.b > i + 1) s.b = +s.b - 1; });
  changed(); renderSegs();
}
$("new").onclick = () => newProfile();
$("reload").onclick = () => reloadAll();
let switchingOven = false;
window.addEventListener("beforeunload", (e) => { if (isDirty() && !switchingOven) e.preventDefault(); });

// ---------------------------------------------------------------- restore & backups
let restoreDoc = null;
$("restorefile").onchange = async () => {
  const f = $("restorefile").files[0]; $("restorefile").value = "";
  if (!f) return;
  try { openRestore(JSON.parse(await f.text()), f.name); } catch (e) { alert("Not a valid JSON file: " + e.message); }
};
function openRestore(doc, label) {
  const list = doc && doc.format === "protocol3-profiles" ? doc.profiles : (doc && doc.segments ? [doc] : null);
  if (!list || !list.length) { alert("This file contains no Protocol 3 profiles."); return; }
  restoreDoc = { format: "protocol3-profiles", version: 1, profiles: list };
  $("editor").hidden = true; $("empty").hidden = true; $("backupbox").hidden = true; $("restorebox").hidden = false;
  $("restoreinfo").textContent = `${label}: ${list.length} profile(s). Ticked profiles are written to the same numbers; profiles already there are backed up first and replaced.`;
  const used = new Set(dir.profiles.map((p) => p.number));
  $("restorelist").replaceChildren(...list.map((p) => el("label", { className: "rrow" },
    el("input", { type: "checkbox", checked: true, value: p.number }),
    el("b", { textContent: `#${p.number}` }), ` ${p.name} · ${(p.segments || []).length} segments `,
    used.has(p.number) ? el("span", { className: "tag warn", textContent: "replaces " + (dir.profiles.find((x) => x.number === p.number) || {}).name }) : el("span", { className: "tag ok", textContent: "free number" }))));
  $("restoreresult").replaceChildren();
  applyPermissions();
}
$("dorestore").onclick = async () => {
  const numbers = [...document.querySelectorAll("#restorelist input:checked")].map((c) => +c.value);
  if (!numbers.length) return;
  if (!confirm(`Write ${numbers.length} profile(s) to the controller?`)) return;
  $("dorestore").disabled = true;
  try {
    const r = await call("/api/v1/profiles/restore", "POST", { document: restoreDoc, numbers });
    $("restoreresult").replaceChildren(...r.results.map((x) => el("p", { className: x.ok ? "ok" : "err",
      textContent: `#${x.number} ${x.name}: ${x.ok ? (x.verified ? "written and verified ✓" : "written, NOT verified") : "failed – " + x.error}` })));
    await loadDir();
    await readProfiles(r.results.filter((x) => x.ok).map((x) => x.number));
  } catch (e) { $("restoreresult").replaceChildren(el("p", { className: "err", textContent: e.message })); }
  applyPermissions();
};
$("closerestore").onclick = () => { $("restorebox").hidden = true; (cur ? $("editor") : $("empty")).hidden = false; };
$("showbackups").onclick = async () => {
  $("editor").hidden = true; $("empty").hidden = true; $("restorebox").hidden = true; $("backupbox").hidden = false;
  try {
    const { backups } = await call("/api/v1/profiles/backups");
    $("backuprows").replaceChildren(...(backups.length ? backups.map((b) => {
      const restore = el("button", { className: "btn tiny", type: "button", textContent: "Restore…" });
      restore.onclick = async () => openRestore(await (await fetch(withOven("/api/v1/profiles/backups/" + b.id), { credentials: "same-origin" })).json(), `Backup #${b.id}`);
      return el("tr", {}, el("td", { className: "num", textContent: b.id }),
        el("td", { textContent: new Date(b.ts).toLocaleString([], { dateStyle: "short", timeStyle: "short" }) }),
        el("td", { textContent: b.reason.replace("_", " ") }), el("td", { textContent: `${b.names || ""} (${b.numbers.map((n) => "#" + n).join(", ")})` }),
        el("td", { className: "muted", textContent: b.source }),
        el("td", { className: "nowrap" }, el("a", { className: "btn tiny", href: withOven("/api/v1/profiles/backups/" + b.id), textContent: "Download" }), " ", restore));
    }) : [el("tr", {}, el("td", { colSpan: 6, className: "muted", textContent: "No backups yet." }))]));
  } catch (e) { $("backuprows").replaceChildren(el("tr", {}, el("td", { colSpan: 6, className: "err", textContent: e.message }))); }
};
$("closebackups").onclick = () => { $("backupbox").hidden = true; (cur ? $("editor") : $("empty")).hidden = false; };

init();

// several ovens: switch the page to another oven (asks first if there are unsaved changes)
if ($("ovensel")) $("ovensel").onchange = (e) => {
  if (!confirmLeave()) { e.target.value = OVEN; return; }
  switchingOven = true;
  location.href = "/profiles?oven=" + e.target.value;
};
