"""Software update from GitHub, from the Settings page or automatically.

Works when the app folder is a git checkout (see README "Updating"). An update is a fast-forward
`git merge --ff-only` to the remote branch; `pip install -r requirements.txt` runs only if that file
changed; the new code is import-checked before the app restarts, and anything that fails rolls the
folder back to the commit it was on. The restart is done by ending gunicorn: systemd (Restart=always)
starts it again within a few seconds. Outside systemd, gunicorn is asked to reload its worker.
"""
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
from datetime import datetime, timezone

log = logging.getLogger(__name__)

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHECK_EVERY_S = 6 * 3600            # automatic check interval
LOOP_S = 300                        # background thread wakes this often


class UpdateError(Exception):
    pass


def _now():
    return datetime.now(timezone.utc)


def _version_key(v):
    return tuple(int(x) for x in re.findall(r"\d+", v or "0")[:3])


def changelog_between(text, current, latest):
    """CHANGELOG.md sections newer than `current`, up to and including `latest`."""
    out, keep = [], False
    for line in (text or "").splitlines():
        m = re.match(r"^## \[([^\]]+)\]", line)
        if m:
            v = _version_key(m.group(1))
            keep = _version_key(current) < v <= _version_key(latest)
        if keep:
            out.append(line)
    return "\n".join(out).strip()


class Updater:
    def __init__(self, svc, app_dir=APP_DIR):
        self.svc = svc
        self.dir = app_dir
        self.state_file = os.path.join(app_dir, ".update-state.json")
        self.lock = threading.Lock()          # one git operation at a time
        self.busy = None                      # "checking" / "installing" / "restarting"
        self.last_check = None
        self.check_error = None
        self.available = None                 # {"version", "commit", "behind", "changes", "requirements"}
        self.last_result = None
        self._thread = None
        self._stop = threading.Event()

    # ---------------------------------------------------------------- helpers
    @property
    def cfg(self):
        return self.svc.cfg

    def _git(self, *args, timeout=60, check=True):
        if not shutil.which("git"):
            raise UpdateError("git is not installed on this computer: sudo apt install -y git")
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0", LC_ALL="C")
        r = subprocess.run(["git", "-C", self.dir, *args], capture_output=True, text=True, timeout=timeout, env=env)
        if check and r.returncode != 0:
            msg = (r.stderr or r.stdout).strip().splitlines()
            raise UpdateError(f"git {args[0]}: {msg[-1] if msg else 'failed'}")
        return r.stdout.strip()

    def is_git(self):
        return os.path.isdir(os.path.join(self.dir, ".git")) and shutil.which("git") is not None

    @property
    def branch(self):
        return self.cfg.UPDATE_BRANCH or "main"

    @property
    def remote_ref(self):
        return f"origin/{self.branch}"

    def _local_version(self):
        try:
            with open(os.path.join(self.dir, "VERSION")) as f:
                return f.read().strip()
        except OSError:
            return "unknown"

    def _dirty(self):
        out = self._git("status", "--porcelain", "--untracked-files=no", check=False)
        return [l[3:] for l in out.splitlines() if l.strip()]

    def _event(self, actor, action, detail, ok=True):
        try:
            self.svc.db.log_event(actor, action, detail, ok=ok)
        except Exception:
            pass

    def _save_state(self, **kw):
        state = self.load_state()
        state.update(kw)
        try:
            with open(self.state_file, "w") as f:
                json.dump(state, f, default=str)
        except OSError as e:
            log.warning("cannot write update state: %s", e)

    def load_state(self):
        try:
            with open(self.state_file) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def runs_in_progress(self):
        """Names of ovens with a run in progress (an update restarts the app: a short gap in logging)."""
        busy = []
        for o in self.svc.ovens.all():
            try:
                if o.runs.current():
                    busy.append(o.name)
            except Exception:
                pass
        return busy

    # ---------------------------------------------------------------- status / check
    def status(self):
        st = {"version": self._local_version(), "git": False, "branch": self.branch, "busy": self.busy,
              "last_check": self.last_check, "check_error": self.check_error, "available": self.available,
              "last_result": self.last_result, "auto_check": self.cfg.UPDATE_CHECK,
              "auto_update": self.cfg.AUTO_UPDATE, "auto_hour": self.cfg.AUTO_UPDATE_HOUR,
              "runs_in_progress": self.runs_in_progress(), "previous": self.load_state().get("previous")}
        if not shutil.which("git"):
            st["problem"] = "git is not installed: sudo apt install -y git"
            return st
        if not os.path.isdir(os.path.join(self.dir, ".git")):
            st["problem"] = "this folder is not a git copy - see README, Updating, to set it up once"
            return st
        try:
            st.update(git=True, commit=self._git("rev-parse", "--short", "HEAD"),
                      commit_date=self._git("log", "-1", "--format=%cI"),
                      remote=self._git("remote", "get-url", "origin", check=False), dirty=self._dirty())
        except Exception as e:
            st["problem"] = str(e)
        return st

    def check(self, actor="system"):
        """git fetch, then compare HEAD with the remote branch."""
        if not self.lock.acquire(timeout=1):
            raise UpdateError(f"busy: {self.busy}")
        try:
            self.busy = "checking"
            try:
                self._git("fetch", "--quiet", "origin", self.branch, timeout=90)
                behind = int(self._git("rev-list", "--count", f"HEAD..{self.remote_ref}"))
                ahead = int(self._git("rev-list", "--count", f"{self.remote_ref}..HEAD"))
                self.check_error = None
            except (UpdateError, subprocess.TimeoutExpired, ValueError) as e:
                self.check_error = str(e) if not isinstance(e, subprocess.TimeoutExpired) else "GitHub did not answer in time"
                self.last_check = _now()
                raise UpdateError(self.check_error)
            self.last_check = _now()
            if behind == 0:
                self.available = None
            else:
                cur = self._local_version()
                new = self._git("show", f"{self.remote_ref}:VERSION", check=False).strip() or "?"
                log_text = self._git("show", f"{self.remote_ref}:CHANGELOG.md", check=False)
                req = bool(self._git("diff", "--name-only", "HEAD", self.remote_ref, "--", "requirements.txt"))
                self.available = {"version": new, "commit": self._git("rev-parse", "--short", self.remote_ref),
                                  "behind": behind, "ahead": ahead, "requirements": req,
                                  "changes": changelog_between(log_text, cur, new)[:20000]}
                if self.load_state().get("notified") != self.available["commit"]:
                    self._event(actor, "update_available", {"version": new, "current": cur})
                    self._save_state(notified=self.available["commit"])
            return self.available
        finally:
            self.busy = None
            self.lock.release()

    # ---------------------------------------------------------------- install / roll back
    def install(self, actor, target=None, reason="update"):
        """Fast-forward to the remote branch (or reset to `target` for a roll-back), check, restart."""
        if not self.lock.acquire(timeout=1):
            raise UpdateError(f"busy: {self.busy}")
        restart = False
        try:
            self.busy = "installing"
            if not self.is_git():
                raise UpdateError("this folder is not a git copy - see README, Updating")
            dirty = self._dirty()
            if dirty:
                raise UpdateError("files were changed on this computer, so the update would overwrite them: "
                                  + ", ".join(dirty[:8]) + " - undo with: git checkout -- <file>")
            old_commit = self._git("rev-parse", "HEAD")
            old_version = self._local_version()
            if target is None:
                self._git("fetch", "--quiet", "origin", self.branch, timeout=90)
                if int(self._git("rev-list", "--count", f"HEAD..{self.remote_ref}")) == 0:
                    self.available = None
                    raise UpdateError("already up to date")
                r = self._git("merge", "--ff-only", self.remote_ref, check=False)
                if self._git("rev-parse", "HEAD") == old_commit:
                    raise UpdateError("cannot fast-forward (local commits on this computer?) " + r[-200:])
            else:
                self._git("reset", "--hard", target)
            new_commit = self._git("rev-parse", "HEAD")
            try:
                if self._git("diff", "--name-only", old_commit, new_commit, "--", "requirements.txt"):
                    self.busy = "installing Python packages"
                    self._pip()
                self.busy = "checking the new version"
                self._import_check()
            except Exception as e:
                self._git("reset", "--hard", old_commit, check=False)
                msg = f"{e} - rolled back to {old_version}"
                self.last_result = {"ok": False, "error": msg, "ts": _now()}
                self._event(actor, "update_failed", {"from": old_version, "error": str(e)[:500]}, ok=False)
                raise UpdateError(msg)
            new_version = self._local_version()
            self._save_state(previous={"commit": old_commit, "version": old_version},
                             pending={"from": old_version, "to": new_version, "actor": actor, "reason": reason,
                                      "ts": _now().isoformat()})
            self.available = None
            self.last_result = {"ok": True, "from": old_version, "to": new_version, "ts": _now(), "restarting": True}
            self._event(actor, "update_installed" if reason == "update" else "update_rolled_back",
                        {"from": old_version, "to": new_version, "commit": new_commit[:7]})
            log.warning("%s: %s -> %s (%s), restarting", reason, old_version, new_version, new_commit[:7])
            restart = True
            return self.last_result
        finally:
            self.busy = "restarting" if restart else None
            self.lock.release()
            if restart:
                threading.Timer(1.5, self.restart).start()      # let the HTTP answer go out first

    def rollback(self, actor):
        prev = self.load_state().get("previous")
        if not prev:
            raise UpdateError("no previous version recorded")
        return self.install(actor, target=prev["commit"], reason="roll back")

    def _pip(self):
        pip = os.path.join(self.dir, "venv", "bin", "pip")
        if not os.path.exists(pip):
            pip = os.path.join(os.path.dirname(sys.executable), "pip")
        r = subprocess.run([pip, "install", "--disable-pip-version-check", "-q", "-r",
                            os.path.join(self.dir, "requirements.txt")],
                           capture_output=True, text=True, timeout=900)
        if r.returncode != 0:
            raise UpdateError("pip install failed: " + (r.stderr or r.stdout).strip()[-400:])

    def _import_check(self):
        """Import the new code in a separate Python, so a broken update never gets started."""
        code = "import app, app.api, app.web, app.settings_api, app.profiles_api, app.runs_api, app.updater"
        r = subprocess.run([sys.executable, "-c", code], cwd=self.dir, capture_output=True, text=True, timeout=120,
                           env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
        if r.returncode != 0:
            raise UpdateError("the new version does not load: " + (r.stderr or r.stdout).strip().splitlines()[-1][:300])

    def restart(self):
        """Under systemd: stop gunicorn, systemd starts it again. Otherwise: ask gunicorn to reload."""
        ppid = os.getppid()
        under_gunicorn = "gunicorn" in os.path.basename(sys.argv[0] if sys.argv else "")
        if under_gunicorn and os.environ.get("INVOCATION_ID"):
            log.warning("restarting: stopping gunicorn (pid %s), systemd will start it again", ppid)
            os.kill(ppid, signal.SIGTERM)
        elif under_gunicorn:
            log.warning("reloading gunicorn worker (pid %s)", ppid)
            os.kill(ppid, signal.SIGHUP)
        else:
            log.warning("not running under gunicorn: restart the app by hand to use the new version")
            self.busy = None
            if self.last_result:
                self.last_result["restarting"] = False
                self.last_result["note"] = "restart the app by hand to run the new version"

    # ---------------------------------------------------------------- after a restart / background
    def on_startup(self):
        """Log the finished update once the new version is running."""
        st = self.load_state()
        p = st.get("pending")
        if p:
            self._event(p.get("actor", "system"), "update_completed",
                        {"from": p.get("from"), "to": self._local_version(), "reason": p.get("reason")})
            self.last_result = {"ok": True, "from": p.get("from"), "to": self._local_version(), "ts": p.get("ts")}
            self._save_state(pending=None)

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="p3-updater", daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        self._stop.wait(60)                   # let the app settle first
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as e:
                log.info("update check: %s", e)
            self._stop.wait(LOOP_S)

    def tick(self, now=None):
        """Periodic work: check every CHECK_EVERY_S; install in the AUTO_UPDATE_HOUR window if idle."""
        cfg = self.cfg
        if not (cfg.UPDATE_CHECK or cfg.AUTO_UPDATE) or not self.is_git():
            return None
        now = now or _now()
        if self.last_check is None or (now - self.last_check).total_seconds() >= CHECK_EVERY_S:
            self.check("auto-update")
        if not (cfg.AUTO_UPDATE and self.available):
            return None
        local_hour = datetime.fromtimestamp(now.timestamp()).hour
        if local_hour != cfg.AUTO_UPDATE_HOUR:
            return None
        if self.runs_in_progress():
            log.info("auto-update waits: runs in progress")
            return None
        if self.available.get("ahead"):
            return None                       # local commits: never auto-merge
        return self.install("auto-update")
