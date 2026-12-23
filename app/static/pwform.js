"use strict";
/* Change-password form (_pwform.html), on the Account and Settings pages. Any signed-in user
   changes their own password; this browser stays signed in, the user's other browsers are signed out. */
(() => {
  const $ = (id) => document.getElementById(id);
  const f = $("pwform"); if (!f) return;
  const cur = $("pw_cur"), nw = $("pw_new"), rep = $("pw_rep"), hint = $("pw_hint"), match = $("pw_match"), res = $("pw_res");
  const say = (text, ok) => { res.hidden = false; res.className = "result " + (ok ? "ok" : "err"); res.textContent = text; };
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
    if (nw.value !== rep.value) { say("The two new passwords do not match", false); rep.focus(); return; }
    if (nw.value.length < 8) { say("Use at least 8 characters", false); nw.focus(); return; }
    $("pw_btn").disabled = true;
    try {
      const r = await fetch("/api/v1/settings/password", { method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-Requested-With": "p3-dashboard" },
        body: JSON.stringify({ current: cur.value, new: nw.value, confirm: rep.value }) });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(j.error || r.statusText);
      f.reset(); check(); $("pw_show").checked = false; [cur, nw, rep].forEach((i) => { i.type = "password"; });
      say("✓ " + j.message, true);
    } catch (err) {
      say("✗ " + err.message, false);
      if (/current/i.test(err.message)) { cur.select(); cur.focus(); }
    }
    $("pw_btn").disabled = false;
  };
})();
