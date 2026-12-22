"""Several ovens on one bus (3.0): oven list, polling isolation, per-oven API. No hardware, no DB: pytest -q"""
import os
import threading
import time
from types import SimpleNamespace

import pytest

from app import ovens as OV
from app.controller import ControllerError, SimulatedController

API_KEY = "testkey_abcdefghijklmnopqrstuvwxyz"


# ---------------------------------------------------------------- oven list
def test_default_is_one_oven_at_modbus_address():
    assert OV.parse_ovens("", 7) == [{"id": 1, "name": "Oven 1", "address": 7, "enabled": True}]


def test_parse_and_validate():
    ovens = OV.parse_ovens('[{"id":1,"name":"Reflow","address":1},{"id":5,"name":"Cure","address":2,"enabled":false}]')
    assert [(o["id"], o["address"], o["enabled"]) for o in ovens] == [(1, 1, True), (5, 2, False)]
    assert OV.parse_ovens(OV.ovens_env(ovens)) == ovens


@pytest.mark.parametrize("items,msg", [
    ([], "at least one"),
    ([{"id": 1, "name": "A", "address": 1}, {"id": 2, "name": "B", "address": 1}], "Modbus address 1"),
    ([{"id": 1, "name": "A", "address": 1}, {"id": 1, "name": "B", "address": 2}], "duplicate oven id"),
    ([{"id": 1, "name": "A", "address": 0}], "1-255"),
    ([{"id": 1, "name": "A", "address": 256}], "1-255"),
    ([{"id": 1, "name": "it's", "address": 1}], "no quotes"),
    ([{"id": 1, "name": "", "address": 1}], "1-32"),
    ([{"id": 1, "name": "A", "address": 1, "enabled": False}], "enabled"),
])
def test_validation_errors(items, msg):
    with pytest.raises(OV.OvenConfigError, match=msg):
        OV.validate_ovens(items)


def test_bad_json():
    with pytest.raises(OV.OvenConfigError, match="JSON"):
        OV.parse_ovens("[{")


# ---------------------------------------------------------------- oven set + poller
class FakeDB:
    connected = False

    def __init__(self):
        self.events = []

    def log_event(self, *a, **kw):
        self.events.append((a, kw))


class DeadController(SimulatedController):
    """An oven that never answers."""
    calls = 0

    def snapshot(self):
        DeadController.calls += 1
        raise ControllerError("no answer")

    def read_info(self):
        raise ControllerError("no answer")


def fake_svc(poll=0.05):
    cfg = SimpleNamespace(simulator=True, POLL_INTERVAL=poll, LOG_INTERVAL_ACTIVE=1, LOG_INTERVAL_IDLE=10,
                          IDLE_PV_THRESHOLD=None, IDLE_HOLDOFF=5, PURGE_CHECK_INTERVAL=1e9, MODBUS_ADDRESS=1,
                          PROFILE_WRITE_ENABLED=False, SETPOINT_MIN=None, SETPOINT_MAX=None, MODBUS_RETRIES=0)
    svc = SimpleNamespace(cfg=cfg, db=FakeDB())
    svc.ovens = OV.OvenSet(svc)
    return svc


SPECS = [{"id": 1, "name": "A", "address": 1, "enabled": True},
         {"id": 2, "name": "B", "address": 2, "enabled": True},
         {"id": 3, "name": "C", "address": 3, "enabled": False}]


def test_build_keeps_state_and_replaces_on_address_change():
    svc = fake_svc()
    svc.ovens.build(SPECS, bus=None)
    a, b = svc.ovens.get(1), svc.ovens.get(2)
    ctl_a, ctl_b = a.ctl, b.ctl
    assert [o.id for o in svc.ovens.enabled()] == [1, 2] and svc.ovens.default() is a
    a.mon.latest = {"pv": 1}
    specs = [dict(SPECS[1], address=9, name="B2"), dict(SPECS[0])]       # reorder, re-address B, drop C
    svc.ovens.build(specs, bus=None)
    assert [o.id for o in svc.ovens.all()] == [2, 1]
    assert svc.ovens.get(1) is a and a.ctl is ctl_a and a.mon.latest == {"pv": 1}
    assert svc.ovens.get(2) is b and b.ctl is not ctl_b and b.ctl.address == 9 and b.name == "B2"
    assert svc.ovens.get(3) is None
    svc.ovens.build(specs, bus=None, force=True)                            # bus settings changed
    assert a.ctl is not ctl_a and a.mon.latest is None


def test_events_are_tagged_with_the_oven():
    svc = fake_svc()
    svc.ovens.build(SPECS, bus=None)
    svc.ovens.get(2).db.log_event("api:x", "set_mode", {})
    assert svc.db.events[-1][1]["oven_id"] == 2


def test_dead_oven_does_not_stall_the_others():
    from app.poller import Poller
    svc = fake_svc(poll=0.05)
    svc.ovens.build(SPECS[:2], bus=None)
    dead = svc.ovens.get(2)
    dead.ctl = DeadController(None, 2)
    DeadController.calls = 0
    svc.poller = Poller(svc)
    svc.poller.start()
    time.sleep(1.2)
    svc.poller.stop()
    svc.poller.join(3)
    good = svc.ovens.get(1).mon
    assert good.comm_ok and good.latest["oven_id"] == 1
    assert not dead.mon.comm_ok and dead.mon.fails >= 1
    assert DeadController.calls <= 5            # backed off, not hammered every 50 ms
    assert sum(1 for a, kw in svc.db.events if a[1] == "comm_lost" and kw.get("oven_id") == 2) == 1


# ---------------------------------------------------------------- app + API (simulator, DB unreachable)
@pytest.fixture
def client(tmp_path):
    from werkzeug.security import generate_password_hash
    saved = dict(os.environ)
    env = tmp_path / ".env"
    env.write_text("\n".join([
        "SECRET_KEY=" + "x" * 32, f"API_KEYS=scada:{API_KEY}", "WEB_USERNAME=admin",
        f"WEB_PASSWORD_HASH='{generate_password_hash('testpass1')}'",
        "SERIAL_PORT=SIMULATOR", "START_POLLER=false", "DB_HOST=127.0.0.1", "DB_PORT=1",
        """OVENS='[{"id":1,"name":"Reflow","address":1,"enabled":true},{"id":2,"name":"Cure","address":2,"enabled":true},{"id":3,"name":"Spare","address":9,"enabled":false}]'""",
    ]) + "\n")
    for k in list(os.environ):
        if k.startswith(("DB_", "SERIAL_", "OVENS", "MODBUS_", "API_KEYS", "WEB_", "START_POLLER", "SECRET_KEY")):
            del os.environ[k]
    try:
        from app import create_app
        from app.config import Config
        app = create_app(Config(env))
        app.testing = True
        svc = app.extensions["p3"]
        for o in svc.ovens.enabled():          # one poll each instead of a running poller
            o.poll(svc.poller)
        yield app.test_client(), svc
    finally:
        os.environ.clear()
        os.environ.update(saved)


def H(**kw):
    return {"X-API-Key": API_KEY, **kw}


def test_ovens_overview_and_status(client):
    c, svc = client
    d = c.get("/api/v1/ovens", headers=H()).get_json()
    assert [(o["oven"]["name"], o["comm_ok"]) for o in d["ovens"]] == [("Reflow", True), ("Cure", True), ("Spare", False)]
    assert c.get("/api/v1/status", headers=H()).get_json()["oven"]["id"] == 1          # 2.x clients: oven 1
    assert c.get("/api/v1/status?oven=2", headers=H()).get_json()["oven"]["name"] == "Cure"
    assert c.get("/api/v1/status?oven=42", headers=H()).status_code == 404
    h = c.get("/api/v1/health").get_json()
    assert h["ovens"] == 2 and h["ovens_ok"] == 2


def test_control_goes_to_the_chosen_oven(client):
    c, svc = client
    r = c.post("/api/v1/control/setpoint", headers=H(), json={"oven": 2, "value": 77})
    assert r.status_code == 200 and r.get_json()["oven"] == 2
    from app import registers as R
    assert svc.ovens.get(2).ctl.read(R.READ_MAP["manual_sp"]) == 77
    assert svc.ovens.get(1).ctl.read(R.READ_MAP["manual_sp"]) != 77
    r = c.post("/api/v1/control/setpoint?oven=3", headers=H(), json={"value": 50})
    assert r.status_code == 404 and "disabled" in r.get_json()["error"]


def test_profiles_are_per_oven(client):
    c, svc = client
    svc.ovens.get(2).ctl.profile_mem.profiles.pop(3)
    one = c.get("/api/v1/profiles?oven=1", headers=H()).get_json()
    two = c.get("/api/v1/profiles?oven=2", headers=H()).get_json()
    assert [p["number"] for p in one["profiles"]] == [0, 3] and one["oven"]["id"] == 1
    assert [p["number"] for p in two["profiles"]] == [0] and two["oven"]["id"] == 2


def test_overview_page_and_oven_page(client):
    c, svc = client
    with c.session_transaction() as s:
        from app.auth import pw_fingerprint
        s["user"], s["pwv"] = "admin", pw_fingerprint(svc.cfg)
    page = c.get("/").get_data(as_text=True)
    assert 'id="oven-1"' in page and 'id="oven-3"' in page and "overview.js" in page
    page = c.get("/oven/2").get_data(as_text=True)
    assert 'data-oven="2"' in page and "Cure" in page and "All ovens" in page
    assert c.get("/oven/9").status_code == 404


def test_settings_save_ovens(client):
    c, svc = client
    with c.session_transaction() as s:
        from app.auth import pw_fingerprint
        s["user"], s["pwv"] = "admin", pw_fingerprint(svc.cfg)
    hdr = {"X-Requested-With": "p3-dashboard"}
    body = {"ovens": [{"id": 2, "name": "Cure", "address": 2, "enabled": True},
                      {"id": 1, "name": "Reflow A", "address": 1, "enabled": True},
                      {"name": "New", "address": 4, "enabled": True}]}
    r = c.put("/api/v1/settings/ovens", headers=hdr, json=body)
    assert r.status_code == 200, r.get_json()
    d = r.get_json()
    assert [(o["id"], o["name"]) for o in d["ovens"]] == [(2, "Cure"), (1, "Reflow A"), (4, "New")]   # id 3 never reused
    assert "Reflow A" in open(svc.cfg.ENV_FILE).read()
    assert [o.id for o in svc.ovens.all()] == [2, 1, 4]
    bad = c.put("/api/v1/settings/ovens", headers=hdr, json={"ovens": [{"id": 2, "name": "x", "address": 1},
                                                                       {"id": 1, "name": "y", "address": 1}]})
    assert bad.status_code == 400
    assert c.put("/api/v1/settings/ovens", headers=H(), json=body).status_code in (401, 403)   # API keys may not
    r = c.post("/api/v1/settings/ovens/scan", headers=hdr, json={"from": 1, "to": 8})
    assert [f["address"] for f in r.get_json()["found"]] == [1, 2, 4]


# ---------------------------------------------------------------- profile progress (3.1)
def test_profile_progress_running_held_delayed():
    from datetime import datetime, timezone
    ts = datetime(2026, 12, 21, 14, 0, tzinfo=timezone.utc)
    tm = {"profile_elapsed": 1800, "profile_remaining": 5400, "segment_elapsed": 600, "segment_remaining": 300,
          "hold_total": 0, "start_delay": 0}
    r = OV.profile_progress({"timing": tm, "profile_status": 1, "ts": ts})
    assert r["progress"] == 25.0 and r["segment_progress"] == 66.7
    assert r["eta"].isoformat() == "2026-12-21T15:30:00+00:00" and r["segment_eta"].isoformat() == "2026-12-21T14:05:00+00:00"
    held = OV.profile_progress({"timing": tm, "profile_status": 2, "ts": ts})
    assert held["held"] and held["eta"] is None
    d = OV.profile_progress({"timing": dict(tm, start_delay=600), "profile_status": 3, "ts": ts})
    assert d["eta"].isoformat() == "2026-12-21T15:40:00+00:00"
    assert OV.profile_progress({"timing": None, "profile_status": 0, "ts": ts}) is None


def test_simulator_reports_profile_timing():
    from app import registers as R
    ctl = SimulatedController(None, 1)
    assert "timing" not in ctl.snapshot()                  # not in profile mode: nothing extra is read
    ctl.write(R.MODE_SELECT, R.MODE_SELECT_VALUES["profile"])
    ctl.write(R.READ_MAP["selected_profile"], 3)
    ctl.write(R.PROFILE_CONTROL, R.PROFILE_COMMANDS["run"])
    time.sleep(0.3)
    tm = ctl.snapshot()["timing"]
    assert set(R.PROFILE_TIMING) <= set(tm) and tm["profile_remaining"] > 0 and tm["segment_remaining"] > 0


def test_block_read_falls_back_only_when_refused():
    import minimalmodbus
    from app.controller import ModbusController

    class Inst:
        def __init__(self, refuse):
            self.refuse, self.calls = refuse, []

        def read_registers(self, a, n):
            self.calls.append(("block", a, n))
            raise self.refuse

        def read_register(self, a, *_, **__):
            self.calls.append(("one", a))
            return a - 8000

    cfg = SimpleNamespace(MODBUS_ADDRESS=1, MODBUS_RETRIES=0)
    ctl = ModbusController(cfg, 1, bus=SimpleNamespace(lock=threading.RLock(), port=SimpleNamespace(is_open=True)))
    ctl.inst = Inst(minimalmodbus.IllegalRequestError("illegal address"))
    assert ctl._read_block_raw(8235, 3) == [235, 236, 237] and ctl._no_block
    ctl2 = ModbusController(cfg, 2, bus=SimpleNamespace(lock=threading.RLock(), port=SimpleNamespace(is_open=True)))
    ctl2.inst = Inst(minimalmodbus.NoResponseError("no answer"))
    with pytest.raises(ControllerError):
        ctl2._read_block_raw(8235, 3)
    assert not getattr(ctl2, "_no_block", False)          # an offline oven doesn't disable block reads


# ---------------------------------------------------------------- settings backup (3.3)
def _signin(c, svc):
    from app.auth import pw_fingerprint
    with c.session_transaction() as s:
        s["user"], s["pwv"] = "admin", pw_fingerprint(svc.cfg)


def test_settings_export_and_secrets_import(client):
    import json
    from werkzeug.security import generate_password_hash
    c, svc = client
    _signin(c, svc)
    hdr = {"X-Requested-With": "p3-dashboard"}
    doc = json.loads(c.get("/api/v1/settings/export", headers=hdr).get_data())
    assert doc["format"] == "protocol3-monitor-settings" and "DB_PASSWORD" not in doc["settings"]
    assert doc["settings"]["SERIAL_PORT"] == "SIMULATOR" and [o["name"] for o in doc["ovens"]] == ["Reflow", "Cure", "Spare"]
    assert "secrets" not in doc
    full = json.loads(c.get("/api/v1/settings/export?secrets=1", headers=hdr).get_data())
    assert full["secrets"]["API_KEYS"] == f"scada:{API_KEY}" and full["secrets"]["WEB_PASSWORD_HASH"].startswith(("scrypt:", "pbkdf2:"))
    assert c.application.test_client().get("/api/v1/settings/export", headers=H()).status_code == 401  # API key: no
    new = {"WEB_USERNAME": "oven", "WEB_PASSWORD_HASH": generate_password_hash("another pw 9"),
           "API_KEYS": "mes:abcdefghijklmnop0123"}
    r = c.post("/api/v1/settings/import-secrets", headers=hdr, json=new)
    assert r.status_code == 200 and r.get_json()["changed"] == ["API_KEYS", "WEB_PASSWORD_HASH", "WEB_USERNAME"]
    assert svc.cfg.WEB_USERNAME == "oven" and svc.cfg.API_KEYS == {"mes": "abcdefghijklmnop0123"}
    assert c.get("/api/v1/settings/ovens", headers=hdr).status_code == 200                 # this browser still signed in
    assert c.post("/api/v1/settings/import-secrets", headers=hdr, json={"WEB_PASSWORD_HASH": "plain"}).status_code == 400


def test_params_api(client):
    c, svc = client
    d = c.get("/api/v1/params?oven=2", headers=H()).get_json()
    assert d["oven"]["id"] == 2 and d["values"]["pb1"] == 10.0 and "pb2" in d["errors"]
    assert len(c.get("/api/v1/params/catalog", headers=H()).get_json()["params"]) > 90
    doc = {"format": "protocol3-parameters", "params": {"pb1": 22.0, "in_range": 10}}
    cmp = c.post("/api/v1/params/compare?oven=2", headers=H(), json={"document": doc}).get_json()
    assert cmp["differences"] == 1 and cmp["rows"][0]["key"] == "in_range"
    assert c.post("/api/v1/params/restore?oven=2", headers=H(), json={"document": doc, "keys": ["pb1"]}).status_code in (401, 403)


def test_event_bits_from_the_running_segment():
    svc = fake_svc()
    svc.ovens.build(SPECS[:1], bus=None)
    o = svc.ovens.get(1)
    o.profiles.known[3] = {"segments": [{"events": 1}, {"events": 6}, {"events": 0}]}
    s = {"current_mode": 4, "profile_status": 1, "selected_profile": 3, "active_segment": 2}
    assert o._event_bits(s) == 6
    assert o._event_bits(dict(s, current_mode=2)) is None
    assert o._event_bits(dict(s, active_segment=9)) is None
