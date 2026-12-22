"""Protocol 3 access over RS-485 Modbus RTU (plus an offline simulator)."""
import logging
import os
import random
import threading
import time

from . import registers as R

log = logging.getLogger(__name__)


class ControllerError(Exception):
    pass


class _Base:
    """Shared read/write logic. Subclasses implement _read_raw / _write_raw."""

    def __init__(self):
        self.lock = threading.RLock()   # one transaction on the bus at a time
        self.info = {}

    # -- low level (implemented by subclass) --
    def _read_raw(self, address, signed):
        raise NotImplementedError

    def _write_raw(self, address, value):
        raise NotImplementedError

    def connect(self):
        pass

    def close(self):
        pass

    def fc23(self, read_qty, write_bytes, idempotent=True):
        """Function 23 transaction at the profile configuration address; returns the read bytes."""
        raise NotImplementedError

    # -- helpers --
    def read(self, reg):
        with self.lock:
            return reg.decode(self._read_raw(reg.address, reg.signed))

    def write(self, reg, value, verify=True):
        if not reg.writable:
            raise ControllerError(f"register {reg.base} is not writable")
        raw = reg.encode(value)
        if not (-32768 <= raw <= 65535):
            raise ControllerError("value out of 16-bit range")
        with self.lock:
            self._write_raw(reg.address, raw & 0xFFFF)
            if verify:
                back = self._read_raw(reg.address, reg.signed)
                # command registers may self-clear; only verify plain values
                if back != raw and reg not in (R.PROFILE_CONTROL, R.MODE_SELECT):
                    raise ControllerError(f"write verify failed at {reg.base}: wrote {raw}, read {back}")
        return reg.decode(raw)

    def _read_block_raw(self, address, count):
        """Several consecutive registers; the default reads them one by one."""
        return [self._read_raw(address + i, False) for i in range(count)]

    def read_profile_timing(self, status):
        """Profile/segment elapsed and remaining, total hold time (s); start delay while delayed."""
        with self.lock:
            vals = self._read_block_raw(R.PROFILE_TIMING_START, len(R.PROFILE_TIMING))
            out = dict(zip(R.PROFILE_TIMING, vals))
            out["start_delay"] = self._read_raw(R.START_DELAY.address, False) if status == 3 else 0
        return out

    def read_info(self):
        info = {}
        for name, reg in R.INFO_MAP.items():
            info[name] = self.read(reg)
        info["units_label"] = R.UNITS.get(int(info.get("units", 0)), "")
        self.info = info
        return info

    def snapshot(self):
        """Read the full telemetry set. Returns dict of raw-decoded values."""
        data = {}
        with self.lock:
            for name, reg in R.READ_MAP.items():
                data[name] = self.read(reg)
            bits = 0
            for n, addr in R.ALARM_STATUS.items():
                if self._read_raw(addr, False):
                    bits |= 1 << (n - 1)
            data["alarm_bits"] = bits
            if int(data.get("current_mode") or 0) == 4 and int(data.get("profile_status") or 0) in (1, 2, 3):
                try:
                    data["timing"] = self.read_profile_timing(int(data["profile_status"]))
                except ControllerError:
                    data["timing"] = None       # progress is a nice-to-have: never fail the poll for it
        return data


class Bus:
    """One RS-485 port shared by every oven on it: one serial object, one lock, so only one
    transaction is on the wire at a time. Ovens are told apart by their Modbus address."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.lock = threading.RLock()
        self.port = None

    def open(self):
        import serial
        with self.lock:
            if self.port is not None and self.port.is_open:
                return self.port
            # Own Serial object, configured in one step: minimalmodbus would otherwise share a cached
            # port object per device name, and one failed reconfiguration would poison later opens.
            self.port = serial.Serial(
                port=self.cfg.SERIAL_PORT, baudrate=self.cfg.SERIAL_BAUD, bytesize=8,
                parity={"N": serial.PARITY_NONE, "E": serial.PARITY_EVEN, "O": serial.PARITY_ODD}[self.cfg.SERIAL_PARITY],
                stopbits=self.cfg.SERIAL_STOPBITS, timeout=self.cfg.SERIAL_TIMEOUT, write_timeout=2.0,
                exclusive=True)
            log.info("Opened %s @ %d %s", self.cfg.SERIAL_PORT, self.cfg.SERIAL_BAUD, self.cfg.SERIAL_PARITY)
            return self.port

    def close(self):
        with self.lock:
            if self.port is not None:
                try:
                    self.port.close()
                except Exception:
                    pass
                self.port = None


class ModbusController(_Base):
    """One Protocol 3 at `address` on a (possibly shared) bus."""

    def __init__(self, cfg, address=None, bus=None):
        super().__init__()
        self.cfg = cfg
        self.bus = bus or Bus(cfg)
        self.lock = self.bus.lock               # every oven on the bus shares the lock
        self.address = int(address if address is not None else cfg.MODBUS_ADDRESS)
        self.inst = None

    def connect(self):
        import minimalmodbus
        with self.lock:
            port = self.bus.open()
            inst = minimalmodbus.Instrument(port, self.address, mode=minimalmodbus.MODE_RTU)
            inst.clear_buffers_before_each_transaction = True
            inst.close_port_after_each_call = False
            self.inst = inst

    def close(self):
        """Forget this oven's handle; the shared port stays open for the other ovens."""
        self.inst = None

    def close_bus(self):
        self.inst = None
        self.bus.close()

    def _retry(self, fn):
        import minimalmodbus
        import serial
        last = None
        for attempt in range(self.cfg.MODBUS_RETRIES + 1):
            try:
                if self.inst is None or self.bus.port is None or not self.bus.port.is_open:
                    self.connect()
                return fn()
            except minimalmodbus.ModbusException as e:    # (an IOError) no/bad answer from this oven
                last = e
                time.sleep(0.05 * (attempt + 1))
            except (serial.SerialException, OSError) as e:
                # the port itself failed (adapter unplugged...): reopen it on the next attempt
                last = e
                self.inst = None
                self.bus.close()
                time.sleep(0.2 * (attempt + 1))
            except Exception as e:  # no answer / bad CRC from this oven: the port is fine
                last = e
                time.sleep(0.05 * (attempt + 1))
        raise ControllerError(f"Modbus error (address {self.address}): {last}") from last

    def _read_block_raw(self, address, count):
        if not getattr(self, "_no_block", False):
            try:
                return self._retry(lambda: self.inst.read_registers(address, count))
            except ControllerError as e:
                import minimalmodbus
                if not isinstance(e.__cause__, minimalmodbus.SlaveReportedException):
                    raise                       # no answer: the oven is offline, not a block-read problem
                # the controller refused a multi-register read here: read singly from now on
                self._no_block = True
                log.info("address %s: block read of %d at %d refused - reading registers singly", self.address, count, address)
        return super()._read_block_raw(address, count)

    def _read_raw(self, address, signed):
        return self._retry(lambda: self.inst.read_register(address, 0, functioncode=3, signed=signed))

    def fc23(self, read_qty, write_bytes, idempotent=True):
        """Raw RTU function 23 (minimalmodbus has no read/write-multiple). Commands that change the
        controller (idempotent=False) are never re-sent automatically: a repeated WS would add a segment."""
        from .profile_proto import ModbusException, check_crc, fc23_frame
        frame = fc23_frame(self.address, read_qty, write_bytes)
        tries = (self.cfg.MODBUS_RETRIES + 1) if idempotent else 1
        last = None
        with self.lock:
            for attempt in range(tries):
                try:
                    if self.inst is None or self.bus.port is None or not self.bus.port.is_open:
                        self.connect()
                    port = self.inst.serial
                    old_timeout = port.timeout
                    port.timeout = max(2.0, self.cfg.SERIAL_TIMEOUT)   # profile memory writes can be slow
                    try:
                        port.reset_input_buffer()
                        time.sleep(0.005)                              # >= 3.5 character times of silence
                        port.write(frame)
                        port.flush()
                        head = port.read(2)
                        if len(head) < 2:
                            raise ControllerError("no answer to profile command (timeout)")
                        if head[0] != self.address:
                            raise ControllerError(f"answer from unexpected address {head[0]}")
                        if head[1] == 0x97:
                            rest = port.read(3)
                            if len(rest) < 3 or not check_crc(head + rest):
                                raise ControllerError("corrupt exception reply")
                            raise ModbusException(rest[0])
                        if head[1] != 0x17:
                            raise ControllerError(f"unexpected function code {head[1]} in reply")
                        count = port.read(1)
                        if not count:
                            raise ControllerError("reply truncated")
                        body = port.read(count[0] + 2)
                        reply = head + count + body
                        if len(body) < count[0] + 2 or not check_crc(reply):
                            raise ControllerError("reply failed CRC check")
                        return body[:count[0]]
                    finally:
                        port.timeout = old_timeout
                except ModbusException:
                    raise
                except ControllerError as e:          # this oven answered badly or not at all
                    last = e
                    time.sleep(0.05 * (attempt + 1))
                except Exception as e:                # the port itself: reopen next time
                    last = e
                    self.inst = None
                    self.bus.close()
                    time.sleep(0.2 * (attempt + 1))
        raise ControllerError(f"profile command failed: {last}")

    def _write_raw(self, address, value):
        # value is already masked to 0..65535 (two's complement for negatives)
        self._retry(lambda: self.inst.write_register(address, value, 0, functioncode=6, signed=False))


class SimulatedController(_Base):
    """First-order oven model so the app can be developed without hardware."""

    def __init__(self, cfg=None, address=1, bus=None):
        super().__init__()
        self.address = address
        self.regs = {}
        self.pv = 25.0 + 3 * ((address or 1) - 1)       # several simulated ovens look different
        self.last = time.monotonic()
        self.profile_t0 = None
        self.segment_s = float(os.getenv("P3_SIM_SEGMENT_S", "120"))
        self.speed = float(os.getenv("P3_SIM_SPEED", "60"))      # stored profiles run this many times faster
        self.profile_start_sp = 25.0
        from .profile_sim import SimProfileMemory
        self.profile_mem = SimProfileMemory()
        self.profile_mem.busy = lambda: (int(self._get("current_mode") or 0) == 4
                                         and self._get("profile_status") in (1, 2, 3))
        if os.getenv("P3_SIM_DEMO_PROFILES", "1") == "1":
            self.profile_mem.seed_demo()
        self.alarm1_above = float(os.getenv("P3_SIM_ALARM1", "1e9"))   # demo: alarm 1 = PV above this
        b = lambda r, v: self.regs.__setitem__(r.address, r.encode(v))
        b(R.READ_MAP["manual_sp"], 100.0)
        b(R.READ_MAP["hl_alarm_value"], 250.0)
        b(R.INFO_MAP["sp_min"], 0.0)
        b(R.INFO_MAP["sp_max"], 260.0)
        self.regs[R.INFO_MAP["units"].address] = 1
        # configuration parameters (Parameters page): plausible factory-ish values
        from . import params as PM
        demo = {"in_range": 10, "in_units": 1, "in_decimals": 1, "in_min": 0, "in_max": 400.0, "in_filter": 2.0,
                "hl_range": 10, "hl_units": 1, "hl_max": 400.0, "sp_max": 260.0, "cycle_time": 2.0, "ctrl_action": 1,
                "pb1": 10.0, "integral": 300.0, "derivative": 50.0, "onoff_diff": 0.5, "heat_hi": 100.0,
                "cool_hi": 100.0, "loop_alarm_type": 2, "loop_alarm_time": 99, "a1_value": 270.0, "a1_hyst": 1.0,
                "a2_type": 1, "a2_value": 20.0, "a2_hyst": 1.0, "hl_alarm": 250.0, "hl_hyst": 2.0, "r1_use": 13,
                "r2_use": 12, "r3_use": 11, "log_interval": 6, "log_mode": 1, "contrast": 50, "language": 1,
                "comm_address": address or 1, "comm_baud": 4, "tmr_time": 3600}
        for k, v in demo.items():
            reg = PM.reg_for(PM.BY_KEY[k])
            self.regs[reg.address] = reg.encode(v) & 0xFFFF
        self.unsupported = {PM.reg_for(PM.BY_KEY[k]).address for k in ("pb2", "overlap", "cool_hi", "cool_lo")}

    def _set(self, name, v):
        reg = R.READ_MAP[name]
        self.regs[reg.address] = reg.encode(v)

    def _get(self, name):
        reg = R.READ_MAP[name]
        return reg.decode(self.regs.get(reg.address, 0))

    def _timing(self, profile_elapsed, seg_elapsed, seg_remaining):
        base = R.PROFILE_TIMING_START
        vals = {"profile_elapsed": profile_elapsed, "segment_elapsed": seg_elapsed,
                "segment_remaining": seg_remaining, "hold_total": getattr(self, "hold_s", 0.0)}
        for i, name in enumerate(R.PROFILE_TIMING):
            if name in vals:
                self.regs[base + i] = min(65535, int(vals[name]))

    def _step(self):
        profile_events = None                 # events of the running profile segment (sim relays)
        now = time.monotonic()
        dt, self.last = now - self.last, now
        mode = self.regs.get(R.MODE_SELECT.address, 4)
        running = False
        sp = self._get("manual_sp")
        cur_mode = {1: 2, 2: 3, 3: 4}.get(mode, 0)
        if cur_mode == 2:
            running = self.regs.get(R.MANUAL_CONTROL.address, 0) == 1
            self._set("manual_status", int(running))
        elif cur_mode == 3:
            running = self.regs.get(R.TIMER_CONTROL.address, 0) == 1
            rem = max(0, self._get("timer_remaining") - dt) if running else self.regs.get(R.TIMER_TIME.address, 0)
            if running and rem <= 0:
                running = False
                self.regs[R.TIMER_CONTROL.address] = 0
            self._set("timer_remaining", int(rem))
            self._set("timer_status", int(running))
        elif cur_mode == 4:
            st = self._get("profile_status")
            running = st in (1, 2)
            if st in (1, 2) and self.profile_t0 is not None:
                if st == 2:
                    self.profile_t0 += dt          # held: profile time stands still, SP stays put
                    self.hold_s += dt
                t = now - self.profile_t0
                stored = self.profile_mem.profiles.get(int(self._get("selected_profile") or 0))
                if stored:                         # run the stored profile (time sped up by P3_SIM_SPEED)
                    from .profile_sim import setpoint_at
                    r = setpoint_at(stored["segments"], t * self.speed, self.profile_start_sp)
                    sp = r["sp"]
                    self._set("active_segment", r["segment"])
                    self._set("segment_type", r["type_code"])
                    self._set("profile_remaining", int(r["remaining"] / self.speed))
                    self._timing(t, r["seg_elapsed"] / self.speed, r["seg_remaining"] / self.speed)
                    done = r["done"]
                    segs = stored["segments"]
                    i = min(max(int(r["segment"]) - 1, 0), len(segs) - 1)
                    profile_events = int(segs[i].get("events") or 0) if segs else 0
                else:                              # demo profile: ramp to 150, then dwell (P3_SIM_SEGMENT_S each)
                    seg = self.segment_s
                    sp = min(150.0, 25 + t * 125 / seg)
                    self._set("active_segment", 1 if t < seg else 2)
                    self._set("segment_type", 1 if t < seg else 3)
                    self._set("profile_remaining", int(max(0, 2 * seg - t)))
                    self._timing(t, t % seg if t < 2 * seg else seg, max(0, seg - t % seg) if t < 2 * seg else 0)
                    done = t >= 2 * seg
                if st == 1 and done:
                    self._set("profile_status", 6)
                    running = False
            self._set("working_sp", sp)
        self._set("current_mode", cur_mode)
        if not running:
            self._set("working_sp", sp)
        hl_tripped = self.pv > self._get("hl_alarm_value")
        power = 0.0
        if running and not hl_tripped:
            power = max(0.0, min(100.0, (sp - self.pv) * 8))
        k = max(1.0, 120.0 / self.segment_s)
        self.pv += dt * k * (power * 0.04 - (self.pv - 25.0) * 0.004) + random.uniform(-0.05, 0.05)
        self._set("pv", self.pv)
        self._set("hl_pv", self.pv + random.uniform(-0.3, 0.3))
        self._set("power", int(power))
        self._set("hl_status", 4 if hl_tripped else 0)
        self.regs[R.ALARM_STATUS[1]] = 1 if self.pv > self.alarm1_above else 0
        if profile_events is not None:
            self._set("relay_bits", profile_events & 0x1F)   # relays 1-5 wired as events 1-5
        else:
            self._set("relay_bits", sum(1 << (i - 1) for i, r in R.MANUAL_RELAYS.items() if self.regs.get(r.address)))

    def _read_raw(self, address, signed):
        if address in getattr(self, "unsupported", ()):       # like a heat-only controller: exception 02
            raise ControllerError(f"Modbus error (address {self.address}): Slave reported illegal data address")
        self._step()
        v = self.regs.get(address, 0)
        if not signed and v < 0:
            v &= 0xFFFF
        return v

    def _write_raw(self, address, value):
        if value > 32767:
            value -= 65536
        if address == R.PROFILE_CONTROL.address:
            st_reg = R.READ_MAP["profile_status"].address
            if value == 1:
                self.regs[st_reg] = 1
                self.hold_s = 0.0
                self.profile_t0 = time.monotonic()
                self.profile_start_sp = self.pv          # profiles start from the current PV
            elif value == 2:
                self.regs[st_reg] = 2
            elif value == 5:
                self.regs[st_reg] = 1
            elif value == 3:
                self.regs[st_reg] = 5
            self.regs[address] = 0
            return
        self.regs[address] = value


def _sim_fc23(self, read_qty, write_bytes, idempotent=True):
    with self.lock:
        return self.profile_mem.handle(read_qty, write_bytes)


SimulatedController.fc23 = _sim_fc23


def make_controller(cfg, address=None, bus=None):
    if cfg.simulator:
        return SimulatedController(cfg, address or 1)
    return ModbusController(cfg, address, bus)
