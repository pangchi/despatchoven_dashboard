"""Protocol 3 remote monitor - Flask application factory."""
import logging
import os
from datetime import date, datetime, timedelta

from flask import Flask
from flask.json.provider import DefaultJSONProvider

from .config import Config
from .controller import Bus
from .db import Database
from .ovens import OvenConfigError, OvenSet, parse_ovens
from .poller import Poller
from .lockout import Lockouts

def _read_version():
    """Single source of truth: the VERSION file in the project root."""
    try:
        from pathlib import Path
        return (Path(__file__).resolve().parent.parent / "VERSION").read_text().strip() or "unknown"
    except OSError:
        return "unknown"


__version__ = _read_version()
log = logging.getLogger("protocol3")


class _JSON(DefaultJSONProvider):
    def default(self, o):
        if isinstance(o, (datetime, date)):
            return o.isoformat()
        return super().default(o)


class Services:
    """Shared app state. Per-oven things (controller, live monitor, runs, profiles) are in svc.ovens."""

    def __init__(self, cfg, db, lockouts):
        self.cfg, self.db, self.lockouts = cfg, db, lockouts
        from .users import UserStore
        self.users = UserStore(cfg.USERS_FILE)
        self.bus = Bus(cfg)
        self.ovens = OvenSet(self)
        self.poller = Poller(self)
        from .updater import Updater
        self.updater = Updater(self)


def create_app(cfg=None):
    cfg = cfg or Config()
    logging.basicConfig(level=cfg.LOG_LEVEL, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for p in cfg.validate():
        log.warning("config: %s", p)
    if len(cfg.SECRET_KEY) < 16:
        raise RuntimeError("SECRET_KEY must be set in .env (python -m app.tools gen-secret)")

    app = Flask(__name__)
    app.json = _JSON(app)
    app.config.update(
        SECRET_KEY=cfg.SECRET_KEY, P3=cfg,
        SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_SECURE=cfg.SESSION_COOKIE_SECURE,
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
    )

    db = Database(cfg)
    db_error = None
    try:
        db.connect()
    except Exception as e:
        # Start anyway so the dashboard and Settings page stay reachable; the poller retries.
        db_error = str(e).strip().splitlines()[0] if str(e).strip() else repr(e)
        log.error("database unavailable at start: %s", db_error)
    svc = app.extensions["p3"] = Services(cfg, db, Lockouts(db, cfg))
    try:
        specs = parse_ovens(cfg.OVENS, cfg.MODBUS_ADDRESS)
    except OvenConfigError as e:
        log.error("OVENS in .env is invalid (%s) - using one oven at address %s", e, cfg.MODBUS_ADDRESS)
        specs = parse_ovens("", cfg.MODBUS_ADDRESS)
    svc.ovens.build(specs, svc.bus)
    poller = svc.poller
    if db_error:
        poller.set_db(False, db_error)

    from . import api, params_api, profiles_api, runs_api, settings_api, web
    app.register_blueprint(api.bp)
    app.register_blueprint(profiles_api.bp)
    app.register_blueprint(params_api.bp)
    app.register_blueprint(runs_api.bp)
    app.register_blueprint(settings_api.bp)
    app.register_blueprint(web.bp)

    import psycopg2

    @app.errorhandler(psycopg2.Error)
    def _db_down(e):
        msg = str(e).strip().splitlines()[0] if str(e).strip() else "database error"
        return {"error": f"database unavailable: {msg}"}, 503

    @app.context_processor
    def _inject_version():
        from flask import g
        ovens = svc.ovens.all()
        return {"app_version": __version__, "who": getattr(g, "user", None), "simulator": cfg.simulator,
                "ovens": [o.spec() for o in ovens], "multi_oven": len(ovens) > 1,
                "update_available": (svc.updater.available or {}).get("version"),
                "event_names": [(cfg.EVENT_NAMES.split("|") + [""] * 5)[i].strip() for i in range(5)]}

    @app.url_defaults
    def _static_cache_bust(endpoint, values):
        # /static/app.js?v=1.4.1 - browsers fetch fresh JS/CSS after every update
        if endpoint == "static":
            values.setdefault("v", __version__)

    @app.after_request
    def _headers(resp):
        resp.headers.setdefault("X-App-Version", __version__)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        return resp

    # Only one poller may own the serial port: run under ONE worker process.
    if cfg.START_POLLER:
        poller.start()
        svc.updater.on_startup()          # log a finished update once the new version runs
        svc.updater.start()
        log.info("Protocol 3 monitor %s started (port %s, %d oven(s))", __version__, cfg.SERIAL_PORT, len(specs))
    db.log_event("system", "startup", {"version": __version__, "port": cfg.SERIAL_PORT,
                                       "ovens": [f"{o['name']}@{o['address']}" for o in specs]})
    return app
