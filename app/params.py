"""Protocol 3 configuration parameters: back up, compare and restore.

Catalog from E-106 V2 (2012), chapter 2 (R/W parameters). Order matters: a restore writes in
catalog order, so the input configuration (which can reset dependent values on the controller)
goes first and alarm / output settings after it.

kinds:  enum  - integer with named values
        int   - unsigned integer (seconds, counts)
        dp1   - signed, 1 decimal (register + 0x4000, value x 10)
        udp1  - unsigned, 1 decimal (for 0.0-5999 ranges that do not fit signed x10)
Not included: the clock, contact text, lock codes, runtime commands (mode/relay/setpoint),
and nothing is restored to the communication settings (address/baud/parity) - restoring those
would cut the controller off the bus. They are saved for reference.
"""
import logging
import threading
from datetime import datetime, timezone

import psycopg2.extras

from .registers import Reg

log = logging.getLogger(__name__)
FORMAT = "protocol3-parameters"
KEEP_BACKUPS = 100

INPUT_RANGES = {0: "B TC", 2: "C TC", 4: "D TC", 6: "E TC", 8: "J TC", 10: "K TC", 12: "L TC", 14: "N TC",
                16: "R TC", 18: "S TC", 20: "T TC", 22: "P24", 24: "Pt100", 26: "NI120", 28: "0-20 mA",
                29: "4-20 mA", 30: "0-50 mV", 31: "10-50 mV", 32: "0-5 V", 33: "1-5 V", 34: "0-10 V", 35: "2-10 V"}
HL_RANGES = {0: "B TC", 2: "C TC", 4: "D TC", 6: "J TC", 10: "K TC", 14: "L TC", 18: "N TC", 20: "R TC",
             22: "S TC", 24: "T TC", 28: "P24", 30: "Pt100 RTD", 34: "0-20 mA", 35: "4-20 mA", 36: "0-50 mV",
             37: "10-50 mV", 38: "0-5 V", 39: "1-5 V", 40: "0-10 V", 41: "2-10 V"}
UNITS = {0: "None", 1: "°C", 2: "°F"}
DECIMALS = {0: "1234", 1: "123.4", 2: "12.34", 3: "1.234"}
CAL = {0: "No user calibration", 1: "Single point", 2: "Two point"}
ONOFF = {0: "Disabled", 1: "Enabled"}
RELAY_USE = {0: "None", 1: "Alarm 1", 2: "Alarm 2", 3: "Alarm 3", 4: "Alarm 4", 5: "Alarm 5", 6: "Event 1",
             7: "Event 2", 8: "Event 3", 9: "Event 4", 10: "Event 5", 11: "Cycle complete", 12: "Profile running",
             13: "OR of alarms", 14: "Alarms and events"}
ALARM_SEL = {0: "A1 or A2", 1: "A1 or A2 or A3", 2: "A1 … A4", 3: "A1 … A5"}
EVENT_SEL = {0: "Alarm 1 or Event 1", 1: "Alarm 2 or Event 2", 2: "Alarm 3 or Event 3", 3: "Alarm 4 or Event 4",
             4: "Alarm 5 or Event 5"}
ALARM_TYPE = {0: "High", 1: "Low", 2: "Deviation", 3: "Band", 4: "Loop", 5: "Sensor break"}

GROUPS = [("input", "Process input"), ("hl_input", "High-limit input"), ("setpoint", "Setpoint limits"),
          ("control", "Control (PID)"), ("alarms", "Alarms"), ("hl_alarm", "High-limit alarm"),
          ("outputs", "Outputs"), ("modes", "Manual / timer / profile"), ("logger", "Data recorder"),
          ("display", "Display"), ("comms", "Communication (saved, never restored)")]


def P(key, group, label, addr, kind="dp1", options=None, restore=True, hl=False, note=""):
    return {"key": key, "group": group, "label": label, "addr": addr, "kind": kind, "options": options,
            "restore": restore, "hl": hl, "note": note}


CATALOG = [
    P("in_range", "input", "Input type", 1024, "enum", INPUT_RANGES, note="Changing it can reset dependent values"),
    P("in_units", "input", "Engineering units", 1025, "enum", UNITS),
    P("in_decimals", "input", "Decimal places", 1026, "enum", DECIMALS),
    P("in_min", "input", "Range minimum", 1027),
    P("in_max", "input", "Range maximum", 1028),
    P("in_offset", "input", "PV offset", 1029),
    P("in_filter", "input", "Filter time constant (s)", 1030),
    P("in_cjc", "input", "CJC", 1035, "enum", {0: "Enabled", 1: "Disabled"}),
    P("in_cal", "input", "User calibration", 1085, "enum", CAL),
    P("in_cal_lo_pt", "input", "Calibration low point", 1086),
    P("in_cal_lo_off", "input", "Calibration low offset", 1087),
    P("in_cal_hi_pt", "input", "Calibration high point", 1088),
    P("in_cal_hi_off", "input", "Calibration high offset", 1089),

    P("hl_range", "hl_input", "High-limit input type", 9000, "enum", HL_RANGES, hl=True),
    P("hl_units", "hl_input", "High-limit units", 9001, "enum", UNITS, hl=True),
    P("hl_decimals", "hl_input", "High-limit decimal places", 9002, "enum", DECIMALS, hl=True),
    P("hl_min", "hl_input", "High-limit range minimum", 9003, hl=True),
    P("hl_max", "hl_input", "High-limit range maximum", 9004, hl=True),
    P("hl_cal", "hl_input", "High-limit user calibration", 9008, "enum", CAL, hl=True),
    P("hl_offset", "hl_input", "High-limit PV offset", 9009, hl=True),
    P("hl_cal_lo_off", "hl_input", "High-limit calibration low offset", 9010, hl=True),
    P("hl_cal_lo_pt", "hl_input", "High-limit calibration low point", 9011, hl=True),
    P("hl_cal_hi_off", "hl_input", "High-limit calibration high offset", 9012, hl=True),
    P("hl_cal_hi_pt", "hl_input", "High-limit calibration high point", 9013, hl=True),

    P("sp_min", "setpoint", "Setpoint minimum", 3944),
    P("sp_max", "setpoint", "Setpoint maximum", 3945),

    P("cycle_time", "control", "Cycle time (s)", 4301),
    P("ctrl_type", "control", "Control type", 4310, "enum", {0: "Single (heat)", 1: "Dual (heat/cool)"}),
    P("ctrl_action", "control", "Control action", 4311, "enum", {0: "Direct", 1: "Reverse"}),
    P("pb1", "control", "Proportional band", 4312),
    P("pb2", "control", "Cool proportional band", 4313),
    P("integral", "control", "Integral / reset", 4314, "udp1"),
    P("derivative", "control", "Derivative / rate", 4315, "udp1"),
    P("bias", "control", "Bias (%)", 4316),
    P("overlap", "control", "Overlap / deadband", 4317),
    P("onoff_diff", "control", "On/off differential", 4320),
    P("heat_hi", "control", "Heat power upper limit (%)", 4321),
    P("heat_lo", "control", "Heat power lower limit (%)", 4322),
    P("cool_hi", "control", "Cool power upper limit (%)", 4323),
    P("cool_lo", "control", "Cool power lower limit (%)", 4324),
    P("pretune", "control", "Pre-tune", 4325, "enum", ONOFF),
    P("selftune", "control", "Self-tune", 4326, "enum", ONOFF),
    P("loop_alarm_type", "control", "Loop alarm type", 4327, "enum", {1: "Time", 2: "Auto"}),
    P("loop_alarm_time", "control", "Loop alarm time", 4328, "int"),
    P("preset_power", "control", "Preset power (%)", 4335),
    P("auto_pretune", "control", "Auto pre-tune", 4336, "enum", ONOFF),
]
for _n, _base in enumerate((6144, 6160, 6176, 6192, 6208), 1):
    CATALOG += [
        P(f"a{_n}_type", "alarms", f"Alarm {_n} type", _base, "enum", ALARM_TYPE),
        P(f"a{_n}_value", "alarms", f"Alarm {_n} value", _base + 1),
        P(f"a{_n}_hyst", "alarms", f"Alarm {_n} hysteresis", _base + 2),
        P(f"a{_n}_inhibit", "alarms", f"Alarm {_n} inhibit", _base + 3, "enum", ONOFF),
        P(f"a{_n}_rate_min", "alarms", f"Alarm {_n} rate minimum time", _base + 6, "int"),
    ]
CATALOG += [
    P("hl_alarm", "hl_alarm", "High-limit alarm value", 9022, hl=True),
    P("hl_hyst", "hl_alarm", "High-limit hysteresis", 9023, hl=True),
]
for _n, (_u, _a, _e) in enumerate(((2146, 2148, 2150), (2176, 2178, 2180), (2186, 2188, 2190),
                                  (2205, 2207, 2209), (2216, 2218, 2220)), 1):
    CATALOG += [
        P(f"r{_n}_use", "outputs", f"Relay {_n} usage", _u, "enum", RELAY_USE),
        P(f"r{_n}_alarms", "outputs", f"Relay {_n} alarm selection", _a, "enum", ALARM_SEL),
        P(f"r{_n}_event", "outputs", f"Relay {_n} event/alarm selection", _e, "enum", EVENT_SEL),
    ]
CATALOG += [
    P("lin_use", "outputs", "Linear output usage", 2144, "enum",
      {0: "None", 1: "Retransmit PV", 2: "Retransmit SP", 3: "Heat power", 4: "Cool power"}),
    P("lin_range", "outputs", "Linear output range", 2223, "enum",
      {0: "0-5 V", 1: "0-10 V", 2: "2-10 V", 3: "0-20 mA", 4: "4-20 mA"}),
    P("retx_min", "outputs", "Retransmit minimum", 2152),
    P("retx_max", "outputs", "Retransmit maximum", 2153),

    P("man_recovery", "modes", "Manual mode power-fail recovery", 8278, "enum", {0: "Control off", 1: "Recover to mode"}),
    P("man_recovery_t", "modes", "Manual mode recovery time (s)", 8279, "int"),
    P("tmr_recovery", "modes", "Timer power-fail recovery", 8275, "enum",
      {0: "Control off", 1: "Restart timer", 2: "Continue timer"}),
    P("tmr_recovery_t", "modes", "Timer recovery time (s)", 8276, "int"),
    P("tmr_hold", "modes", "Timer auto-hold value", 8272),
    P("tmr_time", "modes", "Timer time (s)", 8270, "int"),
    P("di_profile_sel", "modes", "Profile selection by digital input", 8273, "enum",
      {0: "Keypad / comms", 1: "Digital inputs"}),

    P("log_interval", "logger", "Log interval", 7550, "enum",
      {0: "1 s", 1: "2 s", 2: "5 s", 3: "10 s", 4: "15 s", 5: "30 s", 6: "1 min", 7: "2 min", 8: "5 min",
       9: "10 min", 10: "15 min", 11: "30 min", 12: "60 min"}),
    P("log_mode", "logger", "Log mode", 7551, "enum", {0: "Until memory full", 1: "Continuous (FIFO)"}),

    P("led1", "display", "LED 1 label", 7660, "int"),
    P("led2", "display", "LED 2 label", 7661, "int"),
    P("led3", "display", "LED 3 label", 7662, "int"),
    P("led4", "display", "LED 4 label", 7663, "int"),
    P("backlight", "display", "Backlight colour", 7668, "enum",
      {0: "Green, red on alarm", 1: "Red, green on alarm", 2: "Green", 3: "Red"}),
    P("language", "display", "Language", 7675, "enum", {0: "Downloaded", 1: "English"}),
    P("contrast", "display", "LCD contrast", 7676, "int"),
    P("invert", "display", "Invert LCD", 7677, "enum", {0: "Normal", 1: "Inverted"}),

    P("comm_address", "comms", "Modbus address", 413, "int", restore=False),
    P("comm_baud", "comms", "Baud rate (code)", 414, "int", restore=False),
    P("comm_parity", "comms", "Parity (code)", 415, "int", restore=False),
]
BY_KEY = {p["key"]: p for p in CATALOG}
assert len(BY_KEY) == len(CATALOG)


class ParamError(ValueError):
    pass


def reg_for(p):
    dp1 = p["kind"] in ("dp1", "udp1")
    r = Reg(p["addr"], dp1=dp1, writable=True)
    if p["kind"] == "udp1":
        r.signed = False
    return r


def text(p, v):
    if v is None:
        return "–"
    if p["kind"] == "enum":
        return p["options"].get(int(v), f"? ({int(v)})")
    if p["kind"] in ("dp1", "udp1"):
        return f"{v:g}"
    return str(int(v))


def same(p, a, b):
    if a is None or b is None:
        return a is b
    if p["kind"] in ("dp1", "udp1"):
        return abs(float(a) - float(b)) < 0.05
    return int(a) == int(b)


def catalog_json():
    return {"groups": [{"id": g, "title": t} for g, t in GROUPS],
            "params": [{k: p[k] for k in ("key", "group", "label", "addr", "kind", "restore", "hl", "note")}
                       | {"options": {str(k): v for k, v in (p["options"] or {}).items()}} for p in CATALOG]}


SCHEMA = """
CREATE TABLE IF NOT EXISTS param_backups (
    id        bigserial PRIMARY KEY,
    oven_id   smallint NOT NULL DEFAULT 1,
    ts        timestamptz NOT NULL DEFAULT now(),
    source    text,
    reason    text,
    label     text,
    info      jsonb,
    params    jsonb NOT NULL,
    errors    jsonb
);
CREATE INDEX IF NOT EXISTS param_backups_oven_idx ON param_backups (oven_id, id DESC);
"""


class ParamService:
    """Per-oven: read every catalog parameter, store backups, compare, restore."""

    def __init__(self, oven):
        self.oven = oven
        self.lock = threading.Lock()          # one read/restore of this oven's parameters at a time

    @property
    def db(self):
        return self.oven.svc.db

    def running(self):
        d = self.oven.mon.latest or {}
        return bool(d.get("manual_status") == 1 or d.get("timer_status") == 1
                    or d.get("profile_status") in (1, 2, 3))

    def read_all(self):
        """{key: value} plus {key: error} for parameters this controller refuses."""
        values, errors = {}, {}
        if not self.lock.acquire(timeout=30):
            raise ParamError("another parameter read or restore is in progress")
        try:
            ctl = self.oven.ctl
            for p in CATALOG:
                r = reg_for(p)
                try:
                    values[p["key"]] = ctl.read(r)
                except Exception as e:
                    values[p["key"]] = None
                    errors[p["key"]] = str(e)[:200]
            if len(errors) == len(CATALOG):
                raise ParamError(f"{self.oven.name} did not answer: {next(iter(errors.values()))}")
            return values, errors
        finally:
            self.lock.release()

    # ---- backups ----
    def backup(self, actor, reason="manual", label=None):
        values, errors = self.read_all()
        info = dict(self.oven.ctl.info or {})
        with self.db._conn() as conn, conn.cursor() as cur:
            cur.execute("INSERT INTO param_backups (oven_id, source, reason, label, info, params, errors) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id, ts",
                        (self.oven.id, actor, reason, label, psycopg2.extras.Json(info, dumps=_dumps),
                         psycopg2.extras.Json(values), psycopg2.extras.Json(errors)))
            bid, ts = cur.fetchone()
            cur.execute("DELETE FROM param_backups WHERE oven_id = %s AND id <= (SELECT id FROM param_backups "
                        "WHERE oven_id = %s ORDER BY id DESC OFFSET %s LIMIT 1)", (self.oven.id, self.oven.id, KEEP_BACKUPS))
        self.oven.db.log_event(actor, "params_backup", {"backup": bid, "reason": reason, "label": label,
                                                        "params": len(values) - len(errors), "unreadable": len(errors)})
        return {"id": bid, "ts": ts, "values": values, "errors": errors}

    def list_backups(self, limit=100):
        with self.db._conn() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT id, oven_id, ts, source, reason, label, "
                        "(SELECT count(*) FROM jsonb_each(params) WHERE value <> 'null'::jsonb) AS count "
                        "FROM param_backups WHERE oven_id = %s ORDER BY id DESC LIMIT %s", (self.oven.id, limit))
            return cur.fetchall()

    def get_backup(self, bid):
        with self.db._conn() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT * FROM param_backups WHERE id = %s", (bid,))
            return cur.fetchone()

    def delete_backup(self, bid, actor):
        with self.db._conn() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM param_backups WHERE id = %s RETURNING id", (bid,))
            ok = cur.fetchone() is not None
        if ok:
            self.oven.db.log_event(actor, "params_backup_deleted", {"backup": bid})
        return ok

    # ---- compare / restore ----
    def compare(self, saved):
        """Rows for every catalog parameter present in `saved` ({key: value})."""
        live, errors = self.read_all()
        rows = []
        for p in CATALOG:
            if p["key"] not in saved:
                continue
            b, c = saved[p["key"]], live.get(p["key"])
            rows.append({"key": p["key"], "group": p["group"], "label": p["label"],
                         "saved": b, "saved_text": text(p, b), "current": c, "current_text": text(p, c),
                         "differs": not same(p, b, c), "restorable": self.restorable(p) and b is not None,
                         "locked_reason": self.locked_reason(p), "error": errors.get(p["key"])})
        return rows

    def locked_reason(self, p):
        cfg = self.oven.svc.cfg
        if not p["restore"]:
            return "never restored (would change how the controller talks on the bus)"
        if p["hl"] and not cfg.ALLOW_HIGH_LIMIT_WRITE:
            return "high-limit safety setting: needs ALLOW_HIGH_LIMIT_WRITE=true in .env"
        return None

    def restorable(self, p):
        return self.locked_reason(p) is None

    def restore(self, saved, keys, actor, source_note=""):
        cfg = self.oven.svc.cfg
        if not cfg.PARAM_WRITE_ENABLED:
            raise ParamError("parameter restore is off: Settings > Control & safety > Parameter restore")
        if self.running():
            raise ParamError(f"{self.oven.name} is running a process - stop it before restoring parameters")
        keys = [k for k in keys if k in BY_KEY]
        bad = [k for k in keys if not self.restorable(BY_KEY[k])]
        if bad:
            raise ParamError("not restorable: " + ", ".join(BY_KEY[k]["label"] for k in bad))
        missing = [k for k in keys if saved.get(k) is None]
        if missing:
            raise ParamError("no saved value for: " + ", ".join(BY_KEY[k]["label"] for k in missing))
        if not keys:
            raise ParamError("nothing selected")
        before = self.backup(actor, "before restore")          # undo point
        results = []
        if not self.lock.acquire(timeout=30):
            raise ParamError("another parameter read or restore is in progress")
        try:
            ctl = self.oven.ctl
            for p in CATALOG:                                  # catalog order: input config first
                if p["key"] not in keys:
                    continue
                value = saved[p["key"]]
                try:
                    if p["kind"] == "enum" and int(value) not in p["options"]:
                        raise ParamError(f"unknown value {value}")
                    got = ctl.write(reg_for(p), value, verify=True)
                    results.append({"key": p["key"], "label": p["label"], "ok": True, "value": text(p, got)})
                except Exception as e:
                    results.append({"key": p["key"], "label": p["label"], "ok": False, "error": str(e)[:200]})
        finally:
            self.lock.release()
        ok = sum(r["ok"] for r in results)
        self.oven.db.log_event(actor, "params_restored", {"written": ok, "failed": len(results) - ok,
                                                          "undo_backup": before["id"], "from": source_note,
                                                          "failed_keys": [r["key"] for r in results if not r["ok"]]},
                               ok=ok == len(results))
        try:
            self.oven.ctl.info = {}                            # SP limits / units may have changed
        except Exception:
            pass
        return {"results": results, "written": ok, "failed": len(results) - ok, "undo_backup": before["id"]}


def _dumps(o):
    import json
    return json.dumps(o, default=str)


def export_document(values, info, oven_name, version, note=None):
    return {"format": FORMAT, "version": 1, "app_version": version, "oven": oven_name,
            "created": datetime.now(timezone.utc).isoformat(), "note": note, "controller": info,
            "params": {k: values.get(k) for k in BY_KEY if k in values}}


def parse_document(doc):
    if not isinstance(doc, dict) or doc.get("format") != FORMAT or not isinstance(doc.get("params"), dict):
        raise ParamError("not a Protocol 3 parameter backup file")
    out = {}
    for k, v in doc["params"].items():
        if k in BY_KEY and v is not None:
            try:
                out[k] = float(v) if BY_KEY[k]["kind"] in ("dp1", "udp1") else int(v)
            except (TypeError, ValueError):
                raise ParamError(f"bad value for {k}: {v!r}")
    if not out:
        raise ParamError("the file has no known parameters")
    return out
