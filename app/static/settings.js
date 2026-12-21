"use strict";
const $ = (id) => document.getElementById(id);
let schema = null;         // last settings from the server
const original = {};       // key -> string value as loaded
const inputs = {};         // key -> element holding the value

async function api(path, body, method = "POST") {
  const opt = { headers: { "X-Requested-With": "p3-dashboard" }, credentials: "same-origin" };
  if (body !== undefined) {
    opt.method = method;
    opt.headers["Content-Type"] = "application/json";
    opt.body = JSON.stringify(body);
  }
  const r = await fetch(path, opt);
  if (r.status === 401) { location.href = "/login?next=/settings"; throw new Error("not logged in"); }
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}
const el = (tag, props = {}, ...kids) => {
  const e = Object.assign(document.createElement(tag), props);
  kids.flat().forEach((k) => k != null && e.append(k));
  return e;
};
const str = (v) => (v === null || v === undefined) ? "" : (typeof v === "boolean" ? String(v) : String(v));

// ---------------------------------------------------------------- render
function fieldInput(f) {
  let input;
  if (f.type === "choice") {
    input = el("select", { id: "f_" + f.key });
    f.options.forEach((o) => input.append(el("option", { value: String(o), textContent: String(o) })));
    input.value = str(f.value);
  } else if (f.type === "bool") {
    input = el("input", { type: "checkbox", id: "f_" + f.key, checked: !!f.value });
  } else if (f.type === "secret") {
    input = el("input", { type: "password", id: "f_" + f.key, autocomplete: "new-password",
      placeholder: f.is_set ? "•••••••• (unchanged)" : "not set" });
  } else if (["int", "float", "optfloat"].includes(f.type)) {
    input = el("input", { type: "number", id: "f_" + f.key, value: str(f.value),
      step: f.step || (f.type === "int" ? 1 : "any"), placeholder: f.type === "optfloat" ? "off" : "" });
    if (f.min !== undefined) input.min = f.min;
    if (f.max !== undefined) input.max = f.max;
  } else if (f.type === "port") {
    return portInput(f);
  } else {
    input = el("input", { type: "text", id: "f_" + f.key, value: str(f.value), spellcheck: false });
  }
  inputs[f.key] = input;
  input.addEventListener("input", updateDirty);
  input.addEventListener("change", updateDirty);
  return input;
}

function portInput(f) {
  const sel = el("select", { id: "f_SERIAL_PORT_sel" });
  const custom = el("input", { type: "text", id: "f_SERIAL_PORT", value: str(f.value), spellcheck: false,
    placeholder: "/dev/serial/by-id/..." });
  const refresh = el("button", { className: "btn small", type: "button", textContent: "↻", title: "Rescan adapters" });
  const wrap = el("div", { className: "portpick" }, sel, refresh, custom);
  inputs.SERIAL_PORT = custom;
  const load = async () => {
    const { ports } = await api("/api/v1/settings/serial-ports");
    sel.replaceChildren(...ports.map((p) => el("option", { value: p.path, textContent: (p.stable ? "" : "⚠ ") + p.label })),
      el("option", { value: "__custom", textContent: "Other (type a path)…" }));
    const cur = custom.value;
    sel.value = ports.some((p) => p.path === cur) ? cur : "__custom";
    custom.hidden = sel.value !== "__custom";
  };
  sel.onchange = () => {
    if (sel.value !== "__custom") custom.value = sel.value;
    custom.hidden = sel.value !== "__custom";
    if (!custom.hidden) custom.focus();
    updateDirty();
  };
  custom.addEventListener("input", updateDirty);
  refresh.onclick = () => load().catch((e) => alert(e.message));
  load().catch(() => {});
  return wrap;
}

function render(data) {
  schema = data;
  $("envfile").textContent = data.env_file;
  for (const k of Object.keys(inputs)) delete inputs[k];
  const out = data.sections.map((sec) => {
    const rows = sec.fields.map((f) => {
      original[f.key] = f.type === "secret" ? "" : str(f.value);
      return el("div", { className: "srow", id: "row_" + f.key },
        el("label", { htmlFor: "f_" + f.key, textContent: f.label }),
        el("div", { className: "sval" }, fieldInput(f), f.help ? el("div", { className: "help", textContent: f.help }) : null));
    });
    const card = el("section", { className: "card", id: "sec_" + sec.id }, el("h2", { textContent: sec.title }), ...rows);
    if (sec.id === "serial") card.append(serialTools());
    if (sec.id === "serial") return [card, ovensCard()];
    if (sec.id === "db") card.append(dbTools());
    if (sec.id === "security") card.append(lockTools());
    if (sec.id === "update") card.firstChild.after(...updateTools());
    return card;
  });
  $("sections").replaceChildren(...out.flat());
  $("readonly").replaceChildren(...Object.entries(data.readonly).flatMap(([k, v]) =>
    [el("dt", { textContent: k }), el("dd", { textContent: typeof v === "boolean" ? (v ? "enabled" : "disabled") : String(v) })]));
  updateDirty();
}

// ---------------------------------------------------------------- values
function current(key) {
  const i = inputs[key];
  return i.type === "checkbox" ? String(i.checked) : i.value.trim();
}
function changed() {
  return Object.keys(inputs).filter((k) => current(k) !== original[k]);
}
function updateDirty() {
  const c = changed();
  Object.keys(inputs).forEach((k) => $("row_" + k)?.classList.toggle("changed", c.includes(k)));
  $("savebar").hidden = c.length === 0;
  $("dirty").textContent = `${c.length} unsaved change${c.length === 1 ? "" : "s"}`;
}
function payload(keys) {
  const body = {};
  keys.forEach((k) => {
    const i = inputs[k];
    body[k] = i.type === "checkbox" ? i.checked : i.value.trim();
  });
  return body;
}
const SERIAL = ["SERIAL_PORT", "SERIAL_BAUD", "SERIAL_PARITY", "SERIAL_STOPBITS", "SERIAL_TIMEOUT", "MODBUS_RETRIES"];
const DB = ["DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD"];

// ---------------------------------------------------------------- tools
function result(box, cls, text) { box.className = "result " + cls; box.textContent = text; }

function serialTools() {
  const box = el("div", { className: "result" });
  const test = el("button", { className: "btn", type: "button", textContent: "Test connection" });
  const detect = el("button", { className: "btn", type: "button", textContent: "Auto-detect baud / parity" });
  const who = el("select", { id: "testaddr", title: "Which controller answers the test" });
  (ovenState.saved || []).forEach((o) => who.append(el("option", { value: o.address, textContent: `${o.name} (address ${o.address})` })));
  const withAddr = () => ({ ...payload(SERIAL), address: who.value });
  test.onclick = async () => {
    result(box, "busy", "Testing… (live polling pauses for a moment)");
    test.disabled = detect.disabled = true;
    try {
      const r = await api("/api/v1/settings/test-serial", withAddr());
      if (r.ok) result(box, "ok", `✓ Controller answered in ${r.ms} ms · PV ${r.pv} ${r.units} · mode: ${r.mode} · SP range ${r.sp_min}–${r.sp_max}`);
      else result(box, "err", "✗ No valid answer: " + r.error);
    } catch (e) { result(box, "err", "✗ " + e.message); }
    test.disabled = detect.disabled = false;
  };
  detect.onclick = async () => {
    result(box, "busy", "Scanning baud rates and parity at this address… up to 40 s");
    test.disabled = detect.disabled = true;
    try {
      const r = await api("/api/v1/settings/detect-serial", withAddr());
      if (r.found) {
        inputs.SERIAL_BAUD.value = String(r.SERIAL_BAUD);
        inputs.SERIAL_PARITY.value = r.SERIAL_PARITY;
        updateDirty();
        result(box, "ok", `✓ Found: ${r.SERIAL_BAUD} baud, parity ${r.SERIAL_PARITY}` +
          (r.pv !== undefined ? ` (PV ${r.pv})` : "") + ` after ${r.tried} tries. Click “Save & apply” to keep it.`);
      } else result(box, "err", `✗ ${r.error} (${r.tried} combinations tried)`);
    } catch (e) { result(box, "err", "✗ " + e.message); }
    test.disabled = detect.disabled = false;
  };
  return el("div", { className: "tools" },
    el("div", { className: "btns" }, el("label", { className: "inline small" }, "Test with ", who), test, detect), box);
}

// ---------------------------------------------------------------- ovens on the bus
const ovenState = { saved: null, rows: [], live: {} };

function ovensDirty() {
  const norm = (l) => JSON.stringify((l || []).map((o) => [o.id ?? null, o.name.trim(), +o.address, !!o.enabled]));
  return norm(ovenState.rows) !== norm(ovenState.saved);
}

function ovensCard() {
  const card = el("section", { className: "card", id: "sec_ovens" });
  const body = el("div", { id: "ovenbody" });
  card.append(el("h2", { textContent: "Ovens on the bus" }),
    el("p", { className: "muted small", textContent:
      "Every Protocol 3 on the RS-485 bus needs its own Modbus address (controller: Comms > Modbus address) and the same baud rate and parity as above. " +
      "Removing an oven keeps its runs, events and telemetry in the database. Saving applies immediately." }), body);
  if (ovenState.saved) drawOvens(body);
  else loadOvens();
  return card;
}

async function loadOvens() {
  try {
    const d = await api("/api/v1/settings/ovens");
    ovenState.saved = d.ovens.map((o) => ({ id: o.id, name: o.name, address: o.address, enabled: o.enabled }));
    ovenState.rows = ovenState.saved.map((o) => ({ ...o }));
    ovenState.max = d.max;
    d.ovens.forEach((o) => { ovenState.live[o.id] = o; });
    if (schema) render(schema);            // redraw with the oven list (also fills the test-address picker)
  } catch (e) { const b = $("ovenbody"); if (b) b.textContent = "Could not load ovens: " + e.message; }
}

function drawOvens(body) {
  body = body || $("ovenbody");
  if (!body) return;
  const rows = ovenState.rows;
  const tbody = el("tbody");
  rows.forEach((o, i) => {
    const name = el("input", { type: "text", value: o.name, maxLength: 32, "aria-label": "Oven name" });
    name.oninput = () => { o.name = name.value; drawSave(); };
    const addr = el("input", { type: "number", min: 1, max: 255, value: o.address, "aria-label": "Modbus address" });
    addr.oninput = () => { o.address = parseInt(addr.value, 10) || ""; drawSave(); };
    const en = el("input", { type: "checkbox", checked: !!o.enabled, "aria-label": "Enabled" });
    en.onchange = () => { o.enabled = en.checked; drawSave(); };
    const live = o.id != null ? ovenState.live[o.id] : null;
    const st = el("span", { className: "tag " + (!live ? "" : !live.enabled ? "" : live.comm_ok ? "ok" : "bad"),
      textContent: !live ? "new" : !live.enabled ? "disabled" : live.comm_ok ? `online · PV ${live.pv ?? "–"}` : "offline" });
    if (live && live.comm_error) st.title = live.comm_error;
    const res = el("div", { className: "small" });
    const test = el("button", { type: "button", className: "btn tiny", textContent: "Test" });
    test.onclick = async () => {
      res.className = "small muted"; res.textContent = `Asking address ${o.address}…`;
      try {
        const r = await api("/api/v1/settings/ovens/test", { address: o.address });
        res.className = "small " + (r.ok ? "ok" : "err");
        res.textContent = r.ok ? `✓ answered · PV ${r.pv}${r.units ? " " + r.units : ""}${r.ms ? ` · ${r.ms} ms` : ""}` : "✗ " + r.error;
      } catch (e) { res.className = "small err"; res.textContent = "✗ " + e.message; }
    };
    const up = el("button", { type: "button", className: "btn tiny", textContent: "↑", title: "Move up", disabled: i === 0 });
    up.onclick = () => { [rows[i - 1], rows[i]] = [rows[i], rows[i - 1]]; drawOvens(); };
    const down = el("button", { type: "button", className: "btn tiny", textContent: "↓", title: "Move down", disabled: i === rows.length - 1 });
    down.onclick = () => { [rows[i + 1], rows[i]] = [rows[i], rows[i + 1]]; drawOvens(); };
    const del = el("button", { type: "button", className: "btn tiny danger", textContent: "Remove", disabled: rows.length === 1 });
    del.onclick = () => {
      if (o.id != null && !confirm(`Remove “${o.name}”? Its history stays in the database; it is just no longer read.`)) return;
      rows.splice(i, 1); drawOvens();
    };
    tbody.append(el("tr", {}, el("td", {}, name), el("td", {}, addr), el("td", {}, en),
      el("td", {}, st, res), el("td", { className: "acts" }, test, " ", up, down, " ", del)));
  });
  const add = el("button", { type: "button", className: "btn", textContent: "+ Add oven", disabled: rows.length >= (ovenState.max || 16) });
  add.onclick = () => {
    const used = new Set(rows.map((o) => +o.address));
    let a = 1; while (used.has(a)) a++;
    rows.push({ id: null, name: `Oven ${rows.length + 1}`, address: a, enabled: true });
    drawOvens();
  };
  const save = el("button", { type: "button", className: "btn primary", id: "ovensave", textContent: "Save ovens" });
  const revert = el("button", { type: "button", className: "btn", id: "ovenrevert", textContent: "Revert" });
  revert.onclick = () => { ovenState.rows = ovenState.saved.map((o) => ({ ...o })); drawOvens(); };
  save.onclick = saveOvens;

  const from = el("input", { type: "number", min: 1, max: 255, value: 1, "aria-label": "Scan from address" });
  const to = el("input", { type: "number", min: 1, max: 255, value: 16, "aria-label": "Scan to address" });
  const scan = el("button", { type: "button", className: "btn", textContent: "Scan bus" });
  const sres = el("div", { className: "result", id: "scanres" });
  scan.onclick = async () => {
    result(sres, "busy", `Asking addresses ${from.value}–${to.value}… live polling pauses meanwhile`);
    scan.disabled = true;
    try {
      const r = await api("/api/v1/settings/ovens/scan", { from: +from.value, to: +to.value });
      sres.className = "result " + (r.found.length ? "ok" : "err");
      sres.replaceChildren(r.found.length ? `Found ${r.found.length} controller${r.found.length > 1 ? "s" : ""}:` :
        `No controller answered (${r.tried} addresses${r.complete ? "" : ", stopped: " + r.error}).`);
      r.found.forEach((f) => {
        const known = ovenState.rows.find((o) => +o.address === f.address);
        const line = el("div", {}, `Address ${f.address} · PV ${f.pv}${f.units ? " " + f.units : ""} · `);
        if (known) line.append(el("span", { className: "muted", textContent: `already “${known.name}”` }));
        else {
          const b = el("button", { type: "button", className: "btn tiny", textContent: "Add" });
          b.onclick = () => { ovenState.rows.push({ id: null, name: `Oven ${ovenState.rows.length + 1}`, address: f.address, enabled: true }); drawOvens(); };
          line.append(b);
        }
        sres.append(line);
      });
      if (r.note) sres.append(el("div", { className: "muted small", textContent: r.note }));
    } catch (e) { result(sres, "err", "✗ " + e.message); }
    scan.disabled = false;
  };

  body.replaceChildren(
    el("div", { className: "tablewrap" }, el("table", { className: "oventable" },
      el("thead", {}, el("tr", {}, ...["Name", "Address", "Enabled", "Status", ""].map((t) => el("th", { textContent: t })))), tbody)),
    el("div", { className: "btns" }, add, el("span", { className: "grow" }), revert, save),
    el("div", { className: "scanrow" }, el("span", { className: "small", textContent: "Find controllers: addresses" }), from, "to", to, scan),
    sres);
  drawSave();
}

function drawSave() {
  const d = ovensDirty();
  const s = $("ovensave"), r = $("ovenrevert");
  if (s) s.disabled = !d;
  if (r) r.disabled = !d;
  $("sec_ovens")?.classList.toggle("changed", d);
}

async function saveOvens() {
  const rows = ovenState.rows.map((o) => ({ ...(o.id != null ? { id: o.id } : {}), name: o.name.trim(), address: +o.address, enabled: !!o.enabled }));
  const removed = ovenState.saved.filter((o) => !rows.some((r) => r.id === o.id));
  if (removed.length && !confirm(`Remove ${removed.map((o) => o.name).join(", ")}? History is kept.`)) return;
  $("ovensave").disabled = true;
  try {
    const d = await api("/api/v1/settings/ovens", { ovens: rows }, "PUT");
    ovenState.saved = d.ovens.map((o) => ({ id: o.id, name: o.name, address: o.address, enabled: o.enabled }));
    ovenState.rows = ovenState.saved.map((o) => ({ ...o }));
    d.ovens.forEach((o) => { ovenState.live[o.id] = o; });
    render(schema);
    toast(d.changed ? "Ovens saved & applied" : "Nothing changed", "ok");
    setTimeout(refreshOvenStatus, 2500);
  } catch (e) { toast("Ovens not saved: " + e.message, "err"); drawSave(); }
}

async function refreshOvenStatus() {
  if (ovensDirty() || !ovenState.saved) return;       // don't redraw under the user's edits
  try {
    const d = await api("/api/v1/settings/ovens");
    d.ovens.forEach((o) => { ovenState.live[o.id] = o; });
    if (!ovensDirty() && !document.activeElement?.closest("#sec_ovens")) drawOvens();
  } catch (e) { /* ignore */ }
}
setInterval(refreshOvenStatus, 5000);

function dbTools() {
  const box = el("div", { className: "result" });
  const test = el("button", { className: "btn", type: "button", textContent: "Test database" });
  test.onclick = async () => {
    result(box, "busy", "Connecting…");
    try {
      const r = await api("/api/v1/settings/test-db", payload(DB));
      result(box, r.can_create ? "ok" : "err",
        `✓ PostgreSQL ${r.server_version} in ${r.ms} ms · telemetry table ${r.telemetry_table ? "present" : "will be created"}` +
        (r.can_create ? "" : " · ✗ user cannot create tables in schema public"));
    } catch (e) { result(box, "err", "✗ " + e.message); }
  };
  return el("div", { className: "tools" }, el("div", { className: "btns" }, test), box);
}

function lockTools() {
  const box = el("div", { className: "locks" });
  const all = el("button", { className: "btn small", type: "button", textContent: "Unlock all" });
  const head = el("div", { className: "card-hdr" }, el("h3", { textContent: "Current locks & failed attempts" }), all);
  const scopeText = { user: "Account", ip: "Sign-in from", api: "API key from" };
  const draw = (rows) => {
    all.hidden = !rows.length;
    if (!rows.length) { box.replaceChildren(head, el("p", { className: "muted", textContent: "No locks and no recent failed attempts." })); return; }
    box.replaceChildren(head, ...rows.map((r) => {
      const state = r.locked
        ? el("span", { className: "tag bad", textContent: `locked · ${Math.ceil(r.seconds_left / 60)} min left` })
        : el("span", { className: "tag warn", textContent: `${r.failures} failed` });
      const btn = el("button", { className: "btn small", type: "button", textContent: r.locked ? "Unlock" : "Reset" });
      btn.onclick = () => act({ scope: r.scope, subject: r.subject });
      const when = r.last_failure ? new Date(r.last_failure).toLocaleString([], { dateStyle: "short", timeStyle: "short" }) : "";
      return el("div", { className: "lockrow" },
        el("span", { className: "muted", textContent: scopeText[r.scope] || r.scope }),
        el("b", { textContent: r.subject }), state,
        el("span", { className: "muted small", textContent: `level ${r.level} · last ${when}` }), btn);
    }));
  };
  const load = () => api("/api/v1/settings/lockouts").then((d) => draw(d.lockouts)).catch((e) => box.replaceChildren(head, el("p", { className: "err", textContent: e.message })));
  const act = async (body) => {
    try { const d = await api("/api/v1/settings/lockouts/unlock", body); draw(d.lockouts); toast(`Cleared ${d.cleared}`, "ok"); }
    catch (e) { toast("Unlock failed: " + e.message, "err"); }
  };
  all.onclick = () => { if (confirm("Clear all locks and failed-attempt counts?")) act({ all: true }); };
  load(); setInterval(load, 15000);
  return box;
}

// ---------------------------------------------------------------- save
$("discard").onclick = () => render(schema);
$("save").onclick = async () => {
  const keys = changed();
  if (!keys.length) return;
  const serialChange = keys.some((k) => SERIAL.includes(k));
  if (keys.includes("CONTROL_ENABLED") && inputs.CONTROL_ENABLED.checked &&
      !confirm("Enable remote control? Logged-in users and API keys will be able to start the oven.")) return;
  if (serialChange && !confirm("Apply new connection settings now? Monitoring reconnects using the new settings.")) return;
  $("save").disabled = true;
  try {
    const r = await api("/api/v1/settings", payload(keys));
    render(r.settings);
    toast(`Saved & applied: ${r.changed.join(", ")}`, "ok");
  } catch (e) {
    toast("Not saved: " + e.message, "err");
  }
  $("save").disabled = false;
};
function toast(text, cls) {
  const t = el("div", { className: "toast " + cls, textContent: text });
  document.body.append(t);
  setTimeout(() => t.remove(), cls === "err" ? 9000 : 4000);
}
window.addEventListener("beforeunload", (e) => { if (changed().length || ovensDirty()) e.preventDefault(); });

// ---------------------------------------------------------------- live status
async function status() {
  try {
    const s = await api("/api/v1/ovens");
    const t = $("conn");
    const en = s.ovens.filter((o) => o.oven.enabled), ok = en.filter((o) => o.comm_ok).length;
    if (s.paused) { t.textContent = "paused: " + s.paused; t.className = "tag warn"; }
    else if (en.length === 1) {
      t.textContent = ok ? "controller online" : "controller offline"; t.className = "tag " + (ok ? "ok" : "bad");
      t.title = en[0].comm_error || "";
    } else { t.textContent = `${ok}/${en.length} ovens online`; t.className = "tag " + (ok === en.length ? "ok" : ok ? "warn" : "bad"); }
  } catch (e) { /* ignore */ }
}

api("/api/v1/settings").then(render).catch((e) => { $("sections").textContent = "Could not load settings: " + e.message; });
status(); setInterval(status, 3000);


// ---------------------------------------------------------------- change password
(() => {
  const f = $("pwform"); if (!f) return;
  const cur = $("pw_cur"), nw = $("pw_new"), rep = $("pw_rep"), hint = $("pw_hint"), match = $("pw_match");
  const check = () => {
    const n = nw.value;
    hint.className = "help" + (n && n.length < 8 ? " bad" : "");
    hint.textContent = !n ? "At least 8 characters. A short sentence is easy to remember and hard to guess."
      : n.length < 8 ? `${8 - n.length} more character${8 - n.length === 1 ? "" : "s"} needed`
      : n.length < 12 ? "OK – longer is stronger" : "Good length";
    match.className = "help" + (rep.value && rep.value !== n ? " bad" : "");
    match.textContent = !rep.value ? "" : rep.value === n ? "✓ Matches" : "Does not match yet";
  };
  [nw, rep].forEach((i) => i.addEventListener("input", check));
  $("pw_show").onchange = (e) => { [cur, nw, rep].forEach((i) => { i.type = e.target.checked ? "text" : "password"; }); };
  f.onsubmit = async (e) => {
    e.preventDefault();
    if (nw.value !== rep.value) { toast("The two new passwords do not match", "err"); rep.focus(); return; }
    if (nw.value.length < 8) { toast("Use at least 8 characters", "err"); nw.focus(); return; }
    $("pw_btn").disabled = true;
    try {
      const r = await api("/api/v1/settings/password", { current: cur.value, new: nw.value, confirm: rep.value });
      f.reset(); check(); $("pw_show").checked = false; [cur, nw, rep].forEach((i) => { i.type = "password"; });
      toast(r.message, "ok");
    } catch (err) {
      toast(err.message, "err");
      if (/current/i.test(err.message)) { cur.select(); cur.focus(); }
    }
    $("pw_btn").disabled = false;
  };
})();

// phones show the controller status as a coloured dot: keep the text available to screen readers
(function labelConn() {
  const c = document.getElementById("conn");
  if (!c) return;
  const sync = () => c.setAttribute("aria-label", c.textContent);
  new MutationObserver(sync).observe(c, { childList: true, characterData: true, subtree: true });
  sync();
})();


// ---------------------------------------------------------------- software update
let upd = null;
function updateTools() {
  const box = el("div", { className: "update", id: "updbox" }, el("p", { className: "muted", textContent: "Loading…" }));
  setTimeout(loadUpdate, 0);
  return [box];
}
const when = (t) => t ? new Date(t).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "never";

async function loadUpdate() {
  try { upd = await api("/api/v1/settings/update"); } catch (e) { upd = { problem: e.message }; }
  drawUpdate();
  if (upd.busy) setTimeout(loadUpdate, 2000);
}

function drawUpdate(msg) {
  const box = $("updbox"); if (!box) return;
  const u = upd || {};
  const kids = [];
  const ver = el("div", { className: "updver" },
    el("span", {}, "Installed ", el("b", { textContent: "v" + (u.version || "?") })),
    u.commit ? el("span", { className: "muted small", textContent: ` · ${u.commit} · ${when(u.commit_date)}` }) : "");
  kids.push(ver);
  if (u.problem) {
    kids.push(el("p", { className: "result err", textContent: u.problem }));
    box.replaceChildren(...kids); return;
  }
  const check = el("button", { type: "button", className: "btn", textContent: "Check now", disabled: !!u.busy });
  check.onclick = async () => {
    check.disabled = true; drawUpdate("Asking GitHub…");
    try { upd = await api("/api/v1/settings/update/check", {}); drawUpdate(upd.available ? "" : "You have the latest version."); }
    catch (e) { await loadUpdate(); drawUpdate("✗ " + e.message); }
  };
  kids.push(el("div", { className: "btns" }, check,
    el("span", { className: "muted small", textContent: `Last checked: ${when(u.last_check)}${u.check_error ? " – " + u.check_error : ""}` })));
  if (u.dirty && u.dirty.length)
    kids.push(el("p", { className: "result err", textContent: "Files changed on this computer (an update would overwrite them): " + u.dirty.join(", ") }));
  if (u.busy) kids.push(el("p", { className: "result busy", textContent: u.busy === "restarting" ? "Restarting… this page reloads by itself." : u.busy + "…" }));
  const a = u.available;
  if (a) {
    const inst = el("button", { type: "button", className: "btn primary", textContent: `Update to v${a.version}`, disabled: !!u.busy });
    inst.onclick = () => doInstall("/api/v1/settings/update/install", `Update to v${a.version}?`, inst);
    kids.push(el("div", { className: "updavail" },
      el("div", {}, el("b", { textContent: `v${a.version} is available` }),
        el("span", { className: "muted small", textContent: ` · ${a.behind} change${a.behind > 1 ? "s" : ""}${a.requirements ? " · installs Python packages" : ""}` })),
      a.changes ? el("pre", { className: "changes", textContent: a.changes }) : "",
      u.runs_in_progress && u.runs_in_progress.length
        ? el("p", { className: "small warntext", textContent: `Run in progress on ${u.runs_in_progress.join(", ")}: the ovens keep running, but there is a gap of about 10 s in live data and logging while the app restarts.` }) : "",
      el("div", { className: "btns" }, inst)));
  }
  if (u.last_result) {
    const r = u.last_result;
    kids.push(el("p", { className: "small " + (r.ok ? "ok" : "err"),
      textContent: r.ok ? `Last update: v${r.from} → v${r.to}, ${when(r.ts)}${r.note ? " – " + r.note : ""}` : "Last update failed: " + r.error }));
  }
  if (u.previous && u.previous.version) {
    const rb = el("button", { type: "button", className: "btn tiny", textContent: `Roll back to v${u.previous.version}`, disabled: !!u.busy });
    rb.onclick = () => doInstall("/api/v1/settings/update/rollback", `Go back to v${u.previous.version}?`, rb);
    kids.push(el("div", { className: "btns" }, rb));
  }
  if (msg) kids.push(el("p", { className: "small " + (msg.startsWith("✗") ? "err" : "muted"), textContent: msg }));
  box.replaceChildren(...kids);
}

async function doInstall(path, question, btn) {
  if (!confirm(question + " The app restarts afterwards (about 10 s).")) return;
  btn.disabled = true;
  const send = (body) => fetch(path, { method: "POST", credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-Requested-With": "p3-dashboard" }, body: JSON.stringify(body) });
  try {
    let r = await send({});
    let j = await r.json().catch(() => ({}));
    if (r.status === 409 && j.needs_confirm) {
      if (!confirm(`A run is in progress on ${j.runs_in_progress.join(", ")}. The ovens keep running; live data and logging pause for about 10 s. Continue?`)) { btn.disabled = false; return; }
      r = await send({ confirm_runs: true }); j = await r.json().catch(() => ({}));
    }
    if (!r.ok) throw new Error(j.error || r.statusText);
    upd = { ...upd, busy: "restarting", available: null };
    drawUpdate(`Installed v${j.to}. Restarting…`);
    waitForRestart(j.to);
  } catch (e) { await loadUpdate(); drawUpdate("✗ " + e.message); }
}

async function waitForRestart(version) {
  const t0 = Date.now();
  await new Promise((ok) => setTimeout(ok, 4000));
  while (Date.now() - t0 < 120000) {
    try {
      const h = await (await fetch("/api/v1/health", { cache: "no-store" })).json();
      if (h.version === version) { location.reload(); return; }
    } catch (e) { /* still restarting */ }
    await new Promise((ok) => setTimeout(ok, 2000));
  }
  drawUpdate("✗ The app has not come back after 2 minutes. Check on the Pi: journalctl -u oven-dashboard -n 50");
}


// ---------------------------------------------------------------- settings file: download / load
$("exportsecrets").onchange = (e) => {
  $("exportbtn").href = "/api/v1/settings/export" + (e.target.checked ? "?secrets=1" : "");
  if (e.target.checked) toast("The file will contain the sign-in password hash, DB password and API keys – keep it safe", "warn");
};

function setField(key, value) {
  const i = inputs[key];
  if (!i || value === undefined) return false;
  if (i.type === "checkbox") i.checked = value === true || value === "true";
  else i.value = value === null ? "" : String(value);
  if (key === "SERIAL_PORT") i.dispatchEvent(new Event("input"));
  return true;
}

$("importfile").onchange = async (e) => {
  const f = e.target.files[0]; e.target.value = "";
  if (!f) return;
  const box = $("importres");
  box.hidden = false;
  let doc;
  try { doc = JSON.parse(await f.text()); } catch (err) { result(box, "err", `✗ ${f.name} is not a JSON file`); return; }
  if (doc.format !== "protocol3-monitor-settings" || typeof doc.settings !== "object") {
    result(box, "err", `✗ ${f.name} is not an oven-dashboard settings file`); return;
  }
  const filled = [], skipped = [];
  for (const [k, v] of Object.entries(doc.settings)) (setField(k, v) ? filled : skipped).push(k);
  updateDirty();
  const changedNow = changed();
  const lines = [el("div", {}, `Loaded ${f.name} (from ${doc.host || "?"}, v${doc.app_version || "?"}, ${doc.created ? new Date(doc.created).toLocaleString() : "?"}).`),
    el("div", {}, changedNow.length ? `${changedNow.length} setting${changedNow.length > 1 ? "s" : ""} differ – highlighted below; review them, then Save & apply.` : "All settings already match.")];
  if (Array.isArray(doc.ovens) && doc.ovens.length && ovenState.saved) {
    const norm = (l) => JSON.stringify(l.map((o) => [o.id, o.name, +o.address, !!o.enabled]));
    if (norm(doc.ovens) !== norm(ovenState.saved)) {
      const known = new Set(ovenState.saved.map((o) => o.id));
      ovenState.rows = doc.ovens.map((o) => ({ id: known.has(o.id) ? o.id : null, name: o.name, address: o.address, enabled: o.enabled !== false }));
      drawOvens();
      lines.push(el("div", {}, `Oven list differs (${doc.ovens.map((o) => o.name).join(", ")}) – filled into “Ovens on the bus”; click Save ovens to apply.`));
    }
  }
  if (doc.secrets) {
    const b = el("button", { type: "button", className: "btn tiny", textContent: "Restore sign-in & API keys from the file" });
    b.onclick = async () => {
      if (!confirm("Replace the sign-in user/password and API keys with the ones in the file? Other browsers using the old password are signed out; this one stays signed in.")) return;
      try {
        const r = await api("/api/v1/settings/import-secrets", doc.secrets);
        toast(r.changed.length ? "Restored: " + r.changed.join(", ") : "Sign-in and API keys already match", "ok");
        b.disabled = true;
      } catch (err) { toast("✗ " + err.message, "err"); }
    };
    lines.push(el("div", {}, "The file has passwords & API keys. ", b));
  }
  if (skipped.length) lines.push(el("div", { className: "muted" }, "Not used here: " + skipped.join(", ")));
  box.className = "result ok";
  box.replaceChildren(...lines);
  document.querySelector("#sections .changed")?.scrollIntoView({ behavior: "smooth", block: "center" });
};
