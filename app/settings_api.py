"""Settings endpoints (dashboard login only) and live apply."""
import logging
import re
import os
import threading
from types import SimpleNamespace

from flask import Blueprint, current_app, g, jsonify, request

from . import settings as S
from .auth import session_api
from .config import Config
from .controller import Bus, make_controller
from .db import Database
from . import ovens as OV

log = logging.getLogger(__name__)
bp = Blueprint("settings_api", __name__, url_prefix="/api/v1/settings")
_apply_lock = threading.Lock()


def _svc():
    return current_app.extensions["p3"]


def _json():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise S.SettingsError("JSON object body required")
    return data


@bp.errorhandler(S.SettingsError)
def _bad(e):
    return jsonify(error=str(e)), 400


@bp.errorhandler(TimeoutError)
def _busy(e):
    return jsonify(error="controller busy, try again"), 503


@bp.get("")
@session_api
def get_settings():
    return jsonify(S.describe(_svc().cfg))


@bp.get("/serial-ports")
@session_api
def serial_ports():
    return jsonify(ports=S.list_ports(_svc().cfg.SERIAL_PORT))


@bp.post("/test-serial")
@session_api
def test_serial():
    svc = _svc()
    params = S.serial_params(svc.cfg, _json())
    with _apply_lock, svc.poller.paused("connection test"):
        svc.bus.close()                 # free the port; the poller reopens it afterwards
        try:
            res = S.test_serial(params)
        except S.SettingsError:
            raise
        except Exception as e:
            res = {"ok": False, "error": str(e)}
    svc.db.log_event(g.actor, "settings_test_serial",
                     {"port": params.SERIAL_PORT, "baud": params.SERIAL_BAUD, "address": params.MODBUS_ADDRESS,
                      "ok": res.get("ok")}, ok=res.get("ok", False))
    return jsonify(res)


@bp.post("/detect-serial")
@session_api
def detect_serial():
    svc = _svc()
    params = S.serial_params(svc.cfg, _json())
    with _apply_lock, svc.poller.paused("auto-detect"):
        svc.bus.close()
        res = S.detect_serial(params)
    svc.db.log_event(g.actor, "settings_detect_serial", {"port": params.SERIAL_PORT, **res}, ok=res["found"])
    return jsonify(res)


@bp.post("/test-db")
@session_api
def test_db():
    res = S.test_db(S.db_params(_svc().cfg, _json()))
    return jsonify(res)


@bp.post("")
@session_api
def save_settings():
    svc = _svc()
    cfg = svc.cfg
    with _apply_lock:
        changes = S.validate(cfg, _json())
        if not changes:
            return jsonify(ok=True, changed=[], message="nothing changed")

        # 1. a new database must work before anything is written
        new_db = None
        if changes.keys() & S.DB_KEYS:
            dbp = S.db_params(cfg, {k: v for k, v in changes.items() if k in S.DB_KEYS})
            S.test_db(dbp)
            tmp = SimpleNamespace(**{**vars(cfg), **vars(dbp)})
            new_db = Database(tmp)
            try:
                new_db.connect()            # creates tables / partitions if missing
            except Exception as e:
                raise S.SettingsError(f"database: {e}")

        # 2. persist
        try:
            S.write_env(cfg.ENV_FILE, changes)
        except PermissionError as e:
            if new_db:
                new_db.close()
            return jsonify(error=f"{e} - fix ownership: sudo chown <service user> {cfg.ENV_FILE}"), 500

        # 3. apply to the running app
        for k, v in changes.items():
            os.environ[k] = "" if v is None else ("true" if v is True else "false" if v is False else str(v))
        fresh = Config(cfg.ENV_FILE)
        cfg.__dict__.update(fresh.__dict__)       # every module holds this same cfg object

        if "LOG_LEVEL" in changes:
            logging.getLogger().setLevel(cfg.LOG_LEVEL)

        if changes.keys() & S.SERIAL_KEYS:
            with svc.poller.paused("applying settings"):
                svc.bus.close()
                svc.bus = Bus(cfg)
                svc.ovens.build([o.spec() for o in svc.ovens.all()], svc.bus, force=True)

        if new_db:
            new_db.cfg = cfg
            old_db = svc.db
            svc.db = svc.lockouts.db = new_db         # ovens and the poller read svc.db
            svc.lockouts._dirty = None
            for o in svc.ovens.all():
                with o.runs.lock:
                    o.runs._loaded = False            # re-read the open run from the new DB
            try:
                old_db.close()
            except Exception:
                pass
            svc.poller.set_db(True, None)

        detail = {k: ("***" if k == "DB_PASSWORD" else v) for k, v in changes.items()}
        svc.db.log_event(g.actor, "settings_saved", detail)
        log.info("%s changed settings: %s", g.actor, ", ".join(changes))
        return jsonify(ok=True, changed=sorted(changes), settings=S.describe(cfg))


# ---------------------------------------------------------------- login locks
@bp.get("/lockouts")
@session_api
def lockouts():
    return jsonify(lockouts=_svc().lockouts.active())


@bp.post("/lockouts/unlock")
@session_api
def unlock():
    from .lockout import SCOPES
    data = _json()
    svc = _svc()
    if data.get("all") is True:
        n = svc.lockouts.unlock()
        detail = {"all": True}
    else:
        scope, subject = data.get("scope"), data.get("subject")
        if scope not in SCOPES or not isinstance(subject, str) or not subject or len(subject) > 64:
            raise S.SettingsError("give scope (user/ip/api) and subject, or all: true")
        n = svc.lockouts.unlock(scope, subject)
        detail = {"scope": scope, "subject": subject}
    svc.db.log_event(g.actor, "login_unlocked", {**detail, "cleared": n})
    return jsonify(cleared=n, lockouts=svc.lockouts.active())


# ---------------------------------------------------------------- change password
MIN_PASSWORD = 8


@bp.post("/password")
@session_api(role="viewer")
def change_password():
    """Any signed-in user changes their own password. Checks the current password, stores the new
    hash (.env for the built-in administrator, users.json for the others), applies it now and signs
    out that user's other browsers. Wrong current passwords count toward the sign-in lockout."""
    from flask import session
    from werkzeug.security import check_password_hash, generate_password_hash

    from .auth import _client_ip, pw_fingerprint
    from .lockout import fmt_wait

    svc = _svc()
    cfg = svc.cfg
    data = _json()
    current, new, confirm = (data.get(k) for k in ("current", "new", "confirm"))
    if not all(isinstance(v, str) for v in (current, new, confirm)):
        raise S.SettingsError("send current, new and confirm")
    from .auth import find_account
    from .users import check_new_password
    acct = find_account(g.user["username"])
    ip = _client_ip()
    subjects = [("user", acct["username"]), ("ip", ip)]
    locked = svc.lockouts.check(subjects)
    if locked:
        return jsonify(error=f"too many failed attempts - locked for {fmt_wait(locked[2])}"), 429
    if not acct["hash"] or not check_password_hash(acct["hash"], current):
        res = svc.lockouts.failure(subjects)
        svc.db.log_event(g.actor, "password_change_failed", {"ip": ip, "reason": "wrong current password",
                                                             "attempts_left": res["remaining"]}, ok=False)
        for scope, subject, minutes, level in res["locked"]:
            svc.db.log_event(g.actor, "login_locked", {"scope": scope, "subject": subject, "minutes": minutes,
                                                       "level": level, "ip": ip}, ok=False)
        msg = "Current password is wrong."
        if res["locked"]:
            msg += f" Sign-in is now locked for {max(m for _, _, m, _ in res['locked'])} minutes."
        elif res["remaining"] is not None and res["remaining"] <= 2:
            msg += f" {res['remaining']} attempt(s) left before sign-in is locked."
        return jsonify(error=msg), 403

    problems = []
    if new != confirm:
        problems.append("the two new passwords do not match")
    if new == current:
        problems.append("the new password must be different from the current one")
    problems += check_new_password(new, acct["username"])
    if problems:
        raise S.SettingsError("New password: " + "; ".join(problems) + ".")

    new_hash = generate_password_hash(new)
    if acct["builtin"]:
        with _apply_lock:
            try:
                S.write_env(cfg.ENV_FILE, {"WEB_PASSWORD_HASH": new_hash})
            except PermissionError as e:
                return jsonify(error=f"{e} - fix ownership: sudo chown <service user> {cfg.ENV_FILE}"), 500
            cfg.WEB_PASSWORD_HASH = new_hash
            os.environ["WEB_PASSWORD_HASH"] = new_hash     # so a later settings reload keeps the new hash
    else:
        try:
            svc.users.update(acct["username"], hash=new_hash)
        except PermissionError as e:
            return jsonify(error=f"{e} - fix ownership of {cfg.USERS_FILE}"), 500
    svc.lockouts.success(subjects)
    session["pwv"] = pw_fingerprint(pw_hash=new_hash)  # this browser stays signed in, the user's others are out
    svc.db.log_event(g.actor, "password_changed", {"ip": ip, "other_sessions": "signed out"})
    log.warning("%s changed the dashboard password from %s", g.actor, ip)
    return jsonify(ok=True, message="Password changed. Other browsers have been signed out.")


# ---------------------------------------------------------------- ovens on the bus
def _next_oven_id(svc):
    """New ovens get an id never used before, so a removed oven's history is not inherited."""
    top = max([o.id for o in svc.ovens.all()] or [0])
    try:
        with svc.db._conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT greatest((SELECT max(oven_id) FROM telemetry), (SELECT max(oven_id) FROM runs), "
                        "(SELECT max(oven_id) FROM events), (SELECT max(oven_id) FROM profile_backups))")
            top = max(top, cur.fetchone()[0] or 0)
    except Exception:
        pass
    return top + 1


def _ovens_payload(svc):
    out = []
    for o in svc.ovens.all():
        m = o.mon
        out.append({**o.spec(), "comm_ok": m.comm_ok, "comm_error": m.comm_error,
                    "pv": (m.latest or {}).get("pv"), "units": (o.ctl.info or {}).get("units_label", "")})
    return {"ovens": out, "max": OV.MAX_OVENS, "simulator": svc.cfg.simulator}


@bp.get("/ovens")
@session_api
def get_ovens():
    return jsonify(_ovens_payload(_svc()))


@bp.put("/ovens")
@session_api
def save_ovens():
    """Body: {"ovens": [{"id"?: n, "name": ..., "address": n, "enabled": bool}, ...]} in display order.
    Items without an id are new ovens. Ovens left out are removed (their history stays in the database)."""
    svc = _svc()
    cfg = svc.cfg
    items = _json().get("ovens")
    if not isinstance(items, list):
        raise S.SettingsError('send {"ovens": [...]}')
    with _apply_lock:
        current = {o.id for o in svc.ovens.all()}
        next_id = None
        specs = []
        for it in items:
            if not isinstance(it, dict):
                raise S.SettingsError("each oven must be an object")
            it = dict(it)
            if it.get("id") in (None, ""):
                next_id = next_id or _next_oven_id(svc)
                it["id"], next_id = next_id, next_id + 1
            elif int(it["id"]) not in current:
                raise S.SettingsError(f"unknown oven id {it['id']} (leave the id out for a new oven)")
            specs.append(it)
        try:
            specs = OV.validate_ovens(specs)
        except OV.OvenConfigError as e:
            raise S.SettingsError(str(e))
        old = {o.id: o.spec() for o in svc.ovens.all()}
        if [old.get(sp["id"]) for sp in specs] == specs and len(specs) == len(old):
            return jsonify(ok=True, changed=False, **_ovens_payload(svc))
        value = OV.ovens_env(specs)
        try:
            S.write_env(cfg.ENV_FILE, {"OVENS": value})
        except PermissionError as e:
            return jsonify(error=f"{e} - fix ownership: sudo chown <service user> {cfg.ENV_FILE}"), 500
        os.environ["OVENS"] = value
        cfg.__dict__.update(Config(cfg.ENV_FILE).__dict__)
        with svc.poller.paused("applying oven list"):
            svc.ovens.build(specs, svc.bus)
        detail = {"added": [sp["name"] for sp in specs if sp["id"] not in old],
                  "removed": [old[i]["name"] for i in old if i not in {sp["id"] for sp in specs}],
                  "changed": [sp["name"] for sp in specs if sp["id"] in old and old[sp["id"]] != sp]}
        svc.db.log_event(g.actor, "settings_ovens", detail)
        log.info("%s changed ovens: %s", g.actor, detail)
        return jsonify(ok=True, changed=True, **_ovens_payload(svc))


def _probe_cfg(cfg, timeout=None):
    p = SimpleNamespace(**vars(cfg))
    p.simulator = cfg.simulator                       # a property, not in vars()
    p.MODBUS_RETRIES = 0 if timeout else cfg.MODBUS_RETRIES
    if timeout:
        p.SERIAL_TIMEOUT = min(cfg.SERIAL_TIMEOUT, timeout)
    return p


@bp.post("/ovens/test")
@session_api
def test_oven():
    """Read one address on the bus with the saved bus settings. Body: {"address": n}."""
    svc = _svc()
    try:
        address = int(_json().get("address"))
    except (TypeError, ValueError):
        raise S.SettingsError("address must be a whole number")
    if not 1 <= address <= 255:
        raise S.SettingsError("Modbus address must be 1-255")
    params = S.serial_params(svc.cfg, {"address": address})
    with _apply_lock, svc.poller.paused("oven test"):
        if svc.cfg.simulator:
            o = next((o for o in svc.ovens.all() if o.address == address), None)
            res = {"ok": True, "pv": (o.mon.latest or {}).get("pv") if o else 25.0, "simulator": True}
        else:
            svc.bus.close()
            try:
                res = S.test_serial(params)
            except S.SettingsError as e:
                res = {"ok": False, "error": str(e)}
            except Exception as e:
                res = {"ok": False, "error": f"no answer at address {address}: {e}"}
    res["address"] = address
    svc.db.log_event(g.actor, "settings_test_oven", {"address": address, "ok": res.get("ok")}, ok=res.get("ok", False))
    return jsonify(res)


@bp.post("/ovens/scan")
@session_api
def scan_ovens():
    """Look for controllers on the bus. Body: {"from": 1, "to": 16} (at most 64 addresses)."""
    svc = _svc()
    data = _json()
    try:
        lo, hi = int(data.get("from", 1)), int(data.get("to", 16))
    except (TypeError, ValueError):
        raise S.SettingsError("from / to must be whole numbers")
    if not (1 <= lo <= hi <= 255) or hi - lo >= 64:
        raise S.SettingsError("scan 1-255, at most 64 addresses at a time")
    cfg = svc.cfg
    with _apply_lock, svc.poller.paused("bus scan"):
        if cfg.simulator:
            known = {o.address: o for o in svc.ovens.all()}
            res = {"found": [{"address": a, "pv": (known[a].mon.latest or {}).get("pv"), "units": ""}
                             for a in sorted(known) if lo <= a <= hi],
                   "tried": hi - lo + 1, "complete": True,
                   "note": "simulator: only the configured ovens are reported"}
        else:
            svc.bus.close()
            pcfg = _probe_cfg(cfg, timeout=0.3)
            bus = Bus(pcfg)
            try:
                res = S.scan_bus(lambda a: make_controller(pcfg, a, bus), range(lo, hi + 1))
            except Exception as e:
                raise S.SettingsError(f"cannot open {cfg.SERIAL_PORT}: {e}")
            finally:
                bus.close()
    known = {o.address: o.name for o in svc.ovens.all()}
    for f in res["found"]:
        f["oven"] = known.get(f["address"])
    svc.db.log_event(g.actor, "settings_scan_bus", {"from": lo, "to": hi,
                                                    "found": [f["address"] for f in res["found"]]})
    return jsonify(res)


# ---------------------------------------------------------------- software update
def _updater():
    return _svc().updater


@bp.get("/update")
@session_api
def update_status():
    return jsonify(_updater().status())


@bp.post("/update/check")
@session_api
def update_check():
    from .updater import UpdateError
    try:
        _updater().check(g.actor)
    except UpdateError as e:
        return jsonify(error=str(e), **_updater().status()), 502
    return jsonify(_updater().status())


@bp.post("/update/install")
@session_api
def update_install():
    """Body: {"confirm_runs": true} is needed while an oven has a run in progress."""
    from .updater import UpdateError
    up = _updater()
    busy = up.runs_in_progress()
    if busy and not _json().get("confirm_runs"):
        return jsonify(error="run in progress on " + ", ".join(busy), runs_in_progress=busy, needs_confirm=True), 409
    try:
        res = up.install(g.actor)
    except UpdateError as e:
        return jsonify(error=str(e)), 400
    return jsonify(res)


@bp.post("/update/rollback")
@session_api
def update_rollback():
    from .updater import UpdateError
    up = _updater()
    busy = up.runs_in_progress()
    if busy and not _json().get("confirm_runs"):
        return jsonify(error="run in progress on " + ", ".join(busy), runs_in_progress=busy, needs_confirm=True), 409
    try:
        res = up.rollback(g.actor)
    except UpdateError as e:
        return jsonify(error=str(e)), 400
    return jsonify(res)


# ---------------------------------------------------------------- settings backup / restore
SETTINGS_FORMAT = "protocol3-monitor-settings"
SECRET_KEYS = ("WEB_USERNAME", "WEB_PASSWORD_HASH", "API_KEYS")


@bp.get("/export")
@session_api
def export_settings():
    """Every Settings-page value and the oven list as JSON. ?secrets=1 adds the DB password,
    sign-in user/password hash and API keys (the file then works as a full restore - keep it safe)."""
    from flask import Response
    import json as _json_mod
    import socket
    from datetime import datetime
    from . import __version__
    svc = _svc()
    cfg = svc.cfg
    secrets = request.args.get("secrets") in ("1", "true", "yes")
    settings = {}
    for key, _sec, _label, typ, _o, _h in S.FIELDS:
        if typ == "secret" and not secrets:
            continue
        settings[key] = getattr(cfg, key, None)
    doc = {"format": SETTINGS_FORMAT, "version": 1, "app_version": __version__, "host": socket.gethostname(),
           "created": datetime.now().astimezone().isoformat(), "settings": settings,
           "ovens": [o.spec() for o in svc.ovens.all()]}
    if secrets:
        doc["secrets"] = {"WEB_USERNAME": cfg.WEB_USERNAME, "WEB_PASSWORD_HASH": cfg.WEB_PASSWORD_HASH,
                          "API_KEYS": ",".join(f"{n}:{k}" for n, k in cfg.API_KEYS.items()),
                          "users": svc.users.all()}
    svc.db.log_event(g.actor, "settings_exported", {"secrets": secrets})
    name = f"oven-dashboard-settings_{socket.gethostname()}_{datetime.now():%Y%m%d-%H%M}{'_with-secrets' if secrets else ''}.json"
    return Response(_json_mod.dumps(doc, indent=2, default=str), mimetype="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@bp.post("/import-secrets")
@session_api
def import_secrets():
    """Restore sign-in user, password hash and API keys from a settings backup.
    This browser stays signed in; others are signed out if the password changed."""
    from flask import session
    from .auth import pw_fingerprint
    svc = _svc()
    cfg = svc.cfg
    data = _json()
    changes = {}
    user = data.get("WEB_USERNAME")
    if user is not None:
        if not isinstance(user, str) or not re.fullmatch(r"[A-Za-z0-9_.@-]{1,64}", user):
            raise S.SettingsError("user name: 1-64 letters, digits or _ . @ -")
        changes["WEB_USERNAME"] = user
    h = data.get("WEB_PASSWORD_HASH")
    if h is not None:
        if not isinstance(h, str) or not re.fullmatch(r"(scrypt|pbkdf2):[^\s'\"]{20,400}", h):
            raise S.SettingsError("password hash is not a werkzeug hash")
        changes["WEB_PASSWORD_HASH"] = h
    keys = data.get("API_KEYS")
    if keys is not None:
        if not isinstance(keys, str) or len(keys) > 4000 or any(c in keys for c in "'\"\\\n "):
            raise S.SettingsError("API keys: name:key,name:key")
        for item in filter(None, keys.split(",")):
            name, _, key = item.partition(":")
            if not name or len(key) < 16:
                raise S.SettingsError(f"API key {name or '?'}: needs name:key with a key of 16+ characters")
        changes["API_KEYS"] = keys
    changes = {k: v for k, v in changes.items() if (getattr(cfg, k) if k != "API_KEYS" else
                                                     ",".join(f"{n}:{x}" for n, x in cfg.API_KEYS.items())) != v}
    users = None
    if data.get("users") is not None:
        from .users import UserError, validate_backup_users
        try:
            users = validate_backup_users(data["users"], changes.get("WEB_USERNAME", cfg.WEB_USERNAME))
        except UserError as e:
            raise S.SettingsError(str(e))
        cur = [{k: u.get(k) for k in ("username", "name", "role", "hash", "enabled")} for u in svc.users.all()]
        if cur == [{k: u.get(k) for k in ("username", "name", "role", "hash", "enabled")} for u in users]:
            users = None
    if not changes and users is None:
        return jsonify(ok=True, changed=[])
    if users is not None:
        if g.user["username"].lower() not in {u["username"].lower() for u in users} and not g.user.get("builtin"):
            raise S.SettingsError("the file's user list does not include your own account - "
                                  "sign in as the built-in administrator to restore it")
        svc.users.replace_all(users)
    with _apply_lock:
        try:
            if changes:
                S.write_env(cfg.ENV_FILE, changes)
        except PermissionError as e:
            return jsonify(error=f"{e} - fix ownership: sudo chown <service user> {cfg.ENV_FILE}"), 500
        for k, v in changes.items():
            os.environ[k] = v
        cfg.__dict__.update(Config(cfg.ENV_FILE).__dict__)
    if g.user.get("builtin"):                          # this browser stays signed in
        session["user"] = cfg.WEB_USERNAME
        session["pwv"] = pw_fingerprint(cfg)
    else:
        from .auth import find_account
        me = find_account(g.user["username"])
        if me:
            session["pwv"] = pw_fingerprint(pw_hash=me["hash"])
    changed = sorted(changes) + (["users"] if users is not None else [])
    svc.db.log_event(g.actor, "settings_secrets_restored", {"changed": changed})
    log.warning("%s restored %s from a settings backup", g.actor, ", ".join(changed))
    return jsonify(ok=True, changed=changed)


# ---------------------------------------------------------------- users (administrators only)
def _users_payload(svc):
    from .users import ROLES, ROLE_LABEL, public
    cfg = svc.cfg
    me = g.user["username"]
    builtin = public({"username": cfg.WEB_USERNAME, "name": "", "role": "admin", "enabled": True}, builtin=True)
    return {"users": [builtin] + [public(u) for u in svc.users.all()], "me": me,
            "roles": [{"id": r, "label": ROLE_LABEL[r]} for r in ROLES], "file": str(cfg.USERS_FILE)}


@bp.get("/users")
@session_api
def list_users():
    return jsonify(_users_payload(_svc()))


@bp.post("/users")
@session_api
def create_user():
    """Body: {"username", "name", "role", "password"}."""
    from werkzeug.security import generate_password_hash
    from .users import UserError, check_new_password
    svc = _svc()
    d = _json()
    pw = d.get("password")
    if not isinstance(pw, str):
        raise S.SettingsError("send a password")
    problems = check_new_password(pw, d.get("username", ""))
    if problems:
        raise S.SettingsError("Password: " + "; ".join(problems) + ".")
    try:
        u = svc.users.create(d.get("username"), d.get("name"), d.get("role"), generate_password_hash(pw),
                             svc.cfg.WEB_USERNAME)
    except UserError as e:
        raise S.SettingsError(str(e))
    except PermissionError as e:
        return jsonify(error=f"{e} - fix ownership of {svc.cfg.USERS_FILE}"), 500
    svc.db.log_event(g.actor, "user_created", {"user": u["username"], "role": u["role"]})
    log.warning("%s created user %s (%s)", g.actor, u["username"], u["role"])
    return jsonify(_users_payload(svc))


@bp.patch("/users/<username>")
@session_api
def update_user(username):
    """Body: any of {"name", "role", "enabled", "password"} (password = reset by the administrator)."""
    from werkzeug.security import generate_password_hash
    from .users import UserError, check_new_password
    svc = _svc()
    if username.lower() == svc.cfg.WEB_USERNAME.lower():
        raise S.SettingsError("the built-in administrator is managed in .env (change its password with Change password)")
    d = _json()
    changes, detail = {}, {"user": username}
    if "name" in d:
        changes["name"] = d["name"]
    if "role" in d:
        changes["role"] = d["role"]; detail["role"] = d["role"]
    if "enabled" in d:
        changes["enabled"] = bool(d["enabled"]); detail["enabled"] = bool(d["enabled"])
    if d.get("password"):
        problems = check_new_password(d["password"], username)
        if problems:
            raise S.SettingsError("Password: " + "; ".join(problems) + ".")
        changes["hash"] = generate_password_hash(d["password"]); detail["password"] = "reset"
    if not changes:
        raise S.SettingsError("nothing to change")
    try:
        svc.users.update(username, **changes)
    except UserError as e:
        raise S.SettingsError(str(e))
    except PermissionError as e:
        return jsonify(error=f"{e} - fix ownership of {svc.cfg.USERS_FILE}"), 500
    svc.db.log_event(g.actor, "user_updated", detail)
    return jsonify(_users_payload(svc))


@bp.delete("/users/<username>")
@session_api
def delete_user(username):
    from .users import UserError
    svc = _svc()
    if username.lower() == svc.cfg.WEB_USERNAME.lower():
        raise S.SettingsError("the built-in administrator cannot be removed")
    try:
        svc.users.delete(username)
    except UserError as e:
        raise S.SettingsError(str(e))
    svc.db.log_event(g.actor, "user_deleted", {"user": username})
    log.warning("%s removed user %s", g.actor, username)
    return jsonify(_users_payload(svc))
