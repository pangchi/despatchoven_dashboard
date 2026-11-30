"""Background poller for the RS-485 bus: reads each enabled oven in turn, logs to
PostgreSQL at an adaptive rate (per oven), and runs database housekeeping."""
import contextlib
import logging
import threading
import time
from datetime import datetime, timezone

from .purge import run_purge

log = logging.getLogger(__name__)
MAX_BACKOFF = 30.0          # an oven that does not answer is retried at most this far apart


class Poller(threading.Thread):
    def __init__(self, svc):
        super().__init__(name="p3-poller", daemon=True)
        self.svc = svc
        self.stop_evt = threading.Event()
        self.state_lock = threading.Lock()
        self.db_ok = True
        self.db_error = None
        self.last_purge = None
        self.paused_reason = None
        self._last_purge_mono = 0.0
        self._last_part_mono = 0.0
        self._wake = threading.Event()
        self._pause_req = threading.Event()
        self._parked = threading.Event()

    @property
    def cfg(self):
        return self.svc.cfg

    @property
    def db(self):
        return self.svc.db

    # ---------- public ----------
    def stop(self):
        self.stop_evt.set()
        self._wake.set()

    def set_db(self, ok, error):
        with self.state_lock:
            self.db_ok, self.db_error = ok, error

    @contextlib.contextmanager
    def paused(self, reason="settings", timeout=15.0):
        """Park the loop between polls and hold every oven's bus lock, so the serial port is
        free for a connection test, a bus scan or rebuilding the ovens."""
        self.paused_reason = reason
        self._pause_req.set()
        self._wake.set()
        if self.is_alive() and not self._parked.wait(timeout):
            self._pause_req.clear()
            self.paused_reason = None
            raise TimeoutError("poller did not pause in time")
        try:
            with contextlib.ExitStack() as stack:
                seen = set()
                for o in self.svc.ovens.all():
                    if id(o.ctl.lock) not in seen:
                        seen.add(id(o.ctl.lock))
                        stack.enter_context(o.ctl.lock)
                yield
        finally:
            self.paused_reason = None
            self._pause_req.clear()
            self._wake.set()

    def status(self, oven):
        m = oven.mon
        with m.lock, self.state_lock:
            return {
                "oven": oven.spec(),
                "comm_ok": m.comm_ok, "comm_error": m.comm_error, "last_ok": m.last_ok_ts,
                "db_ok": self.db_ok, "db_error": self.db_error,
                "state": m.state, "samples_logged": m.samples_logged,
                "log_interval": m.log_interval(self.cfg), "data": m.latest,
                "info": oven.ctl.info, "last_purge": self.last_purge,
                "paused": self.paused_reason, "run": self._run_status(oven),
            }

    @staticmethod
    def _run_status(oven):
        cur = oven.runs.current()
        out = {"next_label": oven.runs.pending_label()}
        if cur:
            out.update(id=cur["id"], mode=cur["mode"], profile=cur["profile"], started_at=cur["started_at"],
                       label=cur.get("label"))
        return out

    # ---------- loop ----------
    def run(self):
        while not self.stop_evt.is_set():
            if self._pause_req.is_set():
                self._parked.set()
                while self._pause_req.is_set() and not self.stop_evt.is_set():
                    time.sleep(0.05)
                self._parked.clear()
                continue
            now = time.monotonic()
            for oven in self.svc.ovens.enabled():
                if self._pause_req.is_set() or self.stop_evt.is_set():
                    break
                if oven.mon.next_poll > now:
                    continue
                ok = oven.poll(self)
                interval = self.cfg.POLL_INTERVAL
                if not ok:      # do not let a dead oven slow the others down
                    interval = min(MAX_BACKOFF, self.cfg.POLL_INTERVAL * (2 ** min(oven.mon.fails, 5)))
                oven.mon.next_poll = time.monotonic() + interval
            self._housekeeping()
            due = [o.mon.next_poll for o in self.svc.ovens.enabled()] or [time.monotonic() + self.cfg.POLL_INTERVAL]
            self._wake.wait(max(0.05, min(due) - time.monotonic()))
            self._wake.clear()
        for oven in self.svc.ovens.all():
            try:
                oven.ctl.close()
            except Exception:
                pass

    def db_safe_event(self, *a, **kw):
        try:
            self.db.log_event(*a, **kw)
        except Exception:
            pass

    def _housekeeping(self):
        now = time.monotonic()
        if not self.db.connected:
            if now - getattr(self, "_last_db_try", 0) < 30:
                return
            self._last_db_try = now
            try:
                self.db.connect()
                log.info("database connected")
                self.set_db(True, None)
                self.db_safe_event("system", "db_connected", {})
            except Exception as e:
                self.set_db(False, str(e).strip().splitlines()[0] if str(e).strip() else repr(e))
                return
        if now - self._last_part_mono > 3600:
            try:
                self.db.ensure_partitions()
                self._last_part_mono = now
            except Exception as e:
                log.warning("partition maintenance failed: %s", e)
        if now - self._last_purge_mono > self.cfg.PURGE_CHECK_INTERVAL:
            self._last_purge_mono = now
            try:
                res = run_purge(self.db, self.cfg)
                res["ts"] = datetime.now(timezone.utc)
                self.last_purge = res
            except Exception as e:
                log.warning("purge failed: %s", e)
