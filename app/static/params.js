"use strict";
/* Parameters page: back up / compare / restore the controller's configuration parameters. */
const $ = (id) => document.getElementById(id);
const OVEN = document.body.dataset.oven || "1";
const OVEN_NAME = document.body.dataset.ovenName || "";
const IS_PW = document.body.dataset.kind === "password" && document.body.dataset.role === "admin";   // restore / delete
let catalog = null, cmp = null;              // cmp = {source: {backup_id}|{document}, rows, ...}

function el(tag, props = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "dataset") Object.assign(e.dataset, v);
    else if (k in e) e[k] = v; else e.setAttribute(k, v);
  }
  for (const c of kids) if (c != null && c !== false) e.append(c);
  return e;
}
async function api(path, body, method) {
  const opt = { credentials: "same-origin", headers: { "X-Requested-With": "p3-dashboard" } };
  if (body !== undefined) { opt.method = method || "POST"; opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
  else if (method) opt.method = method;
  const r = await fetch("/api/v1/params" + path + (path.includes("?") ? "&" : "?") + "oven=" + OVEN, opt);
  if (r.status === 401) { location.href = "/login?next=" + encodeURIComponent(location.pathname + location.search); throw new Error("not signed in"); }
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}
function msg(text, cls = "") { const m = $("msg"); m.hidden = !text; m.className = "result " + cls; m.textContent = text || ""; }
const when = (t) => new Date(t).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
const groupTitle = (id) => (catalog.groups.find((g) => g.id === id) || {}).title || id;
function busy(btn, on, text) { btn.disabled = on; if (text) { btn.dataset.t = btn.dataset.t || btn.textContent; btn.textContent = on ? text : btn.dataset.t; } }

// ---------------------------------------------------------------- backups
async function loadBackups() {
  try {
    const d = await api("/backups");
    $("bkrows").replaceChildren(...(d.backups.length ? d.backups.map((b) => {
      const cmpb = el("button", { className: "btn tiny", type: "button", textContent: "Compare" });
      cmpb.onclick = () => compare({ backup_id: b.id }, `backup #${b.id}${b.label ? " · " + b.label : ""} (${when(b.ts)})`);
      const dl = el("a", { className: "btn tiny", href: `/api/v1/params/backups/${b.id}?oven=${OVEN}`, textContent: "Download" });
      const del = IS_PW ? el("button", { className: "btn tiny danger", type: "button", textContent: "Delete" }) : null;
      if (del) del.onclick = async () => {
        if (!confirm(`Delete parameter backup #${b.id}?`)) return;
        try { await api(`/backups/${b.id}`, undefined, "DELETE"); loadBackups(); } catch (e) { msg("✗ " + e.message, "err"); }
      };
      return el("tr", {}, el("td", { className: "num", textContent: b.id }), el("td", { textContent: when(b.ts) }),
        el("td", { className: "label", textContent: b.label || (b.reason === "manual" ? "" : b.reason) || "" }),
        el("td", { className: "muted", textContent: b.source || "" }), el("td", { className: "num", textContent: b.count }),
        el("td", { className: "acts" }, cmpb, " ", dl, " ", del));
    }) : [el("tr", {}, el("td", { colSpan: 6, className: "muted", textContent: "No backups yet – click “Back up now”." }))]));
  } catch (e) {
    $("bkrows").replaceChildren(el("tr", {}, el("td", { colSpan: 6, className: "err", textContent: e.message })));
  }
}

$("bkform").onsubmit = async (e) => {
  e.preventDefault();
  const btn = $("bkbtn");
  busy(btn, true, "Reading the controller…"); msg("");
  try {
    const r = await api("/backup", { label: $("bklabel").value.trim() });
    const bad = Object.keys(r.unreadable || {}).length;
    msg(`✓ Backup #${r.id}: ${r.params} values saved${bad ? ` · ${bad} not available on this controller (e.g. cool settings on a heat-only unit)` : ""}.`, "ok");
    $("bklabel").value = "";
    loadBackups();
  } catch (e) { msg("✗ " + e.message, "err"); }
  busy(btn, false, "x");
};

// ---------------------------------------------------------------- current values
$("readbtn").onclick = async () => {
  const btn = $("readbtn");
  busy(btn, true, "Reading…");
  try {
    const d = await api("");
    const rows = [];
    let last = null;
    for (const p of catalog.params) {
      if (p.group !== last) { rows.push(el("tr", { className: "grp" }, el("th", { colSpan: 2, textContent: groupTitle(p.group) }))); last = p.group; }
      const err = d.errors[p.key];
      rows.push(el("tr", {}, el("td", { textContent: p.label }),
        el("td", { className: err ? "muted" : "val", textContent: err ? "not available" : d.text[p.key], title: err || `register ${p.addr}` })));
    }
    $("curtable").replaceChildren(el("tbody", {}, ...rows));
    $("curat").textContent = "read " + new Date().toLocaleTimeString();
    $("curcard").hidden = false;
    $("curcard").scrollIntoView({ behavior: "smooth" });
  } catch (e) { msg("✗ " + e.message, "err"); }
  busy(btn, false, "x");
};

// ---------------------------------------------------------------- compare / restore
$("upfile").onchange = async (e) => {
  const f = e.target.files[0]; e.target.value = "";
  if (!f) return;
  let doc;
  try { doc = JSON.parse(await f.text()); } catch (err) { msg("✗ " + f.name + " is not a JSON file", "err"); return; }
  compare({ document: doc }, `${f.name}${doc.oven ? " (from " + doc.oven + ")" : ""}`);
};

async function compare(source, title) {
  msg("Reading the controller to compare…");
  $("results").replaceChildren();
  try {
    const d = await api("/compare", source);
    cmp = { ...d, source, title };          // keep our request source (the response has a text "source")
    msg("");
    drawCompare();
    $("cmpcard").hidden = false;
    $("cmpcard").scrollIntoView({ behavior: "smooth" });
  } catch (e) { msg("✗ " + e.message, "err"); }
}

function drawCompare() {
  const only = $("onlydiff").checked;
  $("cmptitle").textContent = "Compare: " + cmp.title;
  $("cmpsum").textContent = cmp.differences
    ? `${cmp.differences} of ${cmp.rows.length} values differ from ${OVEN_NAME || "the controller"} now.`
    : `All ${cmp.rows.length} values match ${OVEN_NAME || "the controller"}.`;
  $("cmpsum").className = "small " + (cmp.differences ? "warntext" : "ok");
  const rows = [el("tr", {}, el("th", {}), el("th", { textContent: "Parameter" }), el("th", { textContent: "Saved" }),
    el("th", { textContent: "Now" }), el("th", {}))];
  let last = null;
  for (const r of cmp.rows) {
    if (only && !r.differs) continue;
    if (r.group !== last) { rows.push(el("tr", { className: "grp" }, el("th", { colSpan: 5, textContent: groupTitle(r.group) }))); last = r.group; }
    const box = el("input", { type: "checkbox", disabled: !r.restorable || !r.differs, checked: false, dataset: { key: r.key } });
    box.onchange = updateRestore;
    rows.push(el("tr", { className: r.differs ? "diff" : "" }, el("td", {}, box), el("td", { textContent: r.label }),
      el("td", { className: "val", textContent: r.saved_text }),
      el("td", { className: "val", textContent: r.error ? "not available" : r.current_text, title: r.error || "" }),
      el("td", { className: "muted small", textContent: r.locked_reason && r.differs ? "🔒 " + r.locked_reason : "" })));
  }
  if (rows.length === 1) rows.push(el("tr", {}, el("td", { colSpan: 5, className: "muted", textContent: "No differences." })));
  $("cmptable").replaceChildren(el("tbody", {}, ...rows));
  updateRestore();
}
$("onlydiff").onchange = () => cmp && drawCompare();
$("selall").onclick = () => {
  document.querySelectorAll("#cmptable input[type=checkbox]:not(:disabled)").forEach((b) => { b.checked = true; });
  updateRestore();
};

function selected() { return [...document.querySelectorAll("#cmptable input[type=checkbox]:checked")].map((b) => b.dataset.key); }
function updateRestore() {
  const n = selected().length, why = [];
  if (!IS_PW) why.push(document.body.dataset.kind === "password" ? "restoring needs an administrator" : "restoring needs a password sign-in");
  else if (!cmp.write_enabled) why.push("turn on Settings › Control & safety › Parameter restore");
  if (cmp.running) why.push(`${OVEN_NAME || "the oven"} is running a process`);
  $("restorewhy").textContent = why.join(" · ");
  $("restorebtn").disabled = !n || why.length > 0;
  $("restorebtn").textContent = n ? `Restore ${n} selected` : "Restore selected";
  $("selall").disabled = why.length > 0;
}

$("restorebtn").onclick = async () => {
  const keys = selected();
  const labels = cmp.rows.filter((r) => keys.includes(r.key)).map((r) => `${r.label}: ${r.current_text} → ${r.saved_text}`);
  if (!confirm(`Write ${keys.length} parameter${keys.length > 1 ? "s" : ""} to ${OVEN_NAME || "the controller"}?\n\n` +
    labels.slice(0, 15).join("\n") + (labels.length > 15 ? `\n… and ${labels.length - 15} more` : "") +
    "\n\nA backup of the current values is taken first, so this can be undone.")) return;
  const btn = $("restorebtn");
  busy(btn, true, "Writing…");
  try {
    const r = await api("/restore", { ...cmp.source, keys });
    const list = el("ul", { className: "small" }, ...r.results.map((x) =>
      el("li", { className: x.ok ? "ok" : "err", textContent: x.ok ? `✓ ${x.label} = ${x.value}` : `✗ ${x.label}: ${x.error}` })));
    const undo = el("button", { className: "btn tiny", type: "button", textContent: `Compare with the undo backup #${r.undo_backup}` });
    undo.onclick = () => compare({ backup_id: r.undo_backup }, `undo backup #${r.undo_backup} (before the restore)`);
    loadBackups();
    await compare(cmp.source, cmp.title);            // re-read: shows what still differs
    $("results").replaceChildren(el("p", { className: r.failed ? "err" : "ok",
      textContent: `${r.written} written${r.failed ? `, ${r.failed} failed` : ""}.` }), list, undo);
  } catch (e) { $("results").replaceChildren(el("p", { className: "err", textContent: "✗ " + e.message })); }
  busy(btn, false, "x"); updateRestore();
};

if ($("ovensel")) $("ovensel").onchange = (e) => { location.href = "/params?oven=" + e.target.value; };

(async () => {
  try { catalog = await api("/catalog"); } catch (e) { msg("✗ " + e.message, "err"); return; }
  loadBackups();
})();
