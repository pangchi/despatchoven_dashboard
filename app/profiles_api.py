"""Profile editor API. Reading: API key or dashboard. Writing: dashboard password session only,
PROFILE_WRITE_ENABLED on, and no profile running."""
import json
from datetime import datetime

from flask import Blueprint, Response, current_app, g, jsonify, request

from . import profile_proto as P
from .auth import api_auth, session_api
from .controller import ControllerError
from .ovens import OvenNotFound, request_oven, slug
from .profiles import ProfileBusy, ValidationFailed, export_document, normalise, parse_document, validate

bp = Blueprint("profiles_api", __name__, url_prefix="/api/v1/profiles")


def _svc():
    return current_app.extensions["p3"]


def _oven():
    return request_oven(_svc())


def _version():
    from . import __version__
    return __version__


@bp.errorhandler(ProfileBusy)
def _busy(e):
    return jsonify(error=str(e)), 409


@bp.errorhandler(ValidationFailed)
def _invalid(e):
    return jsonify(error="the profile has problems", problems=e.problems), 422


@bp.errorhandler(P.ProfileError)
@bp.errorhandler(P.ModbusException)
@bp.errorhandler(ControllerError)
def _device(e):
    return jsonify(error=f"controller: {e}"), 502


@bp.errorhandler(OvenNotFound)
def _no_oven(e):
    return jsonify(error=str(e)), 404


@bp.errorhandler(ValueError)
def _bad(e):
    return jsonify(error=str(e)), 400


def _number(n):
    if not 0 <= n < P.MAX_PROFILES:
        raise ValueError(f"profile number must be 0-{P.MAX_PROFILES - 1}")
    return n


@bp.get("")
@api_auth
def directory():
    svc, o = _svc(), _oven()
    d = o.profiles.directory()
    lo, hi = o.profiles.limits()
    user = getattr(g, "user", None)
    d.update(write_enabled=svc.cfg.PROFILE_WRITE_ENABLED, running=o.profiles.running(),
             can_write=bool(user and user.get("kind") == "password" and user.get("role") in ("admin", "engineer")),
             sp_min=lo, sp_max=hi, units=(o.ctl.info or {}).get("units_label", ""),
             selected=(o.mon.latest or {}).get("selected_profile"), oven=o.spec())
    return jsonify(d)


@bp.get("/<int:number>")
@api_auth
def read(number):
    return jsonify(_oven().profiles.read(_number(number)))


@bp.get("/<int:number>/plan")
@api_auth
def plan_source(number):
    """The profile for the dashboard's profile map (a remembered copy or a backup if the controller is busy)."""
    return jsonify(_oven().profiles.plan_source(_number(number)))


@bp.post("/validate")
@api_auth
def check():
    body = request.get_json(silent=True) or {}
    number = _number(int(body.get("number", 0)))
    p = normalise(body.get("profile") or {})
    lo, hi = _oven().profiles.limits()
    used = body.get("existing")
    existing = set(int(x) for x in used) if isinstance(used, list) else None
    free = body.get("free_segments")
    return jsonify(problems=validate(p, number, lo, hi, existing, int(free) if free is not None else None))


@bp.put("/<int:number>")
@session_api(role="engineer")
def save(number):
    body = request.get_json(silent=True) or {}
    if not isinstance(body.get("profile"), dict):
        raise ValueError("send {\"profile\": {...}}")
    reason = body.get("reason") if body.get("reason") in ("edit", "create", "copy", "restore") else "edit"
    return jsonify(_oven().profiles.save(_number(number), body["profile"], g.actor, reason))


@bp.delete("/<int:number>")
@session_api(role="engineer")
def delete(number):
    return jsonify(_oven().profiles.delete(_number(number), g.actor))


@bp.get("/export")
@api_auth
def export():
    """Read every profile from the controller and download them as one JSON file (also kept as a backup)."""
    o = _oven()
    profiles = o.profiles.read_all()
    bid = None
    try:
        bid = o.profiles.store_backup(profiles, g.actor, "manual")
        o.db.log_event(g.actor, "profile_backup", {"profiles": len(profiles), "backup": bid})
    except Exception:
        pass
    doc = export_document(profiles, _version(), note=f"{o.name}, backup #{bid}" if bid else o.name)
    doc["oven"] = o.name
    name = f"protocol3-profiles_{slug(o.name)}_{datetime.now():%Y%m%d-%H%M}.json"
    return Response(json.dumps(doc, indent=2), mimetype="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@bp.get("/backups")
@api_auth
def backups():
    return jsonify(backups=_oven().profiles.list_backups())


@bp.get("/backups/<int:bid>")
@api_auth
def backup_file(bid):
    svc = _svc()
    b = _oven().profiles.get_backup(bid)
    if not b:
        return jsonify(error="backup not found"), 404
    src = svc.ovens.names().get(b["oven_id"], f"oven {b['oven_id']}")
    doc = export_document(b["profiles"], _version(),
                          note=f"{src}, backup #{bid} ({b['reason']}, {b['ts']:%Y-%m-%d %H:%M})")
    doc["oven"] = src
    return Response(json.dumps(doc, indent=2), mimetype="application/json",
                    headers={"Content-Disposition": f'attachment; filename="protocol3-backup-{bid}.json"'})


@bp.post("/restore")
@session_api(role="engineer")
def restore():
    """Write profiles from a backup/export file. Body: {"document": {...}, "numbers": [optional subset],
    "target": optional number when restoring a single profile under another number}."""
    o = request_oven(_svc(), required_enabled=True)
    body = request.get_json(silent=True) or {}
    items = parse_document(body.get("document"))
    wanted = body.get("numbers")
    if isinstance(wanted, list):
        items = [p for p in items if p["number"] in {int(x) for x in wanted}]
    if not items:
        raise ValueError("nothing selected to restore")
    target = body.get("target")
    if target is not None:
        if len(items) != 1:
            raise ValueError("a different target number only works for one profile")
        items[0]["number"] = _number(int(target))
    results = []
    for p in items:
        try:
            r = o.profiles.save(p["number"], p, g.actor, "restore")
            results.append({"number": p["number"], "name": p["name"], "ok": True, "verified": r["verified"],
                            "warnings": r["warnings"]})
        except ValidationFailed as e:
            results.append({"number": p["number"], "name": p["name"], "ok": False, "error": "; ".join(e.problems)})
        except (ProfileBusy, P.ProfileError, P.ModbusException, ControllerError) as e:
            results.append({"number": p["number"], "name": p["name"], "ok": False, "error": str(e)})
            if isinstance(e, ProfileBusy):
                break
    o.db.log_event(g.actor, "profile_restored", {"results": [{k: r[k] for k in ("number", "ok")} for r in results]},
                     ok=all(r["ok"] for r in results))
    return jsonify(results=results)
