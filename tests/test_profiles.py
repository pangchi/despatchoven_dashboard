"""Profile protocol + service against the simulated profile memory (no hardware, no DB): pytest -q"""
from types import SimpleNamespace

import pytest

from app import profile_proto as P
from app.controller import SimulatedController
from app.profiles import ProfileBusy, ProfileService, ValidationFailed, normalise, parse_document, validate


class FakeDB:
    def __init__(self):
        self.events = []

    def log_event(self, *a, **kw):
        self.events.append((a, kw))


class Service(ProfileService):
    def __init__(self, svc):
        super().__init__(svc)
        self.backups = []

    def store_backup(self, profiles, actor, reason):
        self.backups.append((reason, profiles))
        return len(self.backups)


def make(base=1, rs_regs=12, demo=True, running=False, write=True):
    ctl = SimulatedController()
    ctl.profile_mem.base, ctl.profile_mem.rs_regs = base, rs_regs
    if not demo:
        ctl.profile_mem.profiles.clear()
    ctl.info = {"sp_min": 0.0, "sp_max": 260.0}
    latest = {"current_mode": 4, "profile_status": 1} if running else {"current_mode": 0}
    svc = SimpleNamespace(controller=ctl, db=FakeDB(), poller=SimpleNamespace(latest=latest),
                          cfg=SimpleNamespace(PROFILE_WRITE_ENABLED=write, SETPOINT_MIN=None, SETPOINT_MAX=None))
    return Service(svc), ctl


def seg(t, a=0, b=0, ht=0, hv=0, ev=0):
    return {"type": t, "a": a, "b": b, "hold_type": ht, "hold_value": hv, "events": ev}


PROFILE = {"name": "REFLOW1", "start_signal": 0, "start_time": 0, "start_day": 0, "starting_sp": 1, "recovery": 1,
           "recovery_time": 0, "abort": 0, "cycles": 2,
           "segments": [seg("ramp_time", 600, 150, ev=1), seg("dwell", 1200, ht=3, hv=5, ev=3),
                        seg("loop", 2, 1), seg("step", 0, 80), seg("end", 1)]}


@pytest.mark.parametrize("base", [0, 1])
def test_directory_and_read_demo(base):
    s, _ = make(base=base)
    d = s.directory()
    assert [(p["number"], p["name"]) for p in d["profiles"]] == [(0, "BAKE125"), (3, "CURE150")]
    assert d["free_segments"] == 255 - 9
    p = s.read(3)
    assert p["name"] == "CURE150" and [x["type"] for x in p["segments"]] == ["ramp_rate", "dwell", "step", "dwell", "end"]
    assert p["segments"][0]["b"] == 150 and p["segments"][1]["hold_type"] == 1 and p["events_known"]
    assert s._base[id(s.ctl)] == base


@pytest.mark.parametrize("base", [0, 1])
def test_create_new_profile_with_loop_and_verify(base):
    s, ctl = make(base=base)
    r = s.save(5, PROFILE, "web:admin")
    assert r["verified"] and r["warnings"] == [] and r["backup"] is None
    stored = ctl.profile_mem.profiles[5]["segments"]
    assert stored[2]["type"] == "loop" and stored[2]["b"] == base          # loop to segment 1 in device numbering
    assert s.read(5)["segments"][2]["b"] == 1                              # back to 1-based in JSON
    assert s.svc.db.events[-1][0][1] == "profile_saved"


def test_rewrite_existing_profile_deletes_old_segments_first():
    s, ctl = make()
    before = ctl.profile_mem.remaining()
    new = dict(PROFILE, name="CURE160", segments=[seg("ramp_rate", 100, 160), seg("end", 0)])
    r = s.save(3, new, "web:admin")
    assert r["verified"] and r["backup"] == 1 and s.backups[0][0] == "before_edit"
    assert len(ctl.profile_mem.profiles[3]["segments"]) == 2                # not 5 + 2 (WP keeps old segments)
    assert ctl.profile_mem.remaining() == before + 3


def test_rs_eleven_register_fallback_marks_events_unknown_and_blocks_rewrite():
    s, _ = make(rs_regs=11)
    p = s.read(0)
    assert p["events_known"] is False and s._rs_qty[id(s.ctl)] == 11
    with pytest.raises(ProfileBusy):
        s.save(0, PROFILE, "web:admin")


def test_guards():
    s, _ = make(running=True)
    with pytest.raises(ProfileBusy, match="running"):
        s.save(5, PROFILE, "x")
    s, _ = make(write=False)
    with pytest.raises(ProfileBusy, match="turned off"):
        s.delete(0, "x")


def test_validation_blocks_write():
    s, ctl = make()
    bad = dict(PROFILE, segments=[seg("ramp_time", 600, 400), seg("dwell", 0)])
    with pytest.raises(ValidationFailed) as e:
        s.save(6, bad, "x")
    text = " | ".join(e.value.problems)
    assert "outside the limits" in text and "last segment must be End" in text and "time must be" in text
    assert 6 not in ctl.profile_mem.profiles and ctl.profile_mem.writes == 0


def test_failure_mid_write_restores_previous_version():
    s, ctl = make()
    original = s.read(0)
    real = ctl.profile_mem.handle
    calls = {"ws": 0}

    def flaky(read_qty, data):
        if data[:2] == b"WS":
            calls["ws"] += 1
            if calls["ws"] == 2:          # second segment of the NEW version fails
                return b"\xF0\x11" + b"\x00" * (read_qty * 2 - 2)
        return real(read_qty, data)
    ctl.profile_mem.handle = flaky
    with pytest.raises(P.ProfileError, match="written back"):
        s.save(0, PROFILE, "web:admin")
    ctl.profile_mem.handle = real
    assert s.read(0)["segments"] == original["segments"]
    assert s.svc.db.events[-1][0][1] == "profile_save_failed"


def test_delete_with_backup():
    s, ctl = make()
    r = s.delete(3, "web:admin")
    assert r["backup"] == 1 and 3 not in ctl.profile_mem.profiles


def test_validate_rules():
    ok = normalise(PROFILE)
    assert validate(ok, 5, 0, 260, {0, 3, 5}, 255) == []
    crossing = normalise(dict(PROFILE, segments=[seg("step", 0, 50), seg("dwell", 10), seg("dwell", 10),
                                                 seg("loop", 2, 2), seg("loop", 2, 1), seg("end")]))
    assert validate(crossing, 5, 0, 260, {5}, 255) == []          # nested, not crossing
    crossing = normalise(dict(PROFILE, segments=[seg("step", 0, 50), seg("dwell", 10), seg("dwell", 10),
                                                 seg("loop", 2, 2), seg("loop", 2, 3), seg("end")]))
    assert any("cross" in x for x in validate(crossing, 5, 0, 260, {5}, 255))
    join_self = normalise(dict(PROFILE, segments=[seg("join", 0, 5), seg("end")]))
    assert any("join itself" in x for x in validate(join_self, 5, 0, 260, {5}, 255))
    no_mem = validate(ok, 5, 0, 260, {5}, 3)
    assert any("segment memory" in x for x in no_mem)
    assert any("Name" in x for x in validate(normalise(dict(PROFILE, name="TOO LONG NAME")), 5))
    assert any("auto-hold only" in x for x in validate(normalise(dict(PROFILE, segments=[seg("step", 0, 10, ht=1, hv=2), seg("end")])), 5))


def test_edit_response_decoding():
    assert P.parse_edit_response(b"OK")["ok"]
    assert P.parse_edit_response(b"\x00\x05", "profile")["value"] == 5
    assert P.parse_edit_response(b"\x00\xF0", "count")["value"] == 240          # 240 free segments, not an error
    assert P.parse_edit_response(b"\xF0\x13")["clamped"]
    with pytest.raises(P.ProfileError, match="no segments remaining"):
        P.parse_edit_response(b"\xF0\x11")
    with pytest.raises(P.ProfileError, match="segment number invalid"):
        P.parse_edit_response(b"\x0A\xF0", "profile")                          # error sent low byte first
    with pytest.raises(P.ProfileError, match="not recognised"):
        P.parse_edit_response(b"\xFF\xFF")


def test_message_sizes_match_e106():
    h = normalise(PROFILE)
    assert len(P.msg_create_profile(h)[1]) == 40            # CP: 20 registers
    assert len(P.msg_write_profile(1, h)[1]) == 42          # WP/EP: 21 registers
    assert len(P.msg_create_segment(1, h["segments"][0])[1]) == 22   # WS: 11
    assert len(P.msg_edit_segment(1, 2, h["segments"][0])[1]) == 24  # IS/ES: 12
    assert P.msg_read_header(1)[0] == 18 and P.msg_read_name(1)[0] == 8 and P.msg_memory_status()[0] == 32
    assert P.msg_write_profile(7, h)[1][:4] == b"WP\x00\x07"
    frame = P.fc23_frame(1, 1, P.msg_delete_profile(3)[1])
    assert frame[:12] == bytes([1, 0x17, 0x20, 0x06, 0, 1, 0x20, 0x06, 0, 2, 4, 0x44]) and P.check_crc(frame)


def test_backup_document_roundtrip():
    s, _ = make()
    from app.profiles import export_document
    doc = export_document(s.read_all(), "2.0.0")
    back = parse_document(doc)
    assert [p["number"] for p in back] == [0, 3] and back[1]["segments"][0]["type"] == "ramp_rate"
    with pytest.raises(ValueError):
        parse_document({"hello": 1})


def test_undocumented_refusal_code():
    with pytest.raises(P.ProfileError) as e:
        P.parse_edit_response(b"\xF0\x15", expect="count")
    assert e.value.code == 0x15 and "0x15" in str(e.value) and "unexpected" not in str(e.value)
    with pytest.raises(P.ProfileError, match="0x3C"):
        P.parse_edit_response(b"\xF0\x3C")


def test_directory_while_running_when_sr_is_refused():
    """Real Protocol 3 answers SR with 0xF015 while a profile runs: the list must still load."""
    s, ctl = make(running=True)
    ctl.profile_mem.busy = lambda: True
    d = s.directory()
    assert [p["number"] for p in d["profiles"]] == [0, 3]
    assert d["free_segments"] is None and "running" in d["free_note"]
    assert s.read(3)["name"] == "CURE150"          # reading a profile still works


def test_plan_source_remembers_and_falls_back():
    """Profile map: a copy read earlier is used while running; if the controller refuses and nothing is
    remembered, the newest stored backup is used (here: no DB -> a clear error)."""
    s, ctl = make()
    first = s.plan_source(3)
    assert first["name"] == "CURE150" and first["source"] == "controller"
    s.svc.poller.latest = {"current_mode": 4, "profile_status": 1}
    ctl.profile_mem.profiles.clear()                     # the controller would now answer differently...
    assert s.plan_source(3)["name"] == "CURE150"          # ...but the remembered copy is used while running
    s.known.clear()
    with pytest.raises(P.ProfileError, match="no stored backup"):
        s.plan_source(3)


def test_start_day_zero_is_sent_as_all_week():
    """Real controller: 0xF004 'start day invalid' for day 0 even with no timed start."""
    s, ctl = make()
    r = s.save(5, dict(PROFILE, start_day=0), "admin")
    assert r["verified"] and s.read(5)["start_day"] == 11
    with pytest.raises(Exception, match="start day|day"):
        s.save(6, dict(PROFILE, start_signal=2, start_time=3600, start_day=0), "admin")


def test_diff_ignores_unused_fields_and_names_real_differences():
    from app.profiles import normalise, profile_diff
    a = normalise(PROFILE)
    b = normalise(PROFILE)
    b["start_day"] = 3; b["start_time"] = 99; b["recovery_time"] = 5       # unused for this start / recovery
    b["segments"][1]["b"] = 150.0                                             # dwell "b" is Null in E-106
    b["segments"][3]["a"] = 7.0                                               # step "a" is Null
    b["segments"][4]["b"] = 2.0                                               # end "b" is Null
    assert profile_diff(a, b) == []
    b["segments"][0]["b"] = 140.0
    b["segments"][1]["hold_value"] = 9.0
    d = profile_diff(a, b)
    assert d == ["segment 1 (ramp_time) b: wrote 150, read 140", "segment 2 (dwell) auto-hold value: wrote 5, read 9"]


def test_controller_that_answers_segment_zero_with_segment_one():
    """Real Protocol 3 (seen 3.4.3): reading segment 0 returns segment 1. The old probe took that as
    0-based numbering, showed the first segment twice and every save wrote the phantom copy back."""
    s, ctl = make(base=1)
    ctl.profile_mem.clamp0 = True
    before = s.read(3)
    assert [x["type"] for x in before["segments"]] == ["ramp_rate", "dwell", "step", "dwell", "end"]
    assert s.segment_base(3) == 1
    p = dict(before); p["segments"] = [x for i, x in enumerate(before["segments"]) if i != 1]   # delete segment 2
    r = s.save(3, p, "admin")
    assert r["verified"], r["warnings"]
    assert len(s.read(3)["segments"]) == 4
    r = s.save(3, s.read(3), "admin")                 # saving again does not grow the profile
    assert r["verified"] and len(s.read(3)["segments"]) == 4
