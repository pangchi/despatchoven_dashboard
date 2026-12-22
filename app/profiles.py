"""Profile editor service: read, validate, write (with backup + read-back), delete, copy, backups.

JSON shape of a profile (used by the API, the editor and backup files):
  {"number": 3, "name": "CURE150",
   "start_signal": 0, "start_time": 0, "start_day": 11, "starting_sp": 1,
   "recovery": 0, "recovery_time": 0, "abort": 0, "cycles": 1,
   "segments": [{"type": "ramp_rate", "a": 120, "b": 150, "hold_type": 0, "hold_value": 0, "events": 1}, ...]}
Loop targets ("b" of a loop) are 1-based segment positions within the profile in this JSON;
they are converted to the controller's numbering when written.
"""
import json
import logging
import math
import re
import threading
from datetime import datetime, timezone

import psycopg2.extras

from . import profile_proto as P

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS profile_backups (
    id        bigserial PRIMARY KEY,
    ts        timestamptz NOT NULL DEFAULT now(),
    source    text NOT NULL,
    reason    text NOT NULL,           -- before_save | before_delete | manual | ...
    numbers   integer[] NOT NULL,
    profiles  jsonb NOT NULL
);
CREATE INDEX IF NOT EXISTS profile_backups_ts_idx ON profile_backups (ts DESC);
ALTER TABLE profile_backups ADD COLUMN IF NOT EXISTS oven_id smallint NOT NULL DEFAULT 1;   -- 3.0
"""
KEEP_BACKUPS = 500
NAME_RE = re.compile(r"^[A-Za-z0-9 ._+\-]{1,8}$")
MAX_TIME_S = 99 * 3600 + 59 * 60 + 59          # 99:59:59
HEADER_KEYS = ("name", "start_signal", "start_time", "start_day", "starting_sp", "recovery", "recovery_time",
               "abort", "cycles")
SEG_KEYS = ("type", "a", "b", "hold_type", "hold_value", "events")


class ProfileBusy(Exception):
    pass


class ValidationFailed(Exception):
    def __init__(self, problems):
        super().__init__("; ".join(problems))
        self.problems = problems


# ---------------------------------------------------------------- validation
def normalise(p):
    """Coerce a profile dict from JSON into clean types (raises ValueError on garbage)."""
    out = {"name": str(p.get("name", "")).strip()}
    for k in ("start_signal", "start_day", "starting_sp", "recovery", "abort", "cycles"):
        out[k] = int(p.get(k, {"starting_sp": 1, "cycles": 1}.get(k, 0)))
    for k in ("start_time", "recovery_time"):
        out[k] = float(p.get(k, 0) or 0)
    # A real Protocol 3 checks the start day even when the profile starts straight away and refuses 0
    # (0xF004 "start day invalid"). Days are 1-11; when the day is not used, send 11 (all week).
    if not 1 <= out["start_day"] <= 11 and out["start_signal"] != 2:
        out["start_day"] = 11
    segs = p.get("segments")
    if not isinstance(segs, list):
        raise ValueError("segments must be a list")
    out["segments"] = []
    for s in segs:
        t = s.get("type")
        if t not in P.SEG_CODE:
            raise ValueError(f"unknown segment type {t!r}")
        out["segments"].append({"type": t, "a": float(s.get("a", 0) or 0), "b": float(s.get("b", 0) or 0),
                                "hold_type": int(s.get("hold_type", 0) or 0),
                                "hold_value": float(s.get("hold_value", 0) or 0),
                                "events": int(s.get("events", 0) or 0)})
    for v in [out["start_time"], out["recovery_time"]] + [x for s in out["segments"] for x in (s["a"], s["b"], s["hold_value"])]:
        if not math.isfinite(v):
            raise ValueError("numbers must be finite")
    return out


def validate(p, number, sp_min=None, sp_max=None, existing_numbers=(), free_segments=None):
    """Return a list of problems ('' list = valid). p must be normalise()d."""
    e = []
    if not NAME_RE.match(p["name"]):
        e.append("Name: 1-8 characters, letters, digits, space . _ + - only")
    if not 0 <= number < P.MAX_PROFILES:
        e.append(f"Profile number must be 0-{P.MAX_PROFILES - 1}")
    if p["start_signal"] not in P.START_SIGNALS:
        e.append("Start: unknown start trigger")
    if p["start_signal"] == 1 and not 0 < p["start_time"] <= MAX_TIME_S:
        e.append("Start: delay must be between 0:00:01 and 99:59:59")
    if p["start_signal"] == 2:
        if not 0 <= p["start_time"] < 86400:
            e.append("Start: time of day must be 00:00-23:59")
        if not 1 <= p["start_day"] <= 11:
            e.append("Start: choose the day(s)")
    if p["recovery"] not in P.RECOVERY:
        e.append("Power-fail recovery: unknown option")
    if p["recovery"] == 4 and not 0 <= p["recovery_time"] <= MAX_TIME_S:
        e.append("Power-fail recovery: time must be up to 99:59:59")
    if p["abort"] not in P.ABORT:
        e.append("Abort action: unknown option")
    if not 1 <= p["cycles"] <= P.INFINITE_CYCLES:
        e.append("Cycles: 1-9999 or infinite")

    segs = p["segments"]
    if not segs:
        e.append("Add at least an End segment")
        return e
    if segs[-1]["type"] not in P.END_TYPES:
        e.append("The last segment must be End or Repeat-then-End")
    if free_segments is not None and len(segs) > free_segments:
        e.append(f"Not enough segment memory: {len(segs)} needed, {free_segments} available")
    loops = []

    def sp_ok(v):
        return (sp_min is None or v >= sp_min - 1e-6) and (sp_max is None or v <= sp_max + 1e-6)

    for i, s in enumerate(segs, 1):
        t, a, b = s["type"], s["a"], s["b"]
        where = f"Segment {i} ({t.replace('_', ' ')})"
        if t in P.END_TYPES and i != len(segs):
            e.append(f"{where}: an end segment must be the last one")
        if t in ("ramp_time", "ramp_rate", "step") and not sp_ok(b):
            e.append(f"{where}: target setpoint {b:g} is outside the limits {sp_min:g}-{sp_max:g}")
        if t in ("ramp_time", "dwell") and not 1 <= a <= MAX_TIME_S:
            e.append(f"{where}: time must be 0:00:01 to 99:59:59")
        if t == "ramp_rate" and not 0.001 <= a <= 9999.9:
            e.append(f"{where}: ramp rate must be 0.001-9999.9 units/hour")
        if t == "hold":
            if a not in (0, 1):
                e.append(f"{where}: release by operator or at a time of day")
            if a == 1 and not 0 <= b < 86400:
                e.append(f"{where}: time of day must be 00:00-23:59")
        if t == "loop":
            if not (a == int(a) and 1 <= a <= 9999):
                e.append(f"{where}: repeat count must be 1-9999")
            if not (b == int(b) and 1 <= b < i):
                e.append(f"{where}: loop back to an earlier segment (1-{i - 1})")
            else:
                loops.append((int(b), i))
        if t == "join":
            if not (b == int(b) and 0 <= b < P.MAX_PROFILES):
                e.append(f"{where}: choose a profile to join")
            elif int(b) == number:
                e.append(f"{where}: a profile cannot join itself")
            elif existing_numbers is not None and int(b) not in existing_numbers:
                e.append(f"{where}: profile {int(b)} does not exist")
        if t in P.END_TYPES and a not in (0, 1, 2):
            e.append(f"{where}: choose what happens at the end")
        if t == "repeat_end" and not (b == int(b) and 1 <= b <= P.INFINITE_CYCLES):
            e.append(f"{where}: repeat the sequence 1-9999 times (or infinite)")
        if s["hold_type"] not in (0, 1, 2, 3):
            e.append(f"{where}: unknown auto-hold type")
        elif s["hold_type"] and t not in ("ramp_time", "ramp_rate", "dwell"):
            e.append(f"{where}: auto-hold only applies to ramp and dwell segments")
        elif s["hold_type"] and not s["hold_value"] > 0:
            e.append(f"{where}: auto-hold band must be greater than 0")
        if not 0 <= s["events"] <= 0x1F:
            e.append(f"{where}: events must be a combination of events 1-5")
    for j, (s1, e1) in enumerate(loops):            # loops must not cross each other
        for s2, e2 in loops[j + 1:]:
            if s1 < s2 <= e1 < e2 or s2 < s1 <= e2 < e1:
                e.append(f"Loops at segments {e1} and {e2} cross each other")
    return e


# Which segment fields mean something (E-106 2.9.5: the others are "Null" and the controller may store
# anything there - comparing them made a correct write look like a failed one).
SEG_FIELDS = {"ramp_time": ("a", "b"), "ramp_rate": ("a", "b"), "step": ("b",), "dwell": ("a",),
              "hold": ("a", "b"), "loop": ("a", "b"), "join": ("b",), "end": ("a",), "repeat_end": ("a", "b")}
AUTO_HOLD_TYPES = {"ramp_time", "ramp_rate", "step", "dwell"}
SEG_FIELD_NAME = {"a": "time/rate/count/action", "b": "target"}


def profile_diff(a, b, tol=0.05, ignore_events=False):
    """What differs between the profile written (a) and the one read back (b), as readable lines.
    Only fields the controller uses are compared; floats are stored as IEEE single precision."""
    def close(x, y):
        return abs(float(x) - float(y)) <= tol + 1e-6 * abs(float(y))
    out = []
    if a["name"] != b["name"]:
        out.append(f"name: wrote {a['name']!r}, read {b['name']!r}")
    keys = ["start_signal", "starting_sp", "recovery", "abort", "cycles"]
    if a["start_signal"] in (1, 2):
        keys.append("start_time")
    if a["start_signal"] == 2:
        keys.append("start_day")
    if a["recovery"] == 4:
        keys.append("recovery_time")
    for k in keys:
        if not close(a[k], b[k]):
            out.append(f"{k}: wrote {a[k]:g}, read {b[k]:g}")
    if len(a["segments"]) != len(b["segments"]):
        out.append(f"segments: wrote {len(a['segments'])}, read {len(b['segments'])}")
    for i, (s, t) in enumerate(zip(a["segments"], b["segments"]), 1):
        where = f"segment {i} ({s['type']})"
        if s["type"] != t["type"]:
            out.append(f"{where}: read back as {t['type']}")
            continue
        fields = SEG_FIELDS.get(s["type"], ("a", "b"))
        if s["type"] == "hold" and int(s["a"]) != 1:
            fields = ("a",)                      # wait for operator: no time
        for k in fields:
            if not close(s[k], t[k]):
                out.append(f"{where} {k}: wrote {s[k]:g}, read {t[k]:g}")
        if s["type"] in AUTO_HOLD_TYPES:
            if s["hold_type"] != t["hold_type"]:
                out.append(f"{where} auto-hold type: wrote {s['hold_type']}, read {t['hold_type']}")
            elif s["hold_type"] and not close(s["hold_value"], t["hold_value"]):
                out.append(f"{where} auto-hold value: wrote {s['hold_value']:g}, read {t['hold_value']:g}")
        if not ignore_events and s["events"] != t["events"]:
            out.append(f"{where} events: wrote {s['events']:05b}, read {t['events']:05b}")
    return out


def same_profile(a, b, tol=0.05, ignore_events=False):
    return not profile_diff(a, b, tol, ignore_events)


def _refusal(data, prefix=""):
    """Replies to RP/RS/PN never start with 0xF0 (a name character or a profile number does),
    so a leading 0xF0 (or 0xFFFF) is an error response instead of data."""
    if len(data) >= 2 and data[0] == 0xF0:
        raise P.ProfileError(f"{prefix}controller refused: {P.error_text(data[1])}", data[1])
    if data[:2] == b"\xFF\xFF":
        raise P.ProfileError(f"{prefix}command not recognised by the controller", 0xFF)


# ---------------------------------------------------------------- service
class ProfileService:
    def __init__(self, svc):
        self.svc = svc                           # the Oven: controller (may be swapped), db, cfg, poller (monitor)
        self.lock = threading.Lock()
        self._base = {}                          # id(controller) -> segment numbering base (0 or 1)
        self._rs_qty = {}                        # id(controller) -> RS read quantity that works (12 or 11)
        self.known = {}                          # number -> last profile read from / written to the controller

    # ---------- low level ----------
    @property
    def ctl(self):
        return self.svc.controller

    def _edit(self, msg, expect="ok", idempotent=False):
        read_qty, data = msg
        return P.parse_edit_response(self.ctl.fc23(read_qty, data, idempotent=idempotent), expect)

    def _read(self, msg):
        read_qty, data = msg
        return self.ctl.fc23(read_qty, data, idempotent=True)

    def _read_segment_raw(self, number, position):
        key = id(self.ctl)
        qty = self._rs_qty.get(key, 12)
        try:
            data = self._read(P.msg_read_segment(number, position, qty))
        except P.ModbusException:
            if qty == 12:
                self._rs_qty[key] = qty = 11
                data = self._read(P.msg_read_segment(number, position, qty))
            else:
                raise
        else:
            self._rs_qty.setdefault(key, qty)
        _refusal(data)
        return P.parse_segment(data)

    def segment_base(self, number):
        """Segment numbers start at 1 (E-106 2.9.5.4: "position 3 ... the segment number will be 3").
        A real Protocol 3 does not refuse segment 0 - it answers with segment 1 - so a successful read of
        segment 0 proves nothing. Only if segments 0 and 1 read back as different segments is numbering
        taken to start at 0. (Taking 0 on a 1-based controller showed every profile with its first
        segment twice, and saving wrote that phantom copy into the controller.)"""
        key = id(self.ctl)
        if key not in self._base:
            base = 1
            try:
                s0 = self._read_segment_raw(number, 0)
                try:
                    s1 = self._read_segment_raw(number, 1)
                    strip = lambda s: {k: s[k] for k in ("type", "a", "b", "hold_type", "hold_value", "events")}
                    if strip(s0) != strip(s1):
                        base = 0
                except P.ProfileError:
                    base = 0                     # 0 readable, 1 not: a 0-based controller, one-segment profile
            except P.ProfileError:
                base = 1
            self._base[key] = base
            log.info("profile segment numbering starts at %d", base)
        return self._base[key]

    # ---------- reading ----------
    def free_segments(self):
        return self._edit(P.msg_segments_remaining(), expect="count", idempotent=True)["value"]

    def directory(self):
        used = P.parse_memory_status(self._read(P.msg_memory_status()))
        out = []
        for n in used:
            try:
                name = P.name_from(self._read(P.msg_read_name(n)))
            except Exception as e:
                name = f"? ({e})"
            out.append({"number": n, "name": name})
        free, note = None, None
        try:
            free = self.free_segments()
        except P.ProfileError as e:
            # A Protocol 3 refuses "segments remaining" while a profile runs (0xF015); the list is still valid.
            note = ("segment memory can't be read while a profile is running" if self.running()
                    else f"segment memory unavailable: {e}")
            log.info("free segments: %s", e)
        return {"profiles": out, "free_segments": free, "free_note": note, "max_segments": P.MAX_SEGMENTS}

    def read(self, number):
        data = self._read(P.msg_read_header(number))
        _refusal(data, f"profile {number}: ")
        prof = {"number": number, **P.parse_header(data), "segments": []}
        base = self.segment_base(number)
        events_known = True
        for k in range(P.MAX_SEGMENTS):
            s = self._read_segment_raw(number, base + k)
            events_known &= s.pop("events_known")
            s.pop("profile", None); s.pop("position", None)
            if s["type"] == "loop":
                s["b"] = float(int(round(s["b"])) - base + 1)       # to 1-based position
            prof["segments"].append({k2: s[k2] for k2 in SEG_KEYS})
            if s["type"] in P.END_TYPES:
                break
        else:
            raise P.ProfileError(f"profile {number} has no end segment")
        prof["events_known"] = events_known
        self.known[number] = prof
        return prof

    def plan_source(self, number):
        """The profile for the dashboard's profile map. While it runs the profile cannot change, so a copy
        read earlier is used without asking the controller again. If the controller won't answer (busy at
        the start of a run, or refusing while running), fall back to the newest stored backup."""
        if self.running() and number in self.known:
            return {**self.known[number], "source": "controller"}
        try:
            return {**self.read(number), "source": "controller"}
        except Exception as e:
            err = str(e)
        try:
            with self.svc.db._conn() as conn, conn.cursor() as cur:
                cur.execute("SELECT b.id, b.ts, x FROM profile_backups b, jsonb_array_elements(b.profiles) x "
                            "WHERE b.oven_id = %s AND (x->>'number')::int = %s ORDER BY b.id DESC LIMIT 1",
                            (self.oven_id, number))
                row = cur.fetchone()
        except Exception:
            row = None
        if row:
            log.info("profile %s for the map: controller said %s - using backup #%s", number, err, row[0])
            if self.running():
                self.known[number] = row[2]       # good enough while it runs (it cannot be edited then)
            return {**row[2], "source": f"backup #{row[0]} of {row[1]:%Y-%m-%d %H:%M}", "read_error": err}
        raise P.ProfileError(f"profile {number}: {err} (and no stored backup of it yet)")

    def read_all(self):
        d = self.directory()
        return [self.read(p["number"]) for p in d["profiles"]]

    # ---------- checks ----------
    def running(self):
        s = self.svc.poller.latest or {}
        return int(s.get("current_mode") or 0) == 4 and s.get("profile_status") in (1, 2, 3)

    def _guard(self):
        if not self.svc.cfg.PROFILE_WRITE_ENABLED:
            raise ProfileBusy("profile writing is turned off (Settings → Control & safety → Profile writing)")
        if self.running():
            raise ProfileBusy("a profile is running, held or delayed - stop it before changing profiles")

    def limits(self):
        info = self.ctl.info or {}
        cfg = self.svc.cfg
        lo = [x for x in (info.get("sp_min"), cfg.SETPOINT_MIN) if x is not None]
        hi = [x for x in (info.get("sp_max"), cfg.SETPOINT_MAX) if x is not None]
        return (max(lo) if lo else None), (min(hi) if hi else None)

    # ---------- writing ----------
    def _write_new(self, number, p):
        """Header (WP) then every segment (WS) for a free profile number. Returns warnings."""
        warnings = []
        res = self._edit(P.msg_write_profile(number, p), expect="profile")
        if res["value"] is not None and res["value"] != number:
            raise P.ProfileError(f"controller created profile {res['value']} instead of {number}")
        for i, s in enumerate(p["segments"], 1):
            seg = dict(s)
            if seg["type"] == "loop":
                # numbering base must be known: probe on this profile, which now has earlier segments
                base = self.segment_base(number)
                seg["b"] = float(int(seg["b"]) - 1 + base)
            r = self._edit(P.msg_create_segment(number, seg))
            if r["clamped"]:
                warnings.append(f"segment {i}: setpoint was clamped by the controller")
        return warnings

    def save(self, number, profile, actor, reason="edit"):
        """Replace profile `number` with `profile`: back up, delete, write, read back and compare.
        If writing fails part-way the previous version is written back."""
        self._guard()
        p = normalise(profile)
        with self.lock, self.ctl.lock:
            d = self.directory()
            used = {x["number"] for x in d["profiles"]}
            old = self.read(number) if number in used else None
            if old is not None and not old.get("events_known", True):
                raise ProfileBusy("this controller does not report segment events, so an existing profile can't be "
                              "rewritten without losing them - edit it on the keypad, or save under a free number")
            free = (d["free_segments"] + (len(old["segments"]) if old else 0)
                    if d["free_segments"] is not None else None)
            lo, hi = self.limits()
            problems = validate(p, number, lo, hi, used | {number}, free)
            if problems:
                raise ValidationFailed(problems)
            backup_id = self.store_backup([old], actor, f"before_{reason}") if old else None
            try:
                if old is not None:
                    self._edit(P.msg_delete_profile(number))
                warnings = self._write_new(number, p)
            except Exception as e:
                restored = False
                if old is not None:
                    try:
                        try:
                            self._edit(P.msg_delete_profile(number))
                        except P.ProfileError:
                            pass
                        self._write_new(number, normalise(old))
                        restored = True
                    except Exception as e2:
                        log.error("restoring profile %s failed: %s", number, e2)
                self.svc.db.log_event(actor, "profile_save_failed", {"profile": number, "error": str(e),
                                      "restored_previous": restored, "backup": backup_id}, ok=False)
                raise P.ProfileError(f"{e}" + (" - the previous version was written back" if restored else
                                     (f" - backup #{backup_id} holds the previous version" if backup_id else "")))
            after = self.read(number)
            events_readable = after.get("events_known", True)
            diff = profile_diff(p, normalise(after), ignore_events=not events_readable)
            verified = not diff
            if diff:
                log.warning("profile %s read-back differs: %s", number, "; ".join(diff))
                warnings.append("read back differently: " + "; ".join(diff[:6]) + (" …" if len(diff) > 6 else ""))
            if not events_readable:
                warnings.append("this controller does not report segment events, so events were written but not checked")
                for s_new, s_read in zip(p["segments"], after["segments"]):
                    s_read["events"] = s_new["events"]      # show what was written
            self.svc.db.log_event(actor, "profile_saved", {"profile": number, "name": p["name"],
                                  "segments": len(p["segments"]), "verified": verified, "backup": backup_id,
                                  "reason": reason, "warnings": warnings or None,
                                  "differences": diff or None}, ok=verified)
            self.known[number] = after
            return {"profile": after, "verified": verified, "warnings": warnings, "backup": backup_id}

    def delete(self, number, actor):
        self.known.pop(number, None)
        self._guard()
        with self.lock, self.ctl.lock:
            old = self.read(number)
            backup_id = self.store_backup([old], actor, "before_delete")
            self._edit(P.msg_delete_profile(number))
            self.svc.db.log_event(actor, "profile_deleted", {"profile": number, "name": old["name"], "backup": backup_id})
            return {"deleted": number, "backup": backup_id}

    # ---------- backups ----------
    @property
    def oven_id(self):
        return getattr(self.svc, "id", 1)

    def store_backup(self, profiles, actor, reason):
        profiles = [p for p in profiles if p]
        with self.svc.db._conn() as conn, conn.cursor() as cur:
            cur.execute("INSERT INTO profile_backups (oven_id, source, reason, numbers, profiles) "
                        "VALUES (%s,%s,%s,%s,%s) RETURNING id",
                        (self.oven_id, actor, reason, [p["number"] for p in profiles], psycopg2.extras.Json(profiles)))
            bid = cur.fetchone()[0]
            cur.execute("DELETE FROM profile_backups WHERE oven_id = %s AND id <= (SELECT id FROM profile_backups "
                        "WHERE oven_id = %s ORDER BY id DESC OFFSET %s LIMIT 1)",
                        (self.oven_id, self.oven_id, KEEP_BACKUPS))
        return bid

    def list_backups(self, limit=100):
        with self.svc.db._conn() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT id, oven_id, ts, source, reason, numbers, jsonb_array_length(profiles) AS count, "
                        "(SELECT string_agg(x->>'name', ', ') FROM jsonb_array_elements(profiles) x) AS names "
                        "FROM profile_backups WHERE oven_id = %s ORDER BY id DESC LIMIT %s", (self.oven_id, limit))
            return cur.fetchall()

    def get_backup(self, bid):
        """Any oven's backup (restoring one oven's backup onto another copies its profiles)."""
        with self.svc.db._conn() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT id, oven_id, ts, source, reason, profiles FROM profile_backups WHERE id = %s", (bid,))
            return cur.fetchone()


def export_document(profiles, app_version, note=None):
    return {"format": "protocol3-profiles", "version": 1, "app_version": app_version,
            "exported_at": datetime.now(timezone.utc).isoformat(), "note": note,
            "profiles": [{k: p[k] for k in ("number",) + HEADER_KEYS + ("segments",)} for p in profiles]}


def parse_document(doc):
    """Accept a backup/export file (or a single profile) and return a list of profiles."""
    if isinstance(doc, dict) and doc.get("format") == "protocol3-profiles":
        items = doc.get("profiles")
    elif isinstance(doc, dict) and "segments" in doc:
        items = [doc]
    elif isinstance(doc, list):
        items = doc
    else:
        raise ValueError("not a Protocol 3 profile file")
    if not isinstance(items, list) or not items:
        raise ValueError("the file contains no profiles")
    out = []
    for it in items:
        if not isinstance(it, dict) or "number" not in it:
            raise ValueError("every profile needs a number")
        p = normalise(it)
        p["number"] = int(it["number"])
        out.append(p)
    return out
