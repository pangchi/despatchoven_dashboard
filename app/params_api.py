"""Controller parameter backup API. Reading / backing up: API key or dashboard.
Restore and delete: dashboard password session only, PARAM_WRITE_ENABLED on, oven idle."""
import json
from datetime import datetime

from flask import Blueprint, Response, current_app, g, jsonify, request

from . import params as PM
from .auth import api_auth, session_api
from .db import DatabaseUnavailable
from .ovens import OvenNotFound, request_oven, slug

bp = Blueprint("params_api", __name__, url_prefix="/api/v1/params")


def _svc():
    return current_app.extensions["p3"]


def _oven():
    return request_oven(_svc())


def _version():
    from . import __version__
    return __version__


@bp.errorhandler(PM.ParamError)
def _bad(e):
    return jsonify(error=str(e)), 400


@bp.errorhandler(OvenNotFound)
def _no_oven(e):
    return jsonify(error=str(e)), 404


@bp.errorhandler(DatabaseUnavailable)
def _no_db(e):
    return jsonify(error=str(e)), 503


@bp.get("/catalog")
@api_auth
def catalog():
    return jsonify(PM.catalog_json())


@bp.get("")
@api_auth
def read_now():
    """Read every parameter from the oven now (a few seconds on the bus)."""
    o = _oven()
    values, errors = o.params.read_all()
    return jsonify(oven=o.spec(), values=values, errors=errors, read_at=datetime.now().astimezone(),
                   text={k: PM.text(PM.BY_KEY[k], v) for k, v in values.items()},
                   can_restore=_can_restore(), write_enabled=_svc().cfg.PARAM_WRITE_ENABLED,
                   running=o.params.running())


def _can_restore():
    user = getattr(g, "user", None)
    return bool(user and user.get("kind") == "password" and user.get("role") == "admin")


@bp.post("/backup")
@api_auth
def backup():
    o = _oven()
    label = ((request.get_json(silent=True) or {}).get("label") or "").strip()[:100] or None
    b = o.params.backup(g.actor, "manual", label)
    return jsonify(id=b["id"], ts=b["ts"], params=len(b["values"]) - len(b["errors"]), unreadable=b["errors"])


@bp.get("/backups")
@api_auth
def backups():
    o = _oven()
    return jsonify(oven=o.spec(), backups=o.params.list_backups(), can_restore=_can_restore(),
                   write_enabled=_svc().cfg.PARAM_WRITE_ENABLED)


@bp.get("/backups/<int:bid>")
@api_auth
def download(bid):
    svc, o = _svc(), _oven()
    b = o.params.get_backup(bid)
    if not b:
        return jsonify(error="backup not found"), 404
    src = svc.ovens.names().get(b["oven_id"], f"oven {b['oven_id']}")
    doc = PM.export_document(b["params"], b["info"], src, _version(),
                             note=" · ".join(x for x in (b["label"], b["reason"], f"backup #{bid}") if x))
    doc["created"] = b["ts"].isoformat()
    name = f"protocol3-parameters_{slug(src)}_{b['ts']:%Y%m%d-%H%M}.json"
    return Response(json.dumps(doc, indent=2, default=str), mimetype="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@bp.delete("/backups/<int:bid>")
@session_api
def delete(bid):
    if not _oven().params.delete_backup(bid, g.actor):
        return jsonify(error="backup not found"), 404
    return jsonify(ok=True)


def _saved_from_body(o):
    """{"backup_id": n} or {"document": {...}} -> ({key: value}, description)."""
    body = request.get_json(silent=True) or {}
    if body.get("backup_id") is not None:
        b = o.params.get_backup(int(body["backup_id"]))
        if not b:
            raise PM.ParamError("backup not found")
        return {k: v for k, v in b["params"].items() if v is not None}, f"backup #{b['id']}"
    if body.get("document") is not None:
        doc = body["document"]
        return PM.parse_document(doc), f"file from {doc.get('oven') or '?'} ({str(doc.get('created', ''))[:16]})"
    raise PM.ParamError('send {"backup_id": n} or {"document": {...}}')


@bp.post("/compare")
@api_auth
def compare():
    o = _oven()
    saved, src = _saved_from_body(o)
    rows = o.params.compare(saved)
    return jsonify(oven=o.spec(), source=src, rows=rows, differences=sum(r["differs"] for r in rows if PM.BY_KEY[r["key"]]["restore"]),
                   can_restore=_can_restore(), write_enabled=_svc().cfg.PARAM_WRITE_ENABLED,
                   running=o.params.running())


@bp.post("/restore")
@session_api
def restore():
    o = request_oven(_svc(), required_enabled=True)
    saved, src = _saved_from_body(o)
    keys = (request.get_json(silent=True) or {}).get("keys") or []
    if not isinstance(keys, list):
        raise PM.ParamError("keys must be a list")
    return jsonify(o.params.restore(saved, keys, g.actor, src))
