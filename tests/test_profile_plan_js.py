"""profilePlan() in static/chart.js (dashboard profile map). Needs node; skipped without it."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

CHART = Path(__file__).resolve().parent.parent / "app" / "static" / "chart.js"


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_profile_plan():
    prof = {"segments": [{"type": "ramp_rate", "a": 120, "b": 150}, {"type": "dwell", "a": 3600, "b": 0},
                         {"type": "step", "a": 0, "b": 100}, {"type": "loop", "a": 1, "b": 2},
                         {"type": "end", "a": 0, "b": 0}]}
    js = CHART.read_text() + f"\nconsole.log(JSON.stringify(profilePlan({json.dumps(prof)}, 30)));"
    out = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    assert out["total"] == 3600 + 3600 + 3600           # 120 °C at 120/h, then the dwell twice (one loop back)
    segs = [(r["seg"], r["start"], r["dur"]) for r in out["runs"]]
    assert segs[0] == (1, 0, 3600) and segs[1] == (2, 3600, 3600)
    assert [s for s, _, _ in segs].count(2) == 2 and segs[-1][0] == 5
    assert out["pts"][-1]["sp"] == 100
