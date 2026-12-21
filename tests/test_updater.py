"""Software update (3.2): git fast-forward, changelog, roll back on failure, automatic window. pytest -q"""
import subprocess
from datetime import datetime
from types import SimpleNamespace

import pytest

from app.updater import UpdateError, Updater, changelog_between


def git(d, *a):
    return subprocess.run(["git", "-C", str(d), *a], check=True, capture_output=True, text=True).stdout.strip()


def commit(d, version, note, extra=None):
    (d / "VERSION").write_text(version + "\n")
    log = (d / "CHANGELOG.md").read_text() if (d / "CHANGELOG.md").exists() else "# Changelog\n"
    head, _, rest = log.partition("\n")
    (d / "CHANGELOG.md").write_text(f"{head}\n\n## [{version}] - 2026-12-21\n- {note}\n{rest}")
    for name, text in (extra or {}).items():
        (d / name).write_text(text)
    git(d, "add", "-A")
    git(d, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", version)


class Runs:
    def __init__(self, busy):
        self.busy = busy

    def current(self):
        return {"id": 1} if self.busy else None


@pytest.fixture
def repos(tmp_path):
    up = tmp_path / "github"
    up.mkdir()
    git(up, "init", "-q", "-b", "main")
    commit(up, "3.1.0", "progress bars", {"requirements.txt": "flask\n"})
    pi = tmp_path / "pi"
    subprocess.run(["git", "clone", "-q", str(up), str(pi)], check=True)
    events = []
    cfg = SimpleNamespace(UPDATE_CHECK=True, AUTO_UPDATE=True, AUTO_UPDATE_HOUR=datetime.now().hour,
                          UPDATE_BRANCH="main")
    oven = SimpleNamespace(name="Oven 1", runs=Runs(False))
    svc = SimpleNamespace(cfg=cfg, db=SimpleNamespace(log_event=lambda *a, **k: events.append(a[1])),
                          ovens=SimpleNamespace(all=lambda: [oven]))
    u = Updater(svc, app_dir=str(pi))
    u.restarted = 0
    u.restart = lambda: setattr(u, "restarted", u.restarted + 1)
    u._import_check = lambda: None
    u._pip = lambda: None
    return SimpleNamespace(up=up, pi=pi, u=u, events=events, oven=oven, cfg=cfg)


def test_changelog_between():
    text = "# C\n\n## [3.2.0] - x\n- b\n\n## [3.1.1] - x\n- a\n\n## [3.1.0] - x\n- old\n"
    out = changelog_between(text, "3.1.0", "3.2.0")
    assert "3.2.0" in out and "3.1.1" in out and "old" not in out


def test_check_and_install(repos):
    u = repos.u
    assert u.check() is None and u.status()["version"] == "3.1.0"
    commit(repos.up, "3.1.1", "fix A")
    commit(repos.up, "3.2.0", "auto update", {"requirements.txt": "flask\nrequests\n"})
    a = u.check()
    assert a["version"] == "3.2.0" and a["behind"] == 2 and a["requirements"]
    assert "fix A" in a["changes"] and "progress bars" not in a["changes"]
    pip = []
    u._pip = lambda: pip.append(1)
    r = u.install("admin")
    assert r["from"] == "3.1.0" and r["to"] == "3.2.0" and pip == [1]
    assert (repos.pi / "VERSION").read_text().strip() == "3.2.0"
    import time
    time.sleep(1.8)
    assert u.restarted == 1
    assert "update_installed" in repos.events and u.load_state()["previous"]["version"] == "3.1.0"
    u.on_startup()
    assert "update_completed" in repos.events and not u.load_state().get("pending")
    u.rollback("admin")
    assert (repos.pi / "VERSION").read_text().strip() == "3.1.0"


def test_broken_update_rolls_back(repos):
    u = repos.u
    commit(repos.up, "3.2.0", "broken")
    u.check()

    def bad():
        raise UpdateError("SyntaxError in app/api.py")
    u._import_check = bad
    with pytest.raises(UpdateError, match="rolled back to 3.1.0"):
        u.install("admin")
    assert (repos.pi / "VERSION").read_text().strip() == "3.1.0"
    assert "update_failed" in repos.events and u.restarted == 0


def test_local_changes_block_update(repos):
    u = repos.u
    commit(repos.up, "3.2.0", "x")
    (repos.pi / "VERSION").write_text("hacked\n")
    with pytest.raises(UpdateError, match="changed on this computer"):
        u.install("admin")


def test_not_a_git_copy(tmp_path):
    svc = SimpleNamespace(cfg=SimpleNamespace(UPDATE_CHECK=True, AUTO_UPDATE=False, AUTO_UPDATE_HOUR=3, UPDATE_BRANCH="main"),
                          ovens=SimpleNamespace(all=lambda: []))
    st = Updater(svc, app_dir=str(tmp_path)).status()
    assert not st["git"] and "not a git copy" in st["problem"]


def test_auto_update_waits_for_runs_and_hour(repos):
    u, cfg = repos.u, repos.cfg
    commit(repos.up, "3.2.0", "x")
    repos.oven.runs.busy = True
    assert u.tick() is None and u.available["version"] == "3.2.0"     # checked, but a run is going
    repos.oven.runs.busy = False
    cfg.AUTO_UPDATE_HOUR = (datetime.now().hour + 1) % 24
    assert u.tick() is None                                           # outside the hour
    cfg.AUTO_UPDATE_HOUR = datetime.now().hour
    assert u.tick()["to"] == "3.2.0"
