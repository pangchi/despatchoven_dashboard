"""Virtual Protocol 3 controller on a pseudo-terminal (Linux), for trying the app without an oven.

    python3 tools/virtual_controller.py . /tmp/ttyP3 19200 N 1
    python3 tools/virtual_controller.py . /tmp/ttyP3 19200 N 1,2,3     # three ovens on one bus
    # then in .env: SERIAL_PORT=/tmp/ttyP3 (or a /dev symlink - the Settings page only accepts /dev/...)

Modbus RTU slave backed by the app's simulator registers and simulated profile memory
(function 3, 6 and 23). Env: P3_SIM_SEG_BASE=0|1, P3_SIM_RS_REGS=11|12, P3_SIM_SPEED.

Answers only when the port's termios settings match EXPECT_BAUD / EXPECT_PARITY,
so the app's auto-detect can be tested. Prints the slave device path.
Each address is its own simulated oven (own temperatures, profiles and modes).
usage: python virtual_controller.py <project_dir> <link_path> [baud] [parity] [address[,address...]]
"""
import os, select, sys, termios, time, tty

sys.path.insert(0, sys.argv[1])
from app.controller import SimulatedController  # noqa: E402

link = sys.argv[2]
EXPECT_BAUD = int(sys.argv[3]) if len(sys.argv) > 3 else 19200
EXPECT_PARITY = sys.argv[4] if len(sys.argv) > 4 else "N"
ADDRS = [int(a) for a in (sys.argv[5] if len(sys.argv) > 5 else "1").split(",") if a.strip()]
BAUD_CONST = {getattr(termios, f"B{b}"): b for b in (1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200)}

SIMS = {a: SimulatedController(None, a) for a in ADDRS}
for i, a in enumerate(ADDRS):                 # make the ovens look different
    SIMS[a].pv = 22.0 + 3 * i
master, slave = os.openpty()
tty.setraw(master)
name = os.ttyname(slave)
if os.path.lexists(link):
    os.unlink(link)
os.symlink(name, link)
print(name, flush=True)


def crc16(data):
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return bytes([crc & 0xFF, crc >> 8])


def line_ok():
    attrs = termios.tcgetattr(slave)
    baud = BAUD_CONST.get(attrs[5])
    cflag = attrs[2]
    parity = "N" if not cflag & termios.PARENB else ("O" if cflag & termios.PARODD else "E")
    return baud == EXPECT_BAUD and parity == EXPECT_PARITY


def handle(frame):
    if len(frame) < 8 or crc16(frame[:-2]) != frame[-2:] or frame[0] not in SIMS:
        return None
    ADDR = frame[0]
    sim = SIMS[ADDR]
    fc, reg = frame[1], (frame[2] << 8) | frame[3]
    if fc == 0x17:                                   # read/write multiple: profile configuration
        from app.profile_proto import ModbusException
        rq = (frame[4] << 8) | frame[5]
        wa, wq, bc = (frame[6] << 8) | frame[7], (frame[8] << 8) | frame[9], frame[10]
        data = frame[11:11 + bc]
        if reg != 0x2006 or wa != 0x2006 or bc != wq * 2 or len(data) != bc:
            body = bytes([ADDR, 0x97, 2])
        else:
            try:
                out = sim.profile_mem.handle(rq, data)
                body = bytes([ADDR, 0x17, len(out)]) + out
            except ModbusException as e:
                body = bytes([ADDR, 0x97, e.code])
        return body + crc16(body)
    if fc == 3:
        n = (frame[4] << 8) | frame[5]
        data = b""
        for r in range(reg, reg + n):
            v = sim._read_raw(r, True) & 0xFFFF
            data += bytes([v >> 8, v & 0xFF])
        body = bytes([ADDR, 3, len(data)]) + data
    elif fc == 6:
        sim._write_raw(reg, (frame[4] << 8) | frame[5])
        body = frame[:6]
    else:
        body = bytes([ADDR, fc | 0x80, 1])
    return body + crc16(body)


buf = b""
while True:
    r, _, _ = select.select([master], [], [], 0.005)
    if r:
        try:
            buf += os.read(master, 256)
        except OSError:
            time.sleep(0.05)
        continue
    if buf:
        if line_ok():
            resp = handle(buf)
            if resp:
                os.write(master, resp)
        buf = b""
