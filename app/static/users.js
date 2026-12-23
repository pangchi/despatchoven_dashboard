"use strict";
/* Settings > Users: list, add, change role, enable/disable, reset password, remove. Administrators only. */
(() => {
  const $ = (id) => document.getElementById(id);
  if (!$("sec_users")) return;
  const mk = (tag, props = {}, ...kids) => { const e = Object.assign(document.createElement(tag), props); kids.forEach((k) => k != null && e.append(k)); return e; };
  const when = (t) => t ? new Date(t).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "never";
  let data = null;

  async function call(path, body, method) {
    const opt = { method: method || (body ? "POST" : "GET"), credentials: "same-origin", headers: { "X-Requested-With": "p3-dashboard" } };
    if (body) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
    const r = await fetch("/api/v1/settings/users" + path, opt);
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || r.statusText);
    return j;
  }
  function say(text, ok) { const r = $("userres"); r.hidden = !text; r.className = "result " + (ok ? "ok" : "err"); r.textContent = text || ""; }
  async function change(u, body, msg) {
    try { data = await call("/" + encodeURIComponent(u.username), body, "PATCH"); draw(); say("✓ " + msg, true); }
    catch (e) { say("✗ " + e.message, false); draw(); }
  }

  function draw() {
    const rows = data.users.map((u) => {
      const me = u.username === data.me;
      const role = mk("select", { disabled: u.builtin, title: u.builtin ? "The built-in administrator from .env" : "" },
        ...data.roles.map((r) => mk("option", { value: r.id, textContent: r.label, selected: r.id === u.role })));
      role.onchange = () => {
        if (me && role.value !== "admin" && !confirm("Take administrator rights away from your own account? You will lose access to Settings.")) { role.value = u.role; return; }
        change(u, { role: role.value }, `${u.username} is now ${role.options[role.selectedIndex].text.toLowerCase()}`);
      };
      const en = mk("input", { type: "checkbox", checked: u.enabled, disabled: u.builtin || me, title: me ? "You cannot disable your own account" : "" });
      en.onchange = () => change(u, { enabled: en.checked }, `${u.username} ${en.checked ? "enabled" : "disabled (signed out everywhere)"}`);
      const reset = mk("button", { type: "button", className: "btn tiny", textContent: "Reset password", disabled: u.builtin });
      reset.onclick = () => {
        const pw = prompt(`New password for ${u.username} (8+ characters). Tell them to change it on their Account page.`);
        if (pw) change(u, { password: pw }, `password of ${u.username} reset – signed out everywhere`);
      };
      const del = mk("button", { type: "button", className: "btn tiny danger", textContent: "Remove", disabled: u.builtin || me });
      del.onclick = async () => {
        if (!confirm(`Remove user ${u.username}? Their entries in the event log stay.`)) return;
        try { data = await call("/" + encodeURIComponent(u.username), null, "DELETE"); draw(); say(`✓ ${u.username} removed`, true); }
        catch (e) { say("✗ " + e.message, false); }
      };
      const name = mk("input", { type: "text", value: u.name || "", placeholder: u.builtin ? "built-in (.env)" : "full name", maxLength: 64, disabled: u.builtin });
      name.onchange = () => change(u, { name: name.value }, `name of ${u.username} saved`);
      return mk("tr", { className: u.enabled ? "" : "muted" },
        mk("td", {}, mk("b", { textContent: u.username }), me ? mk("span", { className: "muted small", textContent: " (you)" }) : null),
        mk("td", {}, name), mk("td", {}, role), mk("td", {}, en),
        mk("td", { className: "small muted", textContent: u.builtin ? "–" : when(u.last_login) }),
        mk("td", { className: "acts" }, reset, " ", del));
    });
    $("usertable").replaceChildren(
      mk("thead", {}, mk("tr", {}, ...["User", "Name", "Role", "Enabled", "Last sign-in", ""].map((t) => mk("th", { textContent: t })))),
      mk("tbody", {}, ...rows));
  }

  $("useradd").onsubmit = async (e) => {
    e.preventDefault();
    try {
      data = await call("", { username: $("nu_user").value.trim(), name: $("nu_name").value.trim(),
        role: $("nu_role").value, password: $("nu_pw").value });
      say(`✓ ${$("nu_user").value.trim()} added`, true);
      $("useradd").reset(); draw();
    } catch (err) { say("✗ " + err.message, false); }
  };

  call("").then((d) => { data = d; draw(); }).catch((e) => say("✗ " + e.message, false));
})();
