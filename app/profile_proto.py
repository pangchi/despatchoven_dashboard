"""Protocol 3 profile upload/download (E-106 V2 section 2.9).

Profiles are created, edited, read and deleted by sending command messages to the
Profile Configuration parameter at address 8198 (0x2006) with Modbus function 23
(read/write multiple registers). Each message starts with a 2-byte command code
(CP, WP, EP, WS, IS, ES, DP, DA, DS, SR, RP, RS, PN, PS). Floats are IEEE-754,
high byte first. All changes are stored in the controller immediately.

This module only builds and parses message bytes; it does not talk to hardware.
"""
import struct

PROFILE_ADDR = 0x2006          # 8198
MAX_PROFILES = 64              # numbers 0..63 (same numbering as Profile Selection, register 8243)
MAX_SEGMENTS = 255             # shared by all profiles
NAME_LEN = 8                   # characters 9-16 are not supported and are sent as spaces

CMD = {name: (ord(name[0]) << 8) | ord(name[1]) for name in
       ("CP", "EP", "WP", "WS", "IS", "ES", "DP", "DA", "DS", "SR", "RP", "RS", "PN", "PS")}

SEG_TYPES = ["ramp_time", "ramp_rate", "step", "dwell", "hold", "loop", "join", "end", "repeat_end"]
SEG_CODE = {n: i for i, n in enumerate(SEG_TYPES)}
END_TYPES = {"end", "repeat_end"}
START_SIGNALS = {0: "none", 1: "after_delay", 2: "day_time"}
RECOVERY = {0: "control_off", 1: "restart", 2: "maintain_sp", 4: "continue"}
ABORT = {0: "control_off", 1: "maintain_sp"}
INFINITE_CYCLES = 10000

ERRORS = {
    0x00: "profile number invalid (not available)",
    0x01: "profile name invalid",
    0x02: "start signal invalid",
    0x03: "start time out of range",
    0x04: "start day invalid",
    0x05: "starting setpoint invalid",
    0x06: "profile recovery invalid",
    0x07: "recovery time out of limits",
    0x08: "abort action invalid",
    0x09: "profile cycles out of limits",
    0x0A: "segment number invalid for this profile",
    0x0B: "segment type invalid",
    0x0C: "segment info A invalid for this segment type",
    0x0D: "segment info B invalid for this segment type",
    0x0E: "auto-hold type invalid",
    0x0F: "auto-hold value outside the input span",
    0x10: "events value invalid",
    0x11: "no segments remaining",
    0x12: "write length invalid",
    0x13: "segment setpoint clamped to the setpoint limits",
}
CLAMPED = 0x13
# Codes the controller sends that E-106 does not list. 0x15 has been seen on a real Protocol 3 in reply to
# "segments remaining" (SR) while a profile was running.
UNDOCUMENTED = {
    0x14: "error 0x14 (not listed in E-106 - possibly 'profile running')",
    0x15: "error 0x15 (not listed in E-106 - the controller sends it while a profile is running)",
}


def error_text(code):
    return ERRORS.get(code) or UNDOCUMENTED.get(code) or f"error 0x{code:02X} (not listed in E-106)"


class ProfileError(Exception):
    """The controller answered with an error code (or the answer could not be understood)."""

    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------- primitives
def f32(x):
    return struct.pack(">f", float(x))


def u16(x):
    return struct.pack(">H", int(x) & 0xFFFF)


def rf32(b, i):
    return struct.unpack(">f", b[i:i + 4])[0]


def ru16(b, i):
    return struct.unpack(">H", b[i:i + 2])[0]


def name_bytes(name):
    name = (name or "")[:NAME_LEN]
    raw = name.encode("ascii", "strict")
    return raw + b" " * (16 - len(raw))


def name_from(b):
    return b[:NAME_LEN].decode("ascii", "replace").rstrip(" \x00")


# ---------------------------------------------------------------- request builders
# Each returns (read_quantity, write_bytes) for one function-23 transaction at PROFILE_ADDR.
def _header_fields(h):
    """Profile header fields shared by CP, WP and EP (after the profile number, if any)."""
    return (name_bytes(h["name"]) + u16(h.get("start_signal", 0)) + f32(h.get("start_time", 0))
            + u16(h.get("start_day", 0)) + u16(h.get("starting_sp", 1)) + u16(h.get("recovery", 0))
            + f32(h.get("recovery_time", 0)) + u16(h.get("abort", 0)) + u16(h.get("cycles", 1)))


def msg_create_profile(h):
    """CP: create at the next free position (20 registers incl. 'tracks' = 1)."""
    return 1, u16(CMD["CP"]) + _header_fields(h) + u16(1)


def msg_write_profile(number, h, edit=False):
    """WP (create at a position) or EP (edit an existing header). E-106 gives 21 registers / 42 bytes; the
    field table omits the final 'tracks' word that CP has, but 42 bytes only adds up with it included."""
    return 1, u16(CMD["EP" if edit else "WP"]) + u16(number) + _header_fields(h) + u16(1)


def _segment_fields(s):
    return (u16(SEG_CODE[s["type"]]) + f32(s.get("a", 0)) + f32(s.get("b", 0))
            + u16(s.get("hold_type", 0)) + f32(s.get("hold_value", 0)) + u16(s.get("events", 0) & 0x1F))


def msg_create_segment(number, s):
    """WS: append to the profile being created (11 registers)."""
    return 1, u16(CMD["WS"]) + u16(number) + _segment_fields(s)


def msg_edit_segment(number, position, s, insert=False):
    """ES / IS: edit or insert at a position of an existing profile (12 registers)."""
    return 1, u16(CMD["IS" if insert else "ES"]) + u16(number) + u16(position) + _segment_fields(s)


def msg_delete_profile(number):
    return 1, u16(CMD["DP"]) + u16(number)


def msg_delete_segment(number, position):
    return 1, u16(CMD["DS"]) + u16(number) + u16(position)


def msg_segments_remaining():
    return 1, u16(CMD["SR"])


def msg_read_header(number):
    return 18, u16(CMD["RP"]) + u16(number)


def msg_read_segment(number, position, read_qty=12):
    """RS. E-106 asks for 11 registers but documents a 24-byte (12-register) reply; callers try 12, then 11."""
    return read_qty, u16(CMD["RS"]) + u16(number) + u16(position)


def msg_read_name(number):
    return 8, u16(CMD["PN"]) + u16(number)


def msg_memory_status():
    return 32, u16(CMD["PS"])


# ---------------------------------------------------------------- response parsing
def parse_edit_response(data, expect="ok"):
    """Edit Response Message (2 bytes): 'OK', an error (0xF0 + code), 0xFFFF, or a number
    (profile number / segments remaining). Returns {'ok': True, 'value': int|None, 'clamped': bool}
    or raises ProfileError. Byte order of the error code is not unambiguous in E-106, so both are accepted."""
    if len(data) < 2:
        raise ProfileError("empty response from controller")
    b0, b1 = data[0], data[1]
    if (b0, b1) in ((0x4F, 0x4B), (0x4B, 0x4F)):
        return {"ok": True, "value": None, "clamped": False}
    if (b0, b1) == (0xFF, 0xFF):
        raise ProfileError("command not recognised by the controller (check firmware / Modbus profile support)", 0xFF)
    code = None
    if b0 == 0xF0:                      # 0xF0 + code: a refusal, whether or not E-106 lists the code
        code = b1
    else:
        value = (b0 << 8) | b1
        limit = 63 if expect == "profile" else 255
        if value > limit and b1 == 0xF0 and b0 in ERRORS:      # error sent low byte first
            code = b0
        elif value <= limit:
            return {"ok": True, "value": value, "clamped": False}
        else:
            raise ProfileError(f"unexpected response 0x{b0:02X}{b1:02X}")
    if code == CLAMPED:
        return {"ok": True, "value": None, "clamped": True}
    raise ProfileError(f"controller refused: {error_text(code)}", code)


def parse_header(data):
    """RP reply (36 bytes)."""
    if len(data) < 36:
        raise ProfileError(f"profile header reply too short ({len(data)} bytes)")
    return {
        "name": name_from(data[0:16]),
        "start_signal": ru16(data, 16),
        "start_time": rf32(data, 18),
        "start_day": ru16(data, 22),
        "starting_sp": ru16(data, 24),
        "recovery": ru16(data, 26),
        "recovery_time": rf32(data, 28),
        "abort": ru16(data, 32),
        "cycles": ru16(data, 34),
    }


def parse_segment(data):
    """RS reply. With the 'RS' echo it is 24 bytes; returns the segment plus 'events_known'."""
    i = 2 if data[:2] == b"RS" else 0
    need = i + 20
    if len(data) < need:
        raise ProfileError(f"segment reply too short ({len(data)} bytes)")
    code = ru16(data, i + 4)
    if code >= len(SEG_TYPES):
        raise ProfileError(f"unknown segment type {code}")
    seg = {
        "profile": ru16(data, i), "position": ru16(data, i + 2),
        "type": SEG_TYPES[code], "a": rf32(data, i + 6), "b": rf32(data, i + 10),
        "hold_type": ru16(data, i + 14), "hold_value": rf32(data, i + 16),
    }
    if len(data) >= i + 22:
        seg["events"] = ru16(data, i + 20) & 0x1F
        seg["events_known"] = True
    else:
        seg["events"] = 0
        seg["events_known"] = False
    return seg


def parse_memory_status(data):
    """PS reply (64 bytes): one byte per profile position; non-zero = in use."""
    return [i for i, v in enumerate(data[:MAX_PROFILES]) if v]


# ---------------------------------------------------------------- RTU framing for function 23
def crc16(data):
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def fc23_frame(slave, read_qty, write_bytes, addr=PROFILE_ADDR):
    if len(write_bytes) % 2 or not write_bytes:
        raise ValueError("write data must be a non-empty whole number of registers")
    body = bytes([slave, 0x17]) + struct.pack(">HHHHB", addr, read_qty, addr, len(write_bytes) // 2,
                                              len(write_bytes)) + write_bytes
    c = crc16(body)
    return body + bytes([c & 0xFF, c >> 8])


class ModbusException(Exception):
    def __init__(self, code):
        super().__init__({1: "illegal function", 2: "illegal data address", 3: "illegal data value"}
                         .get(code, f"exception {code}"))
        self.code = code


def check_crc(frame):
    c = crc16(frame[:-2])
    return frame[-2] == (c & 0xFF) and frame[-1] == (c >> 8)
