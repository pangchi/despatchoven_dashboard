import secrets
from urllib.parse import urlparse

from flask import Blueprint, abort, current_app, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from .auth import current_user, find_account, login_required, password_required, password_user, pw_fingerprint

# compared against when the user name does not exist, so the response time does not reveal it
_DUMMY_HASH = generate_password_hash(secrets.token_hex(16))

bp = Blueprint("web", __name__)


@bp.get("/")
@login_required
def index():
    """One oven: its dashboard. Several: the overview, each card opening /oven/<id>."""
    svc = current_app.extensions["p3"]
    ovens = svc.ovens.all()
    if len(ovens) == 1:
        return render_template("index.html", cfg=svc.cfg, oven=ovens[0])
    return render_template("overview.html", cfg=svc.cfg)


@bp.get("/oven/<int:oven_id>")
@login_required
def oven_page(oven_id):
    svc = current_app.extensions["p3"]
    oven = svc.ovens.get(oven_id)
    if oven is None:
        abort(404)
    return render_template("index.html", cfg=svc.cfg, oven=oven)


@bp.get("/runs")
@login_required
def runs_page():
    return render_template("runs.html")


@bp.get("/runs/<int:run_id>")
@login_required
def run_page(run_id):
    return render_template("run.html", run_id=run_id)


@bp.get("/params")
@login_required
def params_page():
    svc = current_app.extensions["p3"]
    try:
        oven = svc.ovens.get(int(request.args.get("oven"))) or svc.ovens.default()
    except (TypeError, ValueError):
        oven = svc.ovens.get(1) or svc.ovens.default()
    from .params import CATALOG
    return render_template("params.html", cfg=svc.cfg, oven=oven, n_params=len(CATALOG))


@bp.get("/profiles")
@login_required
def profiles_page():
    svc = current_app.extensions["p3"]
    try:
        oven = svc.ovens.get(int(request.args.get("oven"))) or svc.ovens.default()
    except (TypeError, ValueError):
        oven = svc.ovens.get(1) or svc.ovens.default()
    return render_template("profiles.html", cfg=svc.cfg, oven=oven)


@bp.get("/events")
@login_required
def events_page():
    return render_template("events.html")


@bp.get("/account")
@password_required(role="viewer")
def account_page():
    from .users import ROLE_LABEL
    return render_template("account.html", role_label=ROLE_LABEL.get(g.user["role"], g.user["role"]))


@bp.get("/settings")
@password_required
def settings_page():
    return render_template("settings.html", cfg=current_app.extensions["p3"].cfg)


@bp.route("/login", methods=["GET", "POST"])
def login():
    from .auth import _client_ip
    from .lockout import fmt_wait
    svc = current_app.extensions["p3"]
    cfg, db = svc.cfg, svc.db
    error = None
    if request.method == "POST":
        ip = _client_ip()
        user_given = (request.form.get("username") or "").strip()[:64]
        acct = find_account(user_given)
        # count a real account even if the attacker rotates addresses; unknown names count per IP only
        subjects = [("ip", ip)]
        if acct:
            subjects.append(("user", acct["username"]))
        locked = svc.lockouts.check(subjects)
        if locked:
            error = f"Too many failed attempts. Sign-in is locked for {fmt_wait(locked[2])}."
        elif not cfg.WEB_PASSWORD_HASH and not svc.users.all():
            error = "Web login is not configured (WEB_PASSWORD_HASH)."
        else:
            # always run the (slow) hash check so timing does not reveal whether the username exists
            pw_ok = check_password_hash(acct["hash"] if acct and acct["hash"] else _DUMMY_HASH,
                                        request.form.get("password", ""))
            if pw_ok and acct and acct.get("enabled", True):
                svc.lockouts.success(subjects)
                session.clear()
                session["user"] = acct["username"]
                session["pwv"] = pw_fingerprint(pw_hash=acct["hash"])
                session.permanent = True
                if not acct.get("builtin"):
                    svc.users.touch_login(acct["username"])
                nxt = request.args.get("next", "")
                if not nxt.startswith("/") or nxt.startswith("//") or urlparse(nxt).netloc:
                    nxt = url_for("web.index")
                db.log_event(f"web:{acct['username']}", "login", {"ip": ip, "role": acct["role"]})
                return redirect(nxt)
            if pw_ok and acct:                    # right password, disabled account
                db.log_event("web", "login_failed", {"ip": ip, "username": user_given, "reason": "account disabled"},
                             ok=False)
                return render_template("login.html", error="This account is disabled. Ask an administrator.",
                                       note=None, local=None)
            res = svc.lockouts.failure(subjects)
            db.log_event("web", "login_failed", {"ip": ip, "username": user_given,
                                                 "attempts_left": res["remaining"]}, ok=False)
            for scope, subject, minutes, level in res["locked"]:
                db.log_event("web", "login_locked", {"scope": scope, "subject": subject, "minutes": minutes,
                                                     "level": level, "ip": ip, "username": user_given}, ok=False)
            if res["locked"]:
                longest = max(m for _, _, m, _ in res["locked"])
                error = f"Too many failed attempts. Sign-in is locked for {longest} minute{'s' if longest != 1 else ''}."
            elif res["remaining"] is not None and res["remaining"] <= 2:
                error = (f"Invalid username or password. {res['remaining']} attempt"
                         f"{'s' if res['remaining'] != 1 else ''} left before sign-in is locked.")
            else:
                error = "Invalid username or password."
    note = None
    if request.args.get("why") == "settings":
        note = "Settings need a password sign-in, even on the local network."
    local = current_user() if not password_user() else None
    return render_template("login.html", error=error, note=note, local=local)


@bp.post("/logout")
def logout():
    if session.get("user"):
        from .auth import _client_ip
        current_app.extensions["p3"].db.log_event(f"web:{session['user']}", "logout", {"ip": _client_ip()})
    session.clear()
    return redirect(url_for("web.login"))
