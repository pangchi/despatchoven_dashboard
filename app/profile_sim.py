"""Simulated Protocol 3 profile memory: the instrument side of E-106 section 2.9.

Used by the built-in simulator and by the virtual RS-485 test slave, so the app's
profile code is exercised against the documented rules:
  * a profile must be finished with an end segment; WS only works while creating
  * WP on a used number overwrites the header but KEEPS the old segments (E-106 caution)
  * 255 segments shared by all profiles; setpoints are clamped to the SP limits
Segment numbering base (0 or 1) is configurable because E-106 does not state it.
"""
import os
import struct

from .profile_proto import (CMD, CLAMPED, MAX_PROFILES, MAX_SEGMENTS, SEG_TYPES, ModbusException, name_bytes,
                            name_from, rf32, ru16)

INV = {v: k for k, v in CMD.items()}


def _ok():
    return b"OK"


def _err(code):
    return bytes([0xF0, code])


def _num(n):
    return struct.pack(">H", n)


class SimProfileMemory:
    def __init__(self, sp_min=0.0, sp_max=260.0, seg_base=None, rs_regs=None):
        self.sp_min, self.sp_max = sp_min, sp_max
        self.base = int(os.getenv("P3_SIM_SEG_BASE", "1")) if seg_base is None else seg_base
        self.rs_regs = int(os.getenv("P3_SIM_RS_REGS", "12")) if rs_regs is None else rs_regs  # 11 = no events
        # A real Protocol 3 (1-based) answers a read of segment 0 with segment 1 instead of refusing it.
        self.clamp0 = os.getenv("P3_SIM_CLAMP0", "1") == "1"
        self.profiles = {}          # number -> {"header": {...}, "segments": [...]}
        self.creating = None        # number of the profile accepting WS messages
        self.writes = 0             # count of EEPROM-changing commands (for tests)

    # ---------- helpers ----------
    def used_segments(self):
        return sum(len(p["segments"]) for p in self.profiles.values())

    def remaining(self):
        return MAX_SEGMENTS - self.used_segments()

    def _header(self, d, i):
        name = name_from(d[i:i + 16])
        if not name or any(not (32 <= c < 127) for c in d[i:i + 16]):
            raise _Refuse(0x01)
        h = {"name": name, "start_signal": ru16(d, i + 16), "start_time": rf32(d, i + 18),
             "start_day": ru16(d, i + 22), "starting_sp": ru16(d, i + 24), "recovery": ru16(d, i + 26),
             "recovery_time": rf32(d, i + 28), "abort": ru16(d, i + 32), "cycles": ru16(d, i + 34)}
        if h["start_signal"] not in (0, 1, 2):
            raise _Refuse(0x02)
        if not 1 <= h["start_day"] <= 11:      # like the real controller: checked whatever the start signal
            raise _Refuse(0x04)
        if h["recovery"] not in (0, 1, 2, 4):
            raise _Refuse(0x06)
        if h["abort"] not in (0, 1):
            raise _Refuse(0x08)
        if not 1 <= h["cycles"] <= 10000:
            raise _Refuse(0x09)
        return h

    def _segment(self, d, i, number, position_index):
        t = ru16(d, i)
        if t >= len(SEG_TYPES):
            raise _Refuse(0x0B)
        s = {"type": SEG_TYPES[t], "a": rf32(d, i + 2), "b": rf32(d, i + 6), "hold_type": ru16(d, i + 10),
             "hold_value": rf32(d, i + 12), "events": ru16(d, i + 16)}
        if s["hold_type"] > 3:
            raise _Refuse(0x0E)
        if s["events"] > 0x1F:
            raise _Refuse(0x10)
        clamped = False
        if s["type"] in ("ramp_time", "ramp_rate", "step"):
            if not self.sp_min <= s["b"] <= self.sp_max:
                s["b"] = min(self.sp_max, max(self.sp_min, s["b"]))
                clamped = True
        if s["type"] in ("ramp_time", "dwell") and not 0 < s["a"] <= 359999:
            raise _Refuse(0x0C)
        if s["type"] == "ramp_rate" and not 0 < s["a"] <= 9999.9:
            raise _Refuse(0x0C)
        if s["type"] == "loop":
            if not 1 <= s["a"] <= 9999:
                raise _Refuse(0x0C)
            if not self.base <= s["b"] < position_index + self.base:
                raise _Refuse(0x0D)
        if s["type"] == "join" and int(s["b"]) not in self.profiles:
            raise _Refuse(0x0D)
        if s["type"] in ("end", "repeat_end") and int(s["a"]) not in (0, 1, 2):
            raise _Refuse(0x0C)
        return s, clamped

    def _pos(self, p, position, allow_end=False):
        idx = position - self.base
        n = len(p["segments"]) + (1 if allow_end else 0)
        if not 0 <= idx < n:
            raise _Refuse(0x0A)
        return idx

    # ---------- entry point ----------
    busy = staticmethod(lambda: False)      # set by the simulated controller: is a profile running?

    def handle(self, read_qty, data):
        """Process one function-23 write; return the read data (read_qty registers)."""
        if len(data) < 2:
            raise ModbusException(3)
        cmd = INV.get(ru16(data, 0))
        try:
            out = self._dispatch(cmd, data, read_qty)
        except _Refuse as r:
            out = _err(r.code)
        except (IndexError, struct.error):
            out = _err(0x12)
        if len(out) > read_qty * 2:
            raise ModbusException(3)        # asked for fewer registers than the reply needs
        return out + b"\x00" * (read_qty * 2 - len(out))

    def _dispatch(self, cmd, d, read_qty):
        if cmd is None:
            return b"\xFF\xFF"
        if cmd == "SR":
            if self.busy():                  # real Protocol 3: refuses SR while a profile runs
                raise _Refuse(0x15)
            return _num(self.remaining())
        if cmd == "PS":
            return bytes(1 if n in self.profiles else 0 for n in range(MAX_PROFILES))
        if cmd in ("RP", "PN"):
            n = ru16(d, 2)
            if n not in self.profiles:
                raise _Refuse(0x00)
            h = self.profiles[n]["header"]
            if cmd == "PN":
                return name_bytes(h["name"])
            return (name_bytes(h["name"]) + struct.pack(">HfHHHfHH", h["start_signal"], h["start_time"],
                    h["start_day"], h["starting_sp"], h["recovery"], h["recovery_time"], h["abort"], h["cycles"]))
        if cmd == "RS":
            if read_qty < 11:
                raise ModbusException(3)
            n, pos = ru16(d, 2), ru16(d, 4)
            if n not in self.profiles:
                raise _Refuse(0x00)
            p = self.profiles[n]
            if self.clamp0 and self.base == 1 and pos == 0 and p["segments"]:
                pos = 1                                  # like the real controller: segment 0 reads as 1
            s = p["segments"][self._pos(p, pos)]
            full = (b"RS" + struct.pack(">HHHffHfH", n, pos, SEG_TYPES.index(s["type"]), s["a"], s["b"],
                                        s["hold_type"], s["hold_value"], s["events"]))
            if read_qty > self.rs_regs:
                raise ModbusException(3)
            return full[:read_qty * 2]
        # ---- commands that change memory ----
        self.writes += 1
        if cmd == "CP":
            free = [n for n in range(MAX_PROFILES) if n not in self.profiles]
            if not free:
                raise _Refuse(0x00)
            h = self._header(d, 2)
            n = free[0]
            self.profiles[n] = {"header": h, "segments": []}
            self.creating = n
            return _num(n)
        if cmd in ("WP", "EP"):
            n = ru16(d, 2)
            if not 0 <= n < MAX_PROFILES or (cmd == "EP" and n not in self.profiles):
                raise _Refuse(0x00)
            h = self._header(d, 4)
            if n in self.profiles:
                self.profiles[n]["header"] = h          # segments are kept (E-106 caution)
            else:
                self.profiles[n] = {"header": h, "segments": []}
                self.creating = n
            return _num(n)
        if cmd == "WS":
            n = ru16(d, 2)
            if n != self.creating or n not in self.profiles:
                raise _Refuse(0x0A)                     # WS only while creating that profile
            if self.remaining() <= 0:
                raise _Refuse(0x11)
            p = self.profiles[n]
            s, clamped = self._segment(d, 4, n, len(p["segments"]))
            p["segments"].append(s)
            if s["type"] in ("end", "repeat_end"):
                self.creating = None
            return _err(CLAMPED) if clamped else _ok()
        if cmd in ("IS", "ES"):
            n, pos = ru16(d, 2), ru16(d, 4)
            if n not in self.profiles:
                raise _Refuse(0x00)
            p = self.profiles[n]
            if cmd == "IS":
                if self.remaining() <= 0:
                    raise _Refuse(0x11)
                idx = pos - self.base
                if not 0 <= idx < len(p["segments"]):  # cannot insert after the end segment
                    raise _Refuse(0x0A)
                s, clamped = self._segment(d, 6, n, idx)
                if s["type"] in ("end", "repeat_end"):
                    raise _Refuse(0x0B)
                p["segments"].insert(idx, s)
            else:
                idx = self._pos(p, pos)
                s, clamped = self._segment(d, 6, n, idx)
                last = idx == len(p["segments"]) - 1
                if (s["type"] in ("end", "repeat_end")) != last:
                    raise _Refuse(0x0B)
                p["segments"][idx] = s
            return _err(CLAMPED) if clamped else _ok()
        if cmd == "DS":
            n, pos = ru16(d, 2), ru16(d, 4)
            if n not in self.profiles:
                raise _Refuse(0x00)
            p = self.profiles[n]
            idx = self._pos(p, pos)
            if idx == len(p["segments"]) - 1:
                raise _Refuse(0x0A)                     # keep the end segment
            del p["segments"][idx]
            return _ok()
        if cmd == "DP":
            n = ru16(d, 2)
            if n not in self.profiles:
                raise _Refuse(0x00)
            del self.profiles[n]
            if self.creating == n:
                self.creating = None
            return _ok()
        if cmd == "DA":
            self.profiles.clear()
            self.creating = None
            return _ok()
        return b"\xFF\xFF"

    # ---------- demo content ----------
    def seed_demo(self):
        def hdr(name, cycles=1):
            return {"name": name, "start_signal": 0, "start_time": 0.0, "start_day": 11, "starting_sp": 1,
                    "recovery": 0, "recovery_time": 0.0, "abort": 0, "cycles": cycles}

        def seg(t, a=0.0, b=0.0, ht=0, hv=0.0, ev=0):
            return {"type": t, "a": float(a), "b": float(b), "hold_type": ht, "hold_value": float(hv), "events": ev}
        self.profiles[0] = {"header": hdr("BAKE125"), "segments": [
            seg("ramp_time", 1800, 125, ev=1), seg("dwell", 7200, ht=3, hv=5, ev=1), seg("ramp_time", 1800, 40),
            seg("end", 0)]}
        self.profiles[3] = {"header": hdr("CURE150"), "segments": [
            seg("ramp_rate", 120, 150, ev=1), seg("dwell", 3600, ht=1, hv=3, ev=1), seg("step", 0, 100),
            seg("dwell", 600), seg("end", 0)]}


class _Refuse(Exception):
    def __init__(self, code):
        self.code = code


_RUN_CODE = {"step": 2, "dwell": 3, "hold": 4, "loop": 5, "join": 6, "end": 7, "repeat_end": 7}


def setpoint_at(segments, t, start_sp):
    """Simulated run of a stored profile at elapsed time t (s): ramps, steps and dwells advance;
    holds, loops and joins are passed straight through (the demo has no operator)."""
    sp, elapsed = start_sp, 0.0
    total = 0.0
    prev = start_sp
    for s in segments:                                 # total length for 'remaining'
        if s["type"] == "ramp_time" or s["type"] == "dwell":
            total += s["a"]
        elif s["type"] == "ramp_rate" and s["a"] > 0:
            total += abs(s["b"] - prev) / s["a"] * 3600
        if s["type"] in ("ramp_time", "ramp_rate", "step"):
            prev = s["b"]
    for i, s in enumerate(segments, 1):
        typ = s["type"]
        if typ in ("end", "repeat_end", "join"):
            return {"sp": sp, "segment": i, "type_code": 7, "remaining": 0, "done": True,
                    "seg_elapsed": 0, "seg_remaining": 0}
        dur = 0.0
        if typ in ("ramp_time", "dwell"):
            dur = s["a"]
        elif typ == "ramp_rate" and s["a"] > 0:
            dur = abs(s["b"] - sp) / s["a"] * 3600
        if typ == "step":
            sp = s["b"]
            continue
        if dur <= 0:
            continue
        if t < elapsed + dur:
            f = (t - elapsed) / dur
            if typ in ("ramp_time", "ramp_rate"):
                cur = sp + (s["b"] - sp) * f
                code = 1 if s["b"] >= sp else 8
                return {"sp": cur, "segment": i, "type_code": code, "remaining": max(0, total - t), "done": False,
                        "seg_elapsed": t - elapsed, "seg_remaining": elapsed + dur - t}
            return {"sp": sp, "segment": i, "type_code": 3, "remaining": max(0, total - t), "done": False,
                    "seg_elapsed": t - elapsed, "seg_remaining": elapsed + dur - t}
        elapsed += dur
        if typ in ("ramp_time", "ramp_rate"):
            sp = s["b"]
    return {"sp": sp, "segment": len(segments), "type_code": 7, "remaining": 0, "done": True,
            "seg_elapsed": 0, "seg_remaining": 0}
