"""Controller parameter backup / compare / restore (3.3). Simulator, no DB: pytest -q"""
from types import SimpleNamespace

import pytest

from app import params as PM
from app.controller import SimulatedController


def oven(write=True, hl=False, running=False):
    cfg = SimpleNamespace(PARAM_WRITE_ENABLED=write, ALLOW_HIGH_LIMIT_WRITE=hl)
    events = []
    o = SimpleNamespace(id=1, name="Oven 1", ctl=SimulatedController(None, 1), svc=SimpleNamespace(cfg=cfg),
                        mon=SimpleNamespace(latest={"profile_status": 1 if running else 0}),
                        db=SimpleNamespace(log_event=lambda *a, **k: events.append((a, k))))
    ps = PM.ParamService(o)
    ps.backup = lambda actor, reason="manual", label=None: {"id": 99, **dict(zip(("values", "errors"), ps.read_all()))}
    return o, ps, events


def test_catalog_is_consistent():
    assert len({p["addr"] for p in PM.CATALOG}) == len(PM.CATALOG)       # no address twice
    assert [g for g, _ in PM.GROUPS] == list(dict.fromkeys(p["group"] for p in PM.CATALOG))
    keys = [p["key"] for p in PM.CATALOG]
    assert keys.index("in_range") < keys.index("sp_max") < keys.index("a1_value")   # input config written first
    assert not PM.BY_KEY["comm_baud"]["restore"]


def test_read_all_and_text():
    o, ps, _ = oven()
    values, errors = ps.read_all()
    assert values["pb1"] == 10.0 and values["integral"] == 300.0 and values["in_range"] == 10
    assert set(errors) == {"pb2", "overlap", "cool_hi", "cool_lo"}          # heat-only controller refuses these
    assert PM.text(PM.BY_KEY["in_range"], 10) == "K TC" and PM.text(PM.BY_KEY["pb1"], 12.5) == "12.5"


def test_udp1_values_above_3276():
    o, ps, _ = oven()
    o.ctl.write(PM.reg_for(PM.BY_KEY["integral"]), 5999.0)
    assert ps.read_all()[0]["integral"] == 5999.0


def test_compare_and_restore():
    o, ps, events = oven()
    saved, _ = ps.read_all()
    o.ctl.write(PM.reg_for(PM.BY_KEY["pb1"]), 25.0)
    o.ctl.write(PM.reg_for(PM.BY_KEY["a2_type"]), 0)
    o.ctl.write(PM.reg_for(PM.BY_KEY["hl_alarm"]), 300.0)
    rows = {r["key"]: r for r in ps.compare(saved)}
    assert rows["pb1"]["differs"] and rows["pb1"]["saved_text"] == "10" and rows["pb1"]["current_text"] == "25"
    assert rows["a2_type"]["differs"] and not rows["in_range"]["differs"]
    assert rows["hl_alarm"]["differs"] and not rows["hl_alarm"]["restorable"] and "ALLOW_HIGH_LIMIT_WRITE" in rows["hl_alarm"]["locked_reason"]
    assert not rows["comm_address"]["restorable"]
    r = ps.restore(saved, ["pb1", "a2_type"], "admin")
    assert r["written"] == 2 and r["failed"] == 0 and r["undo_backup"] == 99
    assert not any(x["differs"] for x in ps.compare(saved) if x["key"] in ("pb1", "a2_type"))
    assert events[-1][0][1] == "params_restored"
    with pytest.raises(PM.ParamError, match="not restorable"):
        ps.restore(saved, ["hl_alarm"], "admin")


def test_restore_guards():
    o, ps, _ = oven(write=False)
    saved, _ = ps.read_all()
    with pytest.raises(PM.ParamError, match="Parameter restore"):
        ps.restore(saved, ["pb1"], "admin")
    o, ps, _ = oven(running=True)
    with pytest.raises(PM.ParamError, match="running"):
        ps.restore(saved, ["pb1"], "admin")
    o, ps, _ = oven(hl=True)
    assert ps.restore({**saved, "hl_alarm": 240.0}, ["hl_alarm"], "admin")["written"] == 1


def test_document_roundtrip():
    o, ps, _ = oven()
    values, _ = ps.read_all()
    doc = PM.export_document(values, {"units_label": "°C"}, "Oven 1", "3.3.0")
    back = PM.parse_document(doc)
    assert back["pb1"] == 10.0 and "pb2" not in back
    with pytest.raises(PM.ParamError):
        PM.parse_document({"format": "protocol3-profiles", "params": {}})
