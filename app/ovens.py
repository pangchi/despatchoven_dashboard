"""Several Protocol 3 ovens on one RS-485 bus.

The list of ovens lives in .env as OVENS (JSON), so the app knows what to poll even
while the database is down:
    OVENS='[{"id": 1, "name": "Oven 1", "address": 1, "enabled": true}, ...]'
`id` is permanent and tags every telemetry row, run, event and profile backup; name
and address can change freely. Without OVENS there is one oven, id 1, at MODBUS_ADDRESS.
"""
import json
import logging
import re
import threading
import time

from . import registers as R

log = logging.getLogger(__name__)

NAME_RE = re.compile(r"^[^'\"\\\n\r\t]{1,32}$")
MAX_OVENS = 16


class OvenConfigError(ValueError):
    pass


def parse_ovens(text, default_address=1):
    """OVENS value -> list of {id, name, address, enabled}. Raises OvenConfigError."""
    if not (text or "").strip():
        return [{"id": 1, "name": "Oven 1", "address": int(default_address), "enabled": True}]
    try:
        items = json.loads(text)
    except ValueError as e:
        raise OvenConfigError(f"OVENS is not valid JSON: {e}")
    return validate_ovens(items)


def validate_ovens(items):
    if not isinstance(items, list) or not items:
        raise OvenConfigError("at least one oven is needed")
    if len(items) > MAX_OVENS:
        raise OvenConfigError(f"at most {MAX_OVENS} ovens")
    out, ids, addrs = [], set(), set()
    for it in items:
        if not isinstance(it, dict):
            raise OvenConfigError("each oven must be an object")
        try:
            oid, addr = int(it.get("id")), int(it.get("address"))
        except (TypeError, ValueError):
            raise OvenConfigError("oven id and address must be whole numbers")
        name = str(it.get("name", "")).strip()
        if not 1 <= oid <= 32767:
            raise OvenConfigError(f"oven id {oid} out of range")
        if not NAME_RE.match(name):
            raise OvenConfigError(f"oven name {name!r}: 1-32 characters, no quotes or backslashes")
        if not 1 <= addr <= 255:
            raise OvenConfigError(f"{name}: Modbus address must be 1-255")
        if oid in ids:
            raise OvenConfigError(f"duplicate oven id {oid}")
        if addr in addrs:
            raise OvenConfigError(f"two ovens use Modbus address {addr} - every oven on the bus needs its own")
        ids.add(oid); addrs.add(addr)
        out.append({"id": oid, "name": name, "address": addr, "enabled": bool(it.get("enabled", True))})
    if not any(o["enabled"] for o in out):
        raise OvenConfigError("at least one oven must be enabled")
    return out


def ovens_env(ovens):
    return json.dumps([{k: o[k] for k in ("id", "name", "address", "enabled")} for o in ovens], separators=(",", ":"))


class OvenDB:
    """The shared Database, but every event logged through it is tagged with this oven."""

    def __init__(self, svc, oven_id):
        self._svc, self.oven_id = svc, oven_id

    def __getattr__(self, name):
        return getattr(self._svc.db, name)

    def log_event(self, *a, **kw):
        kw.setdefault("oven_id", self.oven_id)
        return self._svc.db.log_event(*a, **kw)


class OvenMonitor:
    """Live state of one oven: last snapshot, communication, active/idle, logging timers."""

    def __init__(self, oven):
        self.oven = oven
        self.lock = threading.Lock()
        self.latest = None
        self.comm_ok = False
        self.comm_error = None
        self.last_ok_ts = None
        self.state = "idle"
        self.samples_logged = 0
        self._last_active_mono = 0.0
        self._last_log_mono = 0.0
        self._prev_sig = None
        self.fails = 0
        self.next_poll = 0.0                # monotonic time this oven is due

    def reset(self):
        with self.lock:
            self.latest, self.comm_ok, self.comm_error, self._prev_sig = None, False, None, None
            self.fails, self.next_poll = 0, 0.0

    def log_interval(self, cfg):
        return cfg.LOG_INTERVAL_ACTIVE if self.state == "active" else cfg.LOG_INTERVAL_IDLE

    def request_log(self):
        self._last_log_mono = 0.0


def _is_active(s, cfg):
    if (s.get("manual_status") == 1 or s.get("timer_status") == 1
            or s.get("profile_status") in (1, 2, 3) or (s.get("power") or 0) > 0):
        return True
    thr = cfg.IDLE_PV_THRESHOLD
    return thr is not None and s.get("pv") is not None and s["pv"] > thr


def profile_progress(s):
    """Add percentages and estimated end times to the controller's own profile timing (seconds).
    Running: ends at now + remaining. Delayed: after the start delay. Held: no end time (the clock is stopped)."""
    from datetime import timedelta
    tm = s.get("timing")
    if not tm:
        return None
    tm = dict(tm)
    status = int(s.get("profile_status") or 0)
    ts = s["ts"]
    pe, pr = tm.get("profile_elapsed") or 0, tm.get("profile_remaining") or 0
    se, sr = tm.get("segment_elapsed") or 0, tm.get("segment_remaining") or 0
    tm["progress"] = round(100.0 * pe / (pe + pr), 1) if pe + pr > 0 else None
    tm["segment_progress"] = round(100.0 * se / (se + sr), 1) if se + sr > 0 else None
    tm["eta"] = tm["segment_eta"] = None
    if status == 1:
        tm["eta"] = ts + timedelta(seconds=pr)
        tm["segment_eta"] = ts + timedelta(seconds=sr)
    elif status == 3:
        tm["eta"] = ts + timedelta(seconds=(tm.get("start_delay") or 0) + pr)
    tm["held"] = status == 2
    tm["delayed"] = status == 3
    tm["capped"] = max(pe, pr) >= 65535          # 16-bit seconds: profiles over ~18 h saturate
    return tm


class Oven:
    """Everything belonging to one oven. Also looks like the old single-oven `svc` to the
    profile service (controller / db / cfg / poller.latest)."""

    def __init__(self, svc, spec, bus):
        from .controller import make_controller
        from .events import ProcessEventDetector
        from .profiles import ProfileService
        from .runs import RunTracker
        self.svc = svc
        self.id = spec["id"]
        self.name, self.address, self.enabled = spec["name"], spec["address"], spec["enabled"]
        self.ctl = make_controller(svc.cfg, self.address, bus)
        self.db = OvenDB(svc, self.id)
        self.mon = OvenMonitor(self)
        self.detector = ProcessEventDetector()
        self.runs = RunTracker(self.db, svc.cfg, self.id)
        self.profiles = ProfileService(self)
        from .params import ParamService
        self.params = ParamService(self)

    # ---- the interface ProfileService expects ----
    @property
    def controller(self):
        return self.ctl

    @property
    def cfg(self):
        return self.svc.cfg

    @property
    def poller(self):
        return self.mon

    def spec(self):
        return {"id": self.id, "name": self.name, "address": self.address, "enabled": self.enabled}

    def replace_controller(self, ctl):
        try:
            self.ctl.close()
        except Exception:
            pass
        self.ctl = ctl
        self.mon.reset()
        self.detector.reset()

    # ---- polling ----
    def poll(self, poller):
        """Read this oven once. Returns True on success."""
        from datetime import datetime, timezone
        from .controller import ControllerError
        try:
            if not self.ctl.info:
                self.ctl.read_info()
            snap = self.ctl.snapshot()
        except Exception as e:
            if not isinstance(e, ControllerError):
                log.exception("poll of %s failed", self.name)
            self._on_comm_error(e)
            return False
        snap["ts"] = datetime.now(timezone.utc)
        self._on_snapshot(snap, poller)
        return True

    def _on_snapshot(self, s, poller):
        cfg, mon = self.svc.cfg, self.mon
        now = time.monotonic()
        if _is_active(s, cfg):
            mon._last_active_mono = now
        state = "active" if mon._last_active_mono and now - mon._last_active_mono < cfg.IDLE_HOLDOFF else "idle"
        mode = int(s.get("current_mode", 0))
        s["sp"] = s["working_sp"] if mode == 4 else s["manual_sp"]
        s["mode_label"] = R.CURRENT_MODE.get(mode, str(mode))
        s["profile_status_label"] = R.PROFILE_STATUS.get(int(s.get("profile_status", 0)), "?")
        s["segment_type_label"] = R.SEGMENT_TYPE.get(int(s.get("segment_type", 0)), "?")
        s["hl_tripped"] = bool(int(s.get("hl_status", 0)) & 0x4)
        s["sensor_break"] = bool(s.get("sensor_break"))
        s["state"] = state
        s["oven_id"] = self.id
        s["timing"] = profile_progress(s)
        s["event_bits"] = self._event_bits(s)
        try:
            for action, detail, severity in self.detector.check(s):
                self._event("controller", action, detail, ok=severity == "info", severity=severity)
                log.log(logging.WARNING if severity != "info" else logging.INFO, "%s: event %s %s", self.name, action, detail)
        except Exception:
            log.exception("event detection failed")
        try:
            s["run_id"] = self.runs.update(s)
        except Exception:
            log.exception("run tracking failed")
            s["run_id"] = None
        sig = (mode, s.get("manual_status"), s.get("timer_status"), s.get("profile_status"),
               s.get("active_segment"), s.get("relay_bits"), s.get("alarm_bits"), s["hl_tripped"],
               s["sensor_break"], state, s["run_id"])
        changed = sig != mon._prev_sig
        mon._prev_sig = sig
        with mon.lock:
            if not mon.comm_ok:
                log.info("%s: communication OK", self.name)
                if mon.comm_error:
                    self._event("system", "comm_restored", {})
            mon.latest, mon.comm_ok, mon.comm_error, mon.fails = s, True, None, 0
            mon.last_ok_ts = s["ts"]
            mon.state = state
        db = self.svc.db
        if not db.connected:
            return
        if changed or now - mon._last_log_mono >= mon.log_interval(cfg):
            try:
                db.insert_telemetry(s)
                mon._last_log_mono = now
                self.runs.finish_stats()
                with mon.lock:
                    mon.samples_logged += 1
                poller.set_db(True, None)
            except Exception as e:
                log.warning("DB insert failed: %s", e)
                poller.set_db(False, str(e))

    def _on_comm_error(self, e):
        mon = self.mon
        with mon.lock:
            first = mon.comm_ok or mon.comm_error is None
            mon.comm_ok, mon.comm_error = False, str(e)
            mon.fails += 1
        if first:
            log.warning("%s: communication lost: %s", self.name, e)
            self._event("system", "comm_lost", {"error": str(e)}, ok=False)
        try:
            self.ctl.close()
        except Exception:
            pass

    def _event_bits(self, s):
        """Events 1-5 the running profile has on in its active segment (from the stored profile;
        the controller has no register for them). None outside profile mode or if not yet known."""
        if int(s.get("current_mode") or 0) != 4 or s.get("profile_status") not in (1, 2, 3):
            self._ev_fetch = None
            return None
        n, seg = s.get("selected_profile"), int(s.get("active_segment") or 0)
        prof = self.profiles.known.get(n)
        if prof is None:
            # read it once in the background (the profile map needs it too); never in the poll loop itself
            if getattr(self, "_ev_fetch", None) != n:
                self._ev_fetch = n
                threading.Thread(target=self._fetch_profile, args=(n,), daemon=True).start()
            return None
        segs = prof.get("segments") or []
        return int(segs[seg - 1].get("events") or 0) if 1 <= seg <= len(segs) else None

    def _fetch_profile(self, n):
        try:
            self.profiles.plan_source(n)
        except Exception as e:
            log.info("%s: profile %s not readable for event logging: %s", self.name, n, e)

    def _event(self, *a, **kw):
        try:
            self.db.log_event(*a, **kw)
        except Exception:
            pass


class OvenSet:
    """Ordered collection of Oven objects, rebuilt in place when the oven list changes."""

    def __init__(self, svc):
        self.svc = svc
        self.by_id = {}
        self.order = []

    def build(self, specs, bus, force=False):
        """Create/keep/remove ovens to match specs. An oven whose address is unchanged keeps its
        live state; a changed address (or force, after a bus change) gets a new controller."""
        old = self.by_id
        new = {}
        for sp in specs:
            o = old.get(sp["id"])
            if o is None:
                o = Oven(self.svc, sp, bus)
            else:
                if force or o.address != sp["address"]:
                    from .controller import make_controller
                    o.address = sp["address"]
                    o.replace_controller(make_controller(self.svc.cfg, o.address, bus))
                o.name, o.enabled = sp["name"], sp["enabled"]
            new[o.id] = o
        self.by_id = new
        self.order = [sp["id"] for sp in specs]

    def all(self):
        return [self.by_id[i] for i in self.order]

    def enabled(self):
        return [o for o in self.all() if o.enabled]

    def get(self, oid):
        return self.by_id.get(int(oid))

    def default(self):
        en = self.enabled()
        return en[0] if en else self.all()[0]

    def names(self):
        return {o.id: o.name for o in self.all()}


class OvenNotFound(LookupError):
    pass


def request_oven(svc, required_enabled=False):
    """The oven a request is about: ?oven=<id>, or "oven" in a JSON body. Default: oven 1
    (or the first oven if 1 was removed), so 2.x API clients keep working unchanged."""
    from flask import request
    raw = request.args.get("oven")
    if raw is None and request.is_json:
        body = request.get_json(silent=True)
        if isinstance(body, dict):
            raw = body.get("oven")
    if raw in (None, ""):
        o = svc.ovens.get(1) or svc.ovens.default()
    else:
        try:
            o = svc.ovens.get(int(raw))
        except (TypeError, ValueError):
            o = None
        if o is None:
            raise OvenNotFound(f"no oven with id {raw}")
    if required_enabled and not o.enabled:
        raise OvenNotFound(f"{o.name} is disabled in Settings > Ovens")
    return o


def oven_filter(svc):
    """For lists (runs, events): ?oven=<id> or ?oven=all / absent -> None (all ovens)."""
    from flask import request
    raw = request.args.get("oven")
    if raw in (None, "", "all"):
        return None
    try:
        oid = int(raw)
    except ValueError:
        raise OvenNotFound(f"no oven with id {raw}")
    return oid


def slug(name):
    return re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-").lower() or "oven"
