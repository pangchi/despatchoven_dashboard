# Protocol 3 Monitor

Remote monitoring and control for **Despatch Protocol 3** oven controllers (one, or several on one RS-485 bus),
hosted on a Raspberry Pi. The Pi talks to the controllers over **RS-485 (Modbus RTU)**, logs telemetry to
**PostgreSQL**, serves a web dashboard, and exposes an **API-key protected REST API** for remote control.

```
Protocol 3 (addr 1) ─┐
Protocol 3 (addr 2) ─┼─RS-485 bus (term. 19/20/21)── USB-RS485 adapter ── Raspberry Pi
Protocol 3 (addr 3) ─┘
                                                              ├─ poller thread  → PostgreSQL (daily partitions)
                                                              ├─ purge job      → drops oldest days when disk > 80 %
                                                              └─ Flask (gunicorn) → dashboard  +  /api/v1 (X-API-Key)
```

## Features

- **Several ovens on one bus** (typically 2–4, up to 16): an overview of every oven, a full dashboard per oven, and an oven selector on Profiles, Runs and Events. See [Several ovens](#several-ovens-on-one-rs-485-bus).
- Live dashboard: PV, setpoint, high-limit PV, output power, mode/timer/profile status, **profile and segment progress with estimated finish time and a profile map (measured so far + planned to the end)**, alarms, relays, trend chart (30 min – 7 days). No CDN – works on an offline LAN.
- Control: mode select, setpoint, manual start/stop, timer start/stop, profile run/hold/release/next/abort, manual relays 1-4, optional high-limit value.
- **Adaptive logging**: every `LOG_INTERVAL_ACTIVE` s (default 5) while a process runs, every `LOG_INTERVAL_IDLE` s (default 60) when idle, plus an immediate row on any state change (mode, run status, segment, relays, alarms, high-limit trip, sensor break).
- **Disk auto-purge**: when the filesystem passes `PURGE_THRESHOLD_PCT` (80 %), the oldest days are dropped until usage is at `PURGE_TARGET_PCT` (75 %). Optional `RETENTION_DAYS`.
- **Event log** page: alarms, high-limit trips, sensor breaks and front-panel changes detected from the controller, plus every remote command, run, settings change, sign-in and system event. Each has a category and severity, and the page has filters, search, live updates and CSV export.
- **Profile editor**: read, create, edit, copy, delete, back up and restore the controller's ramp/soak profiles, with a setpoint preview. Writing is off until you switch it on, every change is backed up first and read back to verify, and nothing can be written while a profile runs.
- **Run log**: every profile, manual and timer run is recorded with its start, end, result (completed / aborted / stopped …), profile number, lot label, notes and summary stats. It has its own chart, with profile segments and holds marked, plus a CSV export.
- **Controller parameter backup** (Parameters tab): save the Protocol 3's whole configuration (input, PID, alarms, high limit, outputs…), compare with the oven or a file, restore selected values or copy them to another oven. Plus a download/upload of the dashboard's own settings.
- **Software update from the UI** (Settings › Software update): check GitHub, see what's new, update and roll back with one click, or install automatically at night when no run is going.
- **Settings page** in the dashboard: serial/Modbus connection with *Test connection* and *Auto-detect baud / parity*, database with *Test database*, sampling, purge and control limits. Saved to `.env` and applied live, with no restart.
- Starts even when the database is unreachable, so you can fix it from Settings; it reconnects every 30 s on its own.
- `SERIAL_PORT=SIMULATOR` runs a simulated oven for development without hardware.

## Navigation

Every page shares one header with tabs: **Dashboard · Profiles · Parameters · Runs · Events · Settings**. With several ovens, *Dashboard* opens the ovens overview; each oven's own dashboard is at `/oven/<id>`. The current section is underlined, and a run's detail page counts as *Runs* (with a "← All runs" link). The controller and database status, version, user and Sign out sit on the right. For passwordless local users, the Settings tab shows 🔒 because it needs the password.

On phones the tabs move to their own row, which scrolls sideways if needed, and the controller status shrinks to a coloured dot (green online, red offline).

## Version

The version lives in the **`VERSION`** file in the project root, and everything reads it from there:

| Where | Shows |
|---|---|
| Every page header, login page, dashboard *System* panel, Settings | `v1.4.1` |
| `GET /api/v1/health`, `/status`, `/system` | `"version": "1.4.1"` |
| Every HTTP response | `X-App-Version: 1.4.1` header |
| `venv/bin/python -m app.tools version` | `1.4.1` |
| `setup.sh`, `install-service.sh`, service log on start, audit log `startup` event | the version being installed / started |

Static files are served as `app.js?v=1.4.1`, so browsers load fresh JS/CSS after an update instead of a cached old copy.
To release a new version: change `VERSION`, add a section to `CHANGELOG.md`, commit and push to `main`; Pis pick it up from Settings › Software update (see [Software update](#software-update-settings--software-update)).

```bash
curl -s http://<pi>:8000/api/v1/health      # {"ok":true,...,"version":"1.4.1"}
```

## Hardware & controller setup

1. **Wiring** – Protocol 3 rear terminals: **19 = −, 20 = +, 21 = common** (RS485 Comms). Connect to a USB-RS485 adapter (2-wire, half duplex). For long runs add a 120 Ω terminator at the far end.
2. **Firmware** – Modbus needs Protocol 3 firmware **2.3 or later** (Main Menu → Product Information → Firmware Information).
3. **Comms settings** – Main Menu → Configuration Menu (unlock code 0010) → Comms: set **Modbus address**, **data rate** and **parity**. Defaults are address 1, 19200 baud, no parity. Match these in Settings (or `.env`).
4. **Several ovens** – daisy-chain every controller on the same pair (19 → 19, 20 → 20, 21 → 21), terminate only the two ends of the cable, give **each controller its own Modbus address** and set **the same baud rate and parity on all of them**.

## Several ovens on one RS-485 bus

All ovens share one USB-RS485 adapter. The app reads them one after another over the same port, so only one request is on the wire at any moment, and each oven is told apart by its Modbus address.

**Setting up** – Settings → **Ovens on the bus**:

| Column / button | What it does |
|---|---|
| Name | Shown everywhere (overview, dashboards, run and event lists, CSV names). Rename freely; history follows the oven, not the name |
| Address | The controller's Modbus address (1–255). Two ovens cannot share one |
| Enabled | Off = the oven is not read (e.g. under maintenance). Its history stays visible |
| Test | Reads PV from that address with the saved bus settings |
| ↑ ↓ | Order of the cards on the overview and in selectors |
| Remove | Stops reading the oven. Its runs, events and telemetry stay in the database; a new oven never reuses its id |
| + Add oven / **Scan bus** | Scan asks addresses *from–to* (up to 64 at a time, about 0.3 s each) and lists who answered, with an **Add** button for new ones |

*Save ovens* applies at once, no restart. The list is stored in `.env` as `OVENS` (JSON), so the app knows what to poll even when the database is down. Without `OVENS` there is one oven, "Oven 1", at `MODBUS_ADDRESS` – which is exactly how a 2.x installation starts after the upgrade.

**Dashboard** – with two or more ovens, the *Dashboard* tab shows one card per oven: PV, SP, output power, mode, the current run and its label, alarm / high-limit / thermocouple flags and a 2-hour trend. Cards are edged amber while a run is in progress and red on an alarm or lost communication. Click a card for that oven's full dashboard with all controls; the pills at the top switch between ovens. With one oven the Dashboard tab goes straight to its dashboard, as before.

**Profiles** – the oven selector at the top of the list chooses which controller is read and written. Backups belong to the oven they were taken from. Restoring a backup file from one oven onto another copies its profiles across.

**Runs and Events** – an *Oven* filter (or *All ovens*) and an Oven column. Events that are not about one oven (sign-ins, settings, database) have no oven and show under *All ovens*.

**Polling** – every enabled oven is read each `POLL_INTERVAL`, one after another. Each request takes about 30–40 ms at 19200 baud, so 4 ovens fit easily in the default 2 s. An oven that stops answering is retried with growing gaps (up to every 30 s), so it costs the others at most one timeout (`SERIAL_TIMEOUT` × (1 + `MODBUS_RETRIES`)) now and then. A failing oven never closes the shared port; only a port error (adapter unplugged) reopens it.

**Upgrading from 2.x** – nothing to do. On first start the database gets an `oven_id` column on telemetry, runs, events and profile backups; all existing rows become oven 1, so old runs, charts and backups stay where they were. Add the other ovens in Settings.

## Register map

Addresses are in `app/registers.py`. Since 2.0.0 every address has been checked against Despatch's *Modbus User's Programming Manual for Protocol 3* (**E-106 V2, 7/2012**). Analog values use the **integer + 1 decimal** format (base address + 0x4000). If an address differs on your firmware, change it in `app/registers.py` only.

**Fixed in 2.0.0:** alarm status registers 2–5 were mapped to the wrong alarm blocks. The correct mapping is alarm 1 = 6148, alarm 2 = 6164, alarm 3 = 6180, alarm 4 = 6196, alarm 5 = 6212. Before 2.0.0, alarm 2 showed as alarm 5, alarm 3 as alarm 2, alarm 4 as alarm 3, and alarm 5 as alarm 4.

E-106 is inconsistent in a few places. The app handles each case and flags it in the **first-test checklist** below:
- The high-limit status register 9007 is described both as bits (0 open, 1 low, 2 high) and as a 0/1 alarm status.
- Segment numbering starts at 1 (E-106 2.9.5.4). A real Protocol 3 answers a read of segment 0 with segment 1 instead of refusing it, so the app only switches to 0-based numbering if segments 0 and 1 read back differently (up to 3.4.3 it wrongly took any answer as 0-based).
- The read-segment reply length is given as 11 and 12 registers; the app tries 12, then 11.
- The units of the profile *start delay* and *recovery time* are not stated; the app assumes seconds.

## First test on the real oven (checklist)

Do this once, with the oven empty and cold, before relying on the app:

1. **Readings:** run `venv/bin/python -m app.tools test-connection` (service stopped) and compare PV, setpoint and mode with the controller display.
2. **Alarms:** trigger or look up an active alarm and check the dashboard shows the **same alarm number**. This confirms the 2.0.0 alarm fix.
3. **High limit:** with the high limit not tripped, the dashboard must not show *HIGH LIMIT TRIPPED*. If it does, or a real trip shows as *high-limit thermocouple open*, register 9007 needs adjusting.
4. **Profile list:** open **Profiles**. The names must match the keypad's profile list. The app numbers profiles **0–63** (the same numbers as the run-profile register). Note whether the keypad shows them as 1–64.
5. **Profile contents:** open a profile and compare each segment with the keypad (Profile Setup → Edit a Profile Segment). The service log shows `profile segment numbering starts at 0/1`. If a warning says events can't be read, this firmware returns the short segment reply.
6. **Start delay / recovery time:** on the keypad, give a profile a start delay of 1 h. The editor should then show `01:00:00`. If it shows `00:00:01` or similar, the unit is not seconds; tell me and I'll adjust it.
7. **First write:** click **Back up all** and keep the file. Turn on **Settings → Profile writing**, create a small test profile at a **free** number, check it on the keypad, run it once with the oven empty, then delete it.

## Profile editor

**Profiles** (header link) reads the profile memory over Modbus: up to 64 profiles sharing 255 segments.

**On opening the page,** every profile is read from the oven. The profile currently selected on the oven opens straight away (or the first one, or `?n=<number>`) while the rest load; the list shows *Reading 3 of 8…* and then *Read from the oven at HH:MM*. Each profile in the list shows its segment count and run time, and switching between them is instant. **↻** reads everything again (a profile with unsaved edits stays as it is until you Revert). Saving, deleting and restoring update just the affected profiles.

**Changed on the keypad?** Before saving over an existing profile, the editor re-reads it from the oven. If it changed since it was loaded, you're asked before it's overwritten; otherwise ↻ shows the controller's version.

**What you can do:**
- **Profile settings:** name (max 8 characters), cycles (1–9999 or infinite), start (immediately / after a delay / at a day & time), action after a power failure (control off / restart / hold last setpoint / continue), and action when aborted.
- **Segments:** Ramp (time), Ramp (rate, units/hour), Step, Dwell, Hold (operator or time of day), Loop (back to an earlier segment, N times), Join (run another profile next), End, and Repeat-then-end. Ramps and dwells can have **auto-hold** (above / below / band ± value). Every segment has **events 1–5**. Segments can be moved, inserted and deleted.
- **Live checks** (on the server): setpoint within the controller's limits and the app's setpoint clamp, segment times up to 99:59:59, ramp rate 0.001–9999.9, loops only back to earlier segments and not crossing, Join only to an existing profile (not itself), the last segment must be End, enough free segment memory, and name characters.
- **Preview:** setpoint over time from 25 °C, with segments shaded, loops expanded and the total time.
- **Other actions:** Copy to another number, Download one profile as JSON, Run this profile, Delete.

**Writing is protected:**
- **Off by default:** turn on **Settings → Control & safety → Profile writing** (`PROFILE_WRITE_ENABLED`). Until then, Profiles is view-and-back-up only.
- **Password only:** writes need a password sign-in. API keys and passwordless local users can only read.
- **Never while running:** writes are refused while a profile is running, held or delayed. Reading still works; only the segment-memory bar is unavailable then, because the controller refuses the "segments remaining" request with error code 0x15 (undocumented in E-106) while a profile runs.
- **Backed up first:** every change is saved in the database (`profile_backups`, newest 500 kept).
- **How a save works:** the profile is deleted and rewritten (a rewrite on the controller would otherwise keep the old segments), then **read back and compared**. If writing fails part-way, the previous version is written back automatically.
- **Audit:** every save, delete, backup and restore is in the Event log (*Control*).

**Backups and restore:**
- **Back up all** reads every profile and downloads one JSON file, also kept as a backup.
- **Backups** lists the automatic backups, with Download and Restore buttons.
- **Restore from file…** loads a backup or a single-profile file, shows which numbers would be replaced, and writes the ticked profiles.

How it talks to the controller: E-106 section 2.9. Command messages (CP/WP/EP/WS/IS/ES/DP/DS/SR/RP/RS/PN/PS) go to register 8198 with Modbus function 23, which the app sends itself on the same serial port. Read commands are retried on errors; commands that change the controller are never re-sent automatically, because a repeated "add segment" would add the segment twice. Reading a typical profile takes well under a second at 19200 baud.


**Events legend** – under the segments the editor lists what events 1–5 switch: by default **1 Cooling** (cooling fan / cooling-water solenoid), **2 Unused** (relay 2 is unused on a standard LCC/LCD1-16, Despatch manual C-244 Table 13), **3 N₂ purge** (high-flow purge valve), **4 N₂ maintain** (low-flow valve during ramps and soaks), **5 End of cycle / door** (damper or door interlock). The event checkboxes show the same as a tooltip. A ticked event is on for the whole segment and closes the relay configured for that event (controller: Output Configuration › Output n usage); on an End segment it stays on after the profile only with "Control off, keep events" or "Hold last setpoint". Wired differently? Change the names in Settings › Profile events (`EVENT_NAMES`, e.g. `Cooling|Spare|N2 purge|N2 maintain|Door unlock`).

## Quick setup (`setup.sh`)

`setup.sh` creates the virtual environment, installs `requirements.txt` and creates `.env` in one go:

```bash
./setup.sh                 # asks for the dashboard password
./setup.sh --yes           # no prompts: generates the password and prints it once
./setup.sh --simulator     # .env uses SERIAL_PORT=SIMULATOR (no hardware)
./setup.sh --dev           # also installs pytest
./setup.sh --recreate      # rebuild the venv from scratch
./setup.sh --pypi-only     # skip piwheels, download from pypi.org only (automatic on 64-bit Pi OS)
./setup.sh --piwheels      # keep piwheels on 64-bit Pi OS
./setup.sh --wheels DIR    # offline install from downloaded wheel files
./setup.sh --upgrade-pip   # also upgrade pip (skipped by default)
PYTHON=python3.11 VENV_DIR=/opt/p3venv ./setup.sh   # pick interpreter / venv location
```

What it does:

- Checks for Python 3.9+ and the `venv` module (on Raspberry Pi OS: `sudo apt install python3-venv`).
- Creates `./venv`, upgrades pip, installs `requirements.txt` and checks that every package imports. If `psycopg2` has to compile (32-bit Pi OS), it tells you to `sudo apt install libpq-dev python3-dev build-essential`.
- Copies `.env.example` to `.env` (`chmod 600`) and fills in a random `SECRET_KEY`, an API key (`client:...`, printed once), the hashed dashboard password and a random `DB_PASSWORD`.
- If exactly one USB serial adapter is plugged in, sets `SERIAL_PORT` to its stable `/dev/serial/by-id/...` path.
- Safe to re-run: an existing `.env` is never overwritten, only empty `SECRET_KEY`, `API_KEYS` and `WEB_PASSWORD_HASH` are filled in.

### Slow or unreliable network (piwheels)

Raspberry Pi OS adds **piwheels** as an extra package source in `/etc/pip.conf`, and it often drops connections. Those drops show up as `Retrying ... RemoteDisconnected` or `SSLEOFError` warnings. `setup.sh` handles this as follows:

- pip waits 60 s per request and retries 10 times (override with `PIP_DEFAULT_TIMEOUT` / `PIP_RETRIES`). The pip self-upgrade is skipped unless you pass `--upgrade-pip`.
- On **64-bit Pi OS (aarch64) piwheels is skipped automatically**: PyPI has ready-built wheels for every requirement, so piwheels only adds a second, flaky source. Use `--piwheels` to keep it. On 32-bit Pi OS piwheels stays on, because that is where the prebuilt `psycopg2-binary` comes from.
- If the install still fails with piwheels in use on a 64-bit Pi, it retries from pypi.org only (`--pypi-only` forces this anywhere).
- A proxy is picked up from `HTTPS_PROXY=http://proxy:port ./setup.sh`.
- On failure it prints checks (`curl` to PyPI/piwheels, `date` – a wrong clock breaks HTTPS) and the exact offline command for this Pi.

**Offline install (64-bit Pi OS).** On any PC with internet, set `--python-version` to the Pi's version (`python3 --version`: 311 for Bookworm, 313 for Trixie):

```bash
pip download -r requirements.txt -d wheels --only-binary=:all: \
    --platform manylinux2014_aarch64 --python-version 311
```

Copy the `wheels` folder to the Pi and run `./setup.sh --wheels wheels`.
On 32-bit Pi OS, PyPI has no `psycopg2-binary` wheel, so it must come from piwheels or be compiled (`sudo apt install libpq-dev python3-dev build-essential`).

It does not create the PostgreSQL role and database; it prints the two `psql` commands to run, using the generated `DB_PASSWORD`.

## Run as a service (`install-service.sh`)

After `setup.sh`, register the app with systemd right where it is installed (e.g. `/opt/oven-dashboard`):

```bash
cd /opt/oven-dashboard
sudo -u postgres psql -c "CREATE ROLE protocol3 LOGIN PASSWORD '<DB_PASSWORD from .env>';"
sudo -u postgres psql -c "CREATE DATABASE protocol3 OWNER protocol3;"
venv/bin/python -m app.tools test-connection     # optional: read the controller once
sudo ./install-service.sh                        # install, enable at boot, start, health-check
```

| Option | Effect |
|---|---|
| `--port 8080` | Listen port (default 8000) |
| `--user NAME` | Run as this user; created as a system user if missing. Default: the user who ran `sudo` |
| `--name NAME` | Service name (default: folder name, e.g. `oven-dashboard`) |
| `--no-start` | Install and enable only |
| `--dry-run` | Print the unit file, change nothing (no sudo needed) |
| `--uninstall` | Stop, disable and remove the service; app files are kept |

What it does:

- Checks that `venv/bin/gunicorn`, `wsgi.py` and `.env` exist, and refuses to run the service as root.
- Creates the user if needed and adds it to `dialout` for the RS-485 adapter. If the app folder belongs to someone else, it hands ownership to that user and keeps `.env` at `chmod 600`.
- Writes `/etc/systemd/system/<name>.service`: a single gunicorn worker, restart on failure, start after the network, and after PostgreSQL when `DB_HOST` is local.
- Warns if `SERIAL_PORT` is missing, if the port is already taken, or if the older `protocol3-monitor` service is also enabled (two copies would fight over the serial port).
- Restarts the service and waits up to 30 s for `/api/v1/health`, then prints the dashboard URL. If the service doesn't come up, it shows the last 30 journal lines and exits with an error.

Re-run it to change the port or user. After editing `.env`, `sudo systemctl restart oven-dashboard` is enough.

```bash
journalctl -u oven-dashboard -f          # live logs
systemctl status oven-dashboard
```

`deploy/install.sh` is the older all-in-one route: it copies the app to `/opt/protocol3-monitor` and uses the `p3mon` user. Use one route or the other, not both.

Open `http://<pi>:8000/`. Use a stable port name such as `/dev/serial/by-id/usb-FTDI_...` instead of `/dev/ttyUSB0`.

> Run with **one** gunicorn worker (`-w 1 --threads 4`, as in the unit file). Multiple workers would each start a poller and fight over the serial port.

### Development (no hardware)

Either set `SERIAL_PORT=SIMULATOR`, or run the **virtual RS-485 controller** to exercise the real serial code (including profile editing):
`python3 tools/virtual_controller.py . /tmp/ttyP3 19200 N 1`, then point `SERIAL_PORT` at it (`sudo ln -s /tmp/ttyP3 /dev/ttyP3` if you set it from the Settings page).

```bash
./setup.sh --simulator --dev
venv/bin/python wsgi.py
venv/bin/pytest -q
```

## Login security (lock after failed attempts)

Sign-in and API keys lock after **consecutive failed attempts**:

| What is counted | Locks | Why |
|---|---|---|
| The dashboard **account** (`WEB_USERNAME`) | sign-in to that account from anywhere | stops password guessing spread over many machines |
| The **address** signing in | sign-in from that address, any username | stops one machine trying names and passwords |
| The **address** using API keys | API-key requests from that address (HTTP `429` + `Retry-After`) | kept separate, so a script with an old key can't lock the operator out of the dashboard |

**How locks work:**
- **Trigger:** after `LOCKOUT_ATTEMPTS` (default **5**) failures in a row, the account or address is locked.
- **Duration:** the first lock lasts `LOCKOUT_MINUTES` (default **2**), and each further lock doubles (2 → 4 → 8 → 16 …) up to `LOCKOUT_MAX_MINUTES` (default **60**).
- **Reset:** a successful sign-in resets the count. After `LOCKOUT_RESET_HOURS` (default **24**) without failures, the count and lock level fall back to zero.
- **While locked:** the password isn't checked at all, and the login page shows *"Sign-in is locked for N minutes"*. With 2 or fewer attempts left it warns *"N attempts left before sign-in is locked"*.
- **Restarts:** locks are stored in PostgreSQL (`auth_lockouts`), so a restart doesn't clear them. If the database is down, they're kept in memory until it's back.
- **Wrong usernames:** the password check always runs, so response time doesn't reveal whether a username exists. Wrong usernames count against the address only.
- **Already signed in:** a dashboard session that is already signed in keeps working even if its address is locked for API keys.

**Real client address:** `X-Real-IP` / `X-Forwarded-For` headers are **ignored** unless `TRUST_PROXY=true`. Without that, anyone could send a fake address with every attempt and never be locked. Turn it on only when nginx, Caddy or similar sits in front of the app and sets those headers.

**Seeing and clearing locks:**
- **Settings → Login security** shows current locks and addresses with failed attempts, with **Unlock** / **Reset** buttons and **Unlock all**. The limits can be changed there too.
- **Locked yourself out?** On the Pi:
  ```bash
  cd /opt/oven-dashboard
  sudo -u <service-user> venv/bin/python -m app.tools lockouts            # list
  sudo -u <service-user> venv/bin/python -m app.tools unlock user admin   # or: unlock ip 192.168.1.20 / unlock all
  ```
- **Event log:** every failure, lock (as an **alarm**) and unlock goes into the Event log under *Access*.

Note: someone who knows your username can keep the **account** locked by failing on purpose. That's the price of stopping guessing spread over many machines. If that happens, check the Event log for the address and unlock from the Pi.

## Users and roles

Besides the built-in administrator from `.env` (`WEB_USERNAME` / `WEB_PASSWORD_HASH`), an administrator can add accounts in **Settings › Users**:

| Role | Can |
|---|---|
| **Administrator** | Everything: Settings, users, software update, parameter restore, plus everything an engineer can do |
| **Engineer** | Everything an operator can do, plus create / edit / delete / restore profiles |
| **Operator** | Run the ovens (setpoint, mode, select and start / stop / hold profiles, relays), label runs and add notes, back up parameters |
| **Viewer** | Look at everything (dashboard, profiles, parameters, runs, events); no changes |

- **Add** a user with user name, optional full name, role and a first password (same rules as below). Change the name or role, **disable** an account (signed out at once, can't sign in) or **remove** it from the table. **Reset password** sets a new one and signs that user out everywhere.
- Everyone can change **their own password** on the **Account** page (click your name, top right).
- The built-in administrator can't be removed, disabled or demoted from the UI – it is the way back in if something goes wrong, and it keeps working while the database is down. The other accounts live in **`users.json`** next to `.env` (mode 600, not in git), so sign-in doesn't need PostgreSQL either.
- The event log shows who did what: every action is recorded as `web:<user name>`; adding, changing and removing users are *Access* events (`user_created`, `user_updated`, `user_deleted`).
- A full settings backup (*include passwords & API keys*) also holds the user list; loading it offers to restore it.
- Passwordless local access (below) and API keys are unchanged: local access is *control* or *view* as configured; API keys can operate the ovens but never change settings, users or profiles.

## Changing the password

**From the dashboard:** click your name at the top right (**Account** page) – or **Settings → Change password** for administrators. Enter the current password and the new one twice, then click **Change password**.
- **New password rules:** at least 8 characters, different from the current one, not the user name, and not a repeated character. The page shows live hints for length and whether the two entries match.
- **Applies at once:** the new hash is written to `.env` (quoted; the previous file is kept as `.env.bak`) and used immediately, with no restart.
- **Other browsers are signed out; this one stays signed in.** Each sign-in stores a fingerprint of the current password hash, and a session whose fingerprint no longer matches is dropped. Browsers signed in before v1.8.0 have no fingerprint and must sign in once more after the update.
- **Lockout applies:** a wrong current password counts toward the sign-in lockout, so a browser left signed in can't be used to guess the password.
- **Audit:** the change (`password_changed`) and refusals (`password_change_failed`) go into the Event log under *Access*.
- **Who can change it:** every signed-in user, for their own account (the built-in administrator's goes to `.env`, the others' to `users.json`). Passwordless local users and API keys are refused. Administrators reset other users' passwords in Settings › Users.

**From the Pi's command line** (e.g. if you forgot the password):
```bash
cd /opt/oven-dashboard
sudo -u $(stat -c %U .env) venv/bin/python -m app.tools hash-password   # prints WEB_PASSWORD_HASH='…'
sudo nano .env                                                           # replace that line, keep the quotes
sudo systemctl restart oven-dashboard
```
To change the user name, edit `WEB_USERNAME` in `.env` and restart.

## No password on the local network (optional)

The dashboard can open **without a password** from addresses you trust, such as a screen on the Pi itself or PCs on the workshop LAN. It is **off by default**. Turn it on in **Settings → Login security**, or in `.env`:

| Setting | Example | Meaning |
|---|---|---|
| `LOCAL_NETWORKS` (*No password from*) | `localhost` | Only a browser on the Pi itself (kiosk / touchscreen) |
| | `localhost, 192.168.1.0/24` | The Pi and the whole workshop LAN |
| | `192.168.1.20, 192.168.1.21` | Specific PCs |
| `LOCAL_ACCESS` (*Without password, allow*) | `control` (default) / `view` | `view` = watch only: control panel and label editing hidden, commands refused |
| `ALLOWED_HOSTS` (*Extra host names*) | `oven.lan` | Names besides IP / `localhost` / the Pi's own name that you type in the browser |

**What passwordless users see:**
- **Header:** a green **Local · 192.168.1.20** badge (plus *view only* if set) and a **Sign in** button. Signing in with the password gives full control as usual.
- **Settings:** always need the password, so a passwordless user cannot widen access, switch off the lockout, or change the database.
- **Audit trail:** commands are logged as `local:<address>`, and each address's first visit per hour is logged (*Access* category).
- **API clients:** still need an API key. Requests without a key are only accepted when they come from a browser on a trusted address, because of the browser-only header check below.

**Built-in safeguards:**
- **Reverse-proxy guard:** a request that carries `X-Forwarded-For` / `X-Real-IP` is **never** treated as local unless *Behind a reverse proxy* (`TRUST_PROXY`) is on. Otherwise a proxy on the Pi would make every outside visitor look like `localhost`. With `TRUST_PROXY=true`, the address the proxy reports is used.
- **Host check (DNS rebinding):** passwordless access only works when the page is opened by IP address, `localhost`, the Pi's hostname (also `.local`) or a name in `ALLOWED_HOSTS`. This stops a malicious website from pointing its own domain at the Pi and controlling it through a workshop browser.
- **Cross-site requests:** commands still need the dashboard's `X-Requested-With` header, which another website's page cannot send to the Pi.
- **Whole-internet ranges refused:** `0.0.0.0/0` and `::/0` are rejected.

Recommendation: use `localhost` for a touchscreen on the Pi. For the LAN, prefer `LOCAL_ACCESS=view`, so anyone on the workshop Wi-Fi can watch but starting the oven still needs the password.

## Event log

**Event log** (`/events`, linked from the dashboard header and its *Recent events* panel) is the complete history of what happened to the oven and the monitor.

| Category | Events | Source |
|---|---|---|
| **Process** | Alarm 1–5 active / cleared · **high limit tripped** / reset · control or high-limit thermocouple open / OK · mode, setpoint and profile hold/resume **changed at the controller** · profile segment changes | `controller` |
| **Control** | Every remote command: setpoint, mode, manual/timer/profile, relays, high limit (failures included, with the reason) | `api:<key>` / `web:<user>` |
| **Run** | Run started / ended (with result), label and notes edits, next-run label | `system`, user |
| **Settings** | Settings saved (DB password masked), connection tests, auto-detect | `web:<user>` |
| **Access** | Sign-in, sign-out, **failed sign-in** (username tried, IP, attempts left), **sign-in / API locked** (what, how long, lock number), unlocks, **rejected API key** (IP and path; the key itself is never stored) | `web`, `api`, `cli` |
| **System** | Monitor started (with version), controller communication lost / restored, database connected, purges | `system` |

**Severity:** `alarm` (red) for high-limit trips, thermocouple breaks and blocked sign-ins; `warning` (amber) for alarms, comm loss, failed commands, failed sign-ins, and aborted, error or interrupted runs; `info` for everything else.

How process events are detected:
- They come from comparing each controller reading with the one before. Anything already abnormal when the monitor starts (an active alarm, a tripped high limit) is logged once, marked *already active when monitoring started*.
- Changes made through this app's API or dashboard are logged once, as the command, and are not repeated as "changed at the controller".
- If communication drops, the next reading is compared with the last one before the gap, so a change made in between is still logged.
- Note: a change that happens and reverses entirely within one poll interval (default 2 s) cannot be seen.

The page:
- **Filtering:** severity chips with counts (All / Alarms / Warnings / Info), category chips, text search (event, source and details, e.g. an IP or alarm number), source, a date/time range, and *Failures only*.
- **Rows:** click a row to see the raw event detail; run events link to the run.
- **Live:** new events appear every 5 s and are briefly highlighted.
- **Shareable views:** filters are kept in the URL, so a filtered view (e.g. `/events?severity=alarm`) can be bookmarked.
- **CSV:** **Download CSV** exports the current filter (up to 200 000 rows).
- **Phone:** each event becomes a stacked card.

Events are stored in the `events` table and purged together with telemetry when the disk fills. The upgrade from v1.4 adds `category` and `severity` columns and fills them in for existing events.

## Controller parameters (back up, compare, restore)

The **Parameters** tab backs up each Protocol 3's configuration – everything you would otherwise note down from the Setup and Configuration menus – so a replaced controller, a lost tune or an accidental keypad change can be put back, and a good oven's settings can be copied to another.

**What is saved** (112 values, E-106 chapter 2): process input (type, units, decimals, range, offset, filter, CJC, user calibration), high-limit input, setpoint min/max, control (cycle time, PID, bias, power limits, pre-tune/self-tune, loop alarm, preset power), alarms 1–5 (type, value, hysteresis, inhibit, rate time), high-limit alarm value/hysteresis, relays 1–5 usage, linear output and retransmit, power-fail recovery for manual and timer mode, timer time, data-recorder interval/mode, display (LED labels, backlight, language, contrast). Values the controller doesn't have (e.g. cool settings on a heat-only unit) are listed as "not available". Not included: the clock, contact text, lock codes; profiles have their own backup on the Profiles page.

| Button | Does |
|---|---|
| **Back up now** (+ label) | Reads every value (a few seconds on the bus – live polling continues) and stores it in the database. The last 100 per oven are kept |
| **Show current values** | Reads and lists everything, grouped |
| **Compare** (on a backup) / **Compare with a file…** | Reads the controller and shows saved vs now, differences highlighted |
| **Restore selected** | Writes the ticked differences back and reads each one back to verify |
| **Download** | The backup as a JSON file (`protocol3-parameters_<oven>_<date>.json`) – keep a copy off the Pi |

**Restore rules**
- Needs a password sign-in and **Settings › Control & safety › Parameter restore** turned on (off by default; `PARAM_WRITE_ENABLED`).
- Only while the oven is idle (no manual, timer or profile running).
- A backup of the current values ("before restore") is taken first, so every restore can be undone – the result offers *Compare with the undo backup*.
- Written in a safe order: input configuration first (changing the input type can reset dependent values on the controller), then limits, PID, alarms, outputs.
- High-limit settings are only restored with `ALLOW_HIGH_LIMIT_WRITE=true` in `.env`. Communication settings (address, baud, parity) are saved for reference but **never** restored – that would cut the controller off the bus.
- To **copy settings to another oven**, download a backup from one oven, switch the oven selector, and *Compare with a file…*.

Events: `params_backup`, `params_restored` (with the undo backup number), `params_backup_deleted`.

## Backing up the dashboard's own settings

Settings › **Back up & restore these settings**:
- **Download settings** – every value on the Settings page plus the oven list as JSON. Tick *include passwords & API keys* for a complete copy (DB password, sign-in user and password hash, API keys) – keep that file safe.
- **Load settings file…** – fills the form with the file's values and highlights what differs; nothing changes until you click **Save & apply** (and **Save ovens** for the oven list). A file with passwords also offers *Restore sign-in & API keys* (this browser stays signed in).
- Useful for setting up a second Pi: install, then load the file.

## Software update (Settings › Software update)

The app can update itself from GitHub (`pangchi/despatchoven_dashboard`, branch `main`).

**One-time setup on the Pi** – the app folder has to be a git copy. If it was installed from a zip:

```bash
sudo apt update && sudo apt install -y git
cd /opt/oven-dashboard
OWNER=$(stat -c %U .)                                   # the service user owns the folder
sudo cp .env /root/oven-dashboard.env.backup            # safety copy of your settings
sudo -u $OWNER git init -q
sudo -u $OWNER git remote add origin https://github.com/pangchi/despatchoven_dashboard.git
sudo -u $OWNER git fetch origin main
sudo -u $OWNER git reset --hard origin/main             # .env and venv/ are untouched (.gitignore)
sudo -u $OWNER git branch -M main && sudo -u $OWNER git branch -u origin/main
sudo systemctl restart oven-dashboard
```

Run git as the folder's owner (as above): the app runs as that user and must be able to update the folder itself.

**In the UI** – Settings › Software update shows the installed version and commit, *Check now*, and when a newer version exists: its CHANGELOG entries and **Update to vX**. Password sign-in only (API keys and passwordless local access cannot update). The header shows an orange "update x.y.z" tag when one is available.

What *Update* does:

1. Refuses if files were changed on the Pi (it lists them; undo with `git checkout -- <file>`) or if the Pi has its own commits.
2. `git merge --ff-only origin/main`.
3. `pip install -r requirements.txt` into the venv – only if that file changed.
4. Loads the new code in a separate Python process. If that or pip fails, the folder goes back to the previous commit and nothing restarts.
5. Restarts: the app stops gunicorn and systemd (`Restart=always`) starts it again – about 10 s without live data. The page waits and reloads itself on the new version. (Not under systemd: gunicorn reloads its worker instead.)

While an oven has a run in progress you are asked to confirm first: the controllers keep running the profile by themselves, only live data and logging pause for the restart, and the run continues in the run log afterwards.

**Roll back** – after an update, *Roll back to vX* returns to the version before (same checks, same restart). From the shell: `sudo -u $(stat -c %U .) git reset --hard <commit>` then restart; the event log's `update_installed` entry has the commits.

**Automatic** – *Check for updates* (on by default) looks every 6 hours. *Install updates automatically* (off by default) installs a new version during *Automatic update hour* (local time, default 03:00–04:00), only when no oven has a run in progress; otherwise it waits for the next day's window. Events: `update_available`, `update_installed`, `update_completed`, `update_failed`, `update_rolled_back`.

## Profile progress and estimated finish

While a profile is running, held or delayed, the dashboard's Run card shows two progress bars:

| Bar | Shows |
|---|---|
| **Profile** #n name · % | Elapsed, remaining, and the estimated finish time (clock time; "tomorrow" or the date if not today) |
| **Segment** n of N · type · % | Elapsed and remaining in the current segment, and when it should end |

The times come from the controller itself (E-106 2.8.4: profile time running 8235, profile time remaining 8236, segment time running 8237, segment time remaining 8238, total hold time 8239, start delay 8233). They are read in one block only while a profile is active, so other modes cost no extra bus time; if a controller refuses the block read the app reads them one by one instead. The estimate is *now + remaining*:

- **Held**: the controller's clocks stop, so the finish shows "paused" and moves out until the profile is released. Total time held is shown.
- **Start delay**: the finish includes the delay still to run.
- **Hold segments** waiting for the oven or an operator, and ramps with holdback, can make the real run longer than the estimate.
- The registers are 16-bit seconds, so a profile longer than about 18 h saturates and the dashboard says so.

**Profile map** – under the two bars, a chart of the whole profile: measured PV, SP and high-limit PV from the start of the run up to *now* (a vertical line), then the planned setpoint (dashed) for the rest of the profile, with segments shaded and labelled (S1, S2…) and held periods in amber. The plan is worked out from the profile stored in the controller (ramps by time or rate, dwells, steps, loops) starting from where the controller says it is, and is stretched to end exactly at the controller's estimated finish, so the map, the bars and "Finishes" always agree. If the run has fallen behind the original plan (holdback, waits) the note above the map says by how much. It refreshes every 15 s and at each segment change. Hold segments that wait for an operator or a time of day take no time in the plan. The profile's segments are read from the controller once (already while the oven waits in profile mode), remembered while it runs, and taken from the newest profile backup if the controller won't answer – the note above the map says which; until then only the measured values are drawn.

The ovens overview shows the same % and "ends ~hh:mm" on each card. In the API, `GET /status` (and `/ovens`) include `data.timing` with the raw seconds plus `progress`, `segment_progress`, `eta`, `segment_eta`, `held`, `delayed` and `capped`.

## Runs (per-run logging)

A **run** is one process from start to stop:

| Type | Starts when | Ends when → result |
|---|---|---|
| Profile | controller is in profile mode and the profile is running, held or delayed | status *ended* → `completed`, *aborted* → `aborted`, *error* → `error`, otherwise `stopped` |
| Manual | manual mode and manual status *running* | stopped → `stopped` |
| Timer | timer mode and timer *running* | time reached 0 → `completed`, otherwise `stopped` |

Holds and delays stay inside the same run; hold time is measured and shaded on the chart. A different profile number starts a new run.

**What is recorded:**
- **Telemetry:** every sample logged during a run carries its `run_id`, including the final sample that shows how it ended. Runs are logged at the active rate (`LOG_INTERVAL_ACTIVE`), with an extra sample at every segment change.
- **Run record** (`runs` table): start and end time, type, profile number, label, notes, who started it (`api:<key>`, `web:<user>`, or `front panel` if no remote command came first), end reason, and stats computed when the run ends. The stats are samples, PV min/max/avg, max SP, **max PV − SP while running**, high-limit PV max, average power, alarms seen, high-limit trip, thermocouple break, hold time and last segment.
- **Monitor restarts:** if the monitor restarts during a run and the controller is still running the same program, the run continues under the same ID and the restart is counted (`resumed`). If the run ended while the monitor was down, it is closed as `interrupted` at its last recorded sample, and the end time is flagged as approximate.
- **Purge:** old telemetry is purged by disk space or retention as before. Run records are tiny and are kept, so you still see the summary after the samples are gone.

**Lot / batch labels:**
- **Dashboard:** the run card lets you set a label for the **next** run; it is stored in the database and survives a restart. While a run is in progress, the same field renames the current run.
- **API:** add `"label"` to the start command, e.g. `POST /control/profile {"action":"run","profile":3,"label":"LOT-1234"}`. This also works on manual and timer starts.
- **Afterwards:** edit the label and notes on the run page.

**Pages:**
- **Runs** (`/runs`): list with search over label and notes, filters by type, profile number, result and date range, and paging.
- **Run detail** (`/runs/<id>`): result and flags, stat tiles, a chart with time since start on the x-axis (segments S1, S2 … shaded alternately, holds highlighted), label and notes, audit events during the run, and **Download CSV** (every sample, file named `run<id>_<date>_<label>.csv`). It updates live while the run is in progress.

**Events & relays** – every run also records the profile events programmed for the active segment (events 1–5, named as in Settings › Profile events) and the controller's five relay outputs. The run page draws them as on/off lanes under the trend, with a legend of what each event does; the event log lists each change (`events_changed`, `relays_changed`); the run CSV has `event_1`…`event_5` and `relay_1`…`relay_5` columns (1 = on). Event states come from the profile stored in the controller (the Protocol 3 has no register for them), so they appear from 3.6.0 on and only in profile mode; relay states are read from the controller in every mode.

## Settings page

Open **Settings** (top right of the dashboard, or `http://<pi>:8000/settings`). You need to be logged in to the dashboard; API keys are refused here, so a key can operate the oven but cannot reconfigure the system.

| Section | What you can set | Tools |
|---|---|---|
| RS-485 bus | Serial port (dropdown of detected adapters, `/dev/serial/by-id/...` first, ⚠ marks names that can change on reboot), baud, parity, stop bits, timeout, retries – shared by every oven | **Test connection** reads PV, mode and SP range from the oven picked in *Test with*, using the values on screen. **Auto-detect** tries every baud rate × parity N/E/O at that oven's address (≤ 40 s) and fills in the first combination that answers |
| Ovens on the bus | Name, Modbus address, enabled, order; add / remove | **Test** per oven, **Scan bus** for addresses (see [Several ovens](#several-ovens-on-one-rs-485-bus)) |
| Database | Host, port, name, user, password (blank = keep) | **Test database** shows server version, whether tables exist and whether the user may create them |
| Sampling & logging | Live poll, active/idle log rates, active-above-PV threshold, hold-off | |
| Storage & purge | Purge start/stop %, retention days, check interval, disk to watch | |
| Login security | Lock on/off, attempts before lock, first and longest lock, forget-after hours, **no password from** (networks), **without password allow** (control/view), extra host names, behind a reverse proxy | List of current locks with **Unlock** / **Reset**, **Unlock all** |
| Control & safety | Remote control on/off, **profile writing** on/off, setpoint min/max clamp, log level | |

How saving works:

- Only changed fields are sent; changed rows get an orange edge and a save bar appears. Leaving the page with unsaved changes asks first.
- Values are checked on the server: ranges, purge stop level below start level, idle rate not faster than active rate, setpoint min below max, disk path exists, and serial port is `/dev/...` or `SIMULATOR`.
- A new database is connected and its tables are created **before** anything is saved. If that fails, nothing is written.
- `.env` is updated in place: comments, order and other keys are kept, the previous file is saved as `.env.bak`, and the file stays `chmod 600`. The write is atomic.
- Changes apply immediately. Serial changes reopen the port with the new settings, database changes switch to the new connection, and everything else takes effect on the next poll.
- During a test or auto-detect, live polling pauses for a moment so the port is free; the header shows `paused: …`.
- Every test and save is recorded in the audit log, with the DB password masked.

The password is changed in its own **Change password** card on this page. Not editable here, only in `.env` with a service restart: `SECRET_KEY`, `API_KEYS`, `WEB_USERNAME` and `ALLOW_HIGH_LIMIT_WRITE`. The high-limit switch stays file-only on purpose, so a stolen dashboard password cannot enable writes to the over-temperature limit.

The service user must be able to write `.env` and its folder. `install-service.sh` already sets this up; otherwise run `sudo chown -R <service-user> /opt/oven-dashboard`.

## Configuration (`.env`)

All credentials live in `.env` (`chmod 600`, excluded by `.gitignore`); `.env.example` documents every setting. Set `P3_ENV_FILE` to load a different file.

| Setting | Default | Purpose |
|---|---|---|
| `SECRET_KEY` | – | Flask session key (required) |
| `WEB_USERNAME` / `WEB_PASSWORD_HASH` | admin / – | Dashboard login (werkzeug hash; change it in Settings → Change password or with `app.tools hash-password`) |
| `API_KEYS` | – | Comma-separated `name:key`; name is recorded in the audit log |
| `DB_HOST/PORT/NAME/USER/PASSWORD` | localhost… | PostgreSQL connection |
| `SERIAL_PORT` | /dev/ttyUSB0 | RS-485 device or `SIMULATOR` |
| `SERIAL_BAUD`, `SERIAL_PARITY`, `SERIAL_STOPBITS` | 19200, N, 1 | Must match every controller's Comms menu |
| `OVENS` | blank | Ovens on the bus as JSON, e.g. `'[{"id":1,"name":"Reflow","address":1,"enabled":true},…]'`. Edited in Settings → Ovens. Blank = one oven at `MODBUS_ADDRESS` |
| `MODBUS_ADDRESS` | 1 | Address of the single oven when `OVENS` is blank (2.x setting) |
| `POLL_INTERVAL` | 2 | Live poll (s) for the dashboard |
| `LOG_INTERVAL_ACTIVE` / `LOG_INTERVAL_IDLE` | 5 / 60 | DB logging rate (s) |
| `IDLE_PV_THRESHOLD` | blank | PV above this counts as active (logs cool-down at full rate) |
| `IDLE_HOLDOFF` | 300 | Seconds to stay at the active rate after a run ends |
| `DISK_CHECK_PATH` | / | Filesystem holding the PostgreSQL data dir |
| `PURGE_THRESHOLD_PCT` / `PURGE_TARGET_PCT` | 80 / 75 | Purge start / stop levels |
| `PURGE_CHECK_INTERVAL` | 600 | Seconds between purge checks |
| `RETENTION_DAYS` | 0 | Also drop days older than this (0 = off) |
| `CONTROL_ENABLED` | true | `false` = monitor-only, all control endpoints return 403 |
| `EVENT_NAMES` | Cooling\|Unused\|N2 purge\|N2 maintain\|End of cycle / door | Names of profile events 1–5 for the editor legend |
| `PARAM_WRITE_ENABLED` | false | Lets the Parameters page restore configuration to a controller |
| `ALLOW_HIGH_LIMIT_WRITE` | false | Enables `POST /control/high-limit` |
| `SETPOINT_MIN` / `SETPOINT_MAX` | blank | Extra clamp on top of the controller's own SP limits |
| `UPDATE_CHECK` | true | Look for a new version on GitHub every 6 h |
| `AUTO_UPDATE` / `AUTO_UPDATE_HOUR` | false / 3 | Install new versions automatically in that local hour, only when no run is in progress |
| `UPDATE_BRANCH` | main | Branch to follow |

**"Active"** means manual or timer running, profile running/held/delayed, output power > 0, or PV above `IDLE_PV_THRESHOLD`.

## Data storage & purge

- `telemetry` is partitioned **by day (UTC)**; partitions for yesterday→+2 days are created automatically and hourly.
- Purging **drops whole partitions**, which frees disk space immediately (a `DELETE` would not shrink files without `VACUUM FULL`). Today's partition is never dropped. Events older than the oldest remaining telemetry day go with it.
- If usage stays above target after all past days are gone, an error is logged – something else is filling the disk.
- If PostgreSQL runs on another host, point `DISK_CHECK_PATH` at a local mount of that disk or rely on `RETENTION_DAYS`; the check is of the Pi's filesystem.
- Long ranges are averaged into time buckets server-side (`max_points`), so the 7-day chart stays fast.

## REST API (`/api/v1`)

Authenticate with `X-API-Key: <key>` or `Authorization: Bearer <key>`. Responses are JSON.

**Choosing the oven**: add `?oven=<id>` to the URL, or `"oven": <id>` to a JSON body, on `/status`, `/telemetry`, every `/control/*`, `/profiles/*`, `/runs/current` and `/runs/next-label`. Without it the call goes to oven 1, so 2.x scripts keep working unchanged. Unknown oven → `404`; a control command to a disabled oven → `404`. On `/runs` and `/events`, `?oven=<id>` filters and no `oven` (or `oven=all`) means every oven. Oven ids are listed by `GET /ovens`. After `LOCKOUT_ATTEMPTS` consecutive bad keys an address gets `429` with `Retry-After` (see [Login security](#login-security-lock-after-failed-attempts)). Expose the Pi beyond the LAN only behind HTTPS (reverse proxy or VPN, e.g. Tailscale/WireGuard) – keys are sent in a header.

| Method & path | Body | Notes |
|---|---|---|
| `GET /health` | – | No auth. `{ok, comm_ok, db_ok, ovens, ovens_ok}`: `ok` only when every enabled oven answers and the DB is up |
| `GET /ovens` | – | Every oven: `{oven:{id,name,address,enabled}, comm_ok, state, data:{pv,sp,power,mode…}, run, units}` |
| `GET /status?oven=2` | – | One oven's live snapshot, comm/DB state, logging state |
| `GET /telemetry?oven=2&minutes=60` or `?from=ISO&to=ISO` | – | Optional `max_points` (default 1500, max 20000) |
| `GET /events?limit=100&offset=0` | – | Event log, newest first; returns `total` and `counts` per severity. Filters: `category` and `severity` (comma lists), `source`, `action`, `q` (text search incl. details), `from`, `to`, `failed=1` |
| `GET /events.csv` | – | Same filters, as CSV |
| `GET /system` | – | Disk, DB size, retention, last purge |
| `POST /system/purge` | – | Run the purge check now |
| `POST /control/mode` | `{"oven":2,"mode":"manual"\|"timer"\|"profile"\|"select"}` | Refused while a process is running |
| `POST /control/setpoint` | `{"value":150.0}` | Manual/timer SP, clamped to controller SP min/max and `.env` limits |
| `POST /control/manual` | `{"action":"start"\|"stop"}` | Requires manual mode |
| `POST /control/timer` | `{"action":"start","seconds":3600}` | Requires timer mode; seconds 1–65535 |
| `POST /control/profile` | `{"action":"run","profile":3}` | Actions: run, hold, release, next, abort, exit_hold_sp. `profile` (0–63) only with run |
| `POST /control/relay` | `{"relay":1,"on":true}` | Relays 1–4 in manual or timer mode (refused in profile mode, where they are profile events) |
| `POST /control/high-limit` | `{"value":250}` | Only if `ALLOW_HIGH_LIMIT_WRITE=true` |

Profile endpoints (reading: API key or dashboard; writing: dashboard **password** sign-in, profile writing on, no profile running):

| Method & path | Body | Notes |
|---|---|---|
| `GET /profiles` | – | Profiles in the controller (number, name), free segments, write status |
| `GET /profiles/<n>` | – | One profile with all segments |
| `POST /profiles/validate` | `{"number":5,"profile":{…}}` | Check a profile without writing |
| `PUT /profiles/<n>` | `{"profile":{…}}` | Back up, write, read back; `409` if writing is off or a profile runs, `422` with `problems` if invalid |
| `DELETE /profiles/<n>` | – | Back up, then delete |
| `GET /profiles/export` | – | All profiles as a JSON file (also stored as a backup) |
| `GET /profiles/backups`, `/profiles/backups/<id>` | – | List / download stored backups |
| `POST /profiles/restore` | `{"document":{…},"numbers":[…]}` | Write profiles from a backup file |

Parameter endpoints (`?oven=<id>`; reading and backing up: API key or dashboard; restore and delete: password session):

| Method & path | Body | Notes |
|---|---|---|
| `GET /params/catalog` | – | Every parameter: key, group, label, register, kind, options, restorable |
| `GET /params` | – | Read all values now: `{values, errors, text}` |
| `POST /params/backup` | `{"label":"…"}` | Read and store a backup |
| `GET /params/backups`, `/params/backups/<id>` | – | List / download (JSON file) |
| `DELETE /params/backups/<id>` | – | Delete a backup |
| `POST /params/compare` | `{"backup_id":n}` or `{"document":{…}}` | Saved vs live, per parameter |
| `POST /params/restore` | same + `"keys":[…]` | Write the listed parameters (idle oven, `PARAM_WRITE_ENABLED`) |

Runs endpoints (API key or dashboard login):

| Method & path | Body | Notes |
|---|---|---|
| `GET /runs?limit=50&offset=0` | – | Filters: `mode`, `profile`, `result` (running/completed/aborted/stopped/error/interrupted), `q` (label/notes), `from`, `to` |
| `GET /runs/current` | – | Run in progress (with live stats) and the pending next-run label |
| `POST /runs/next-label` | `{"label":"LOT-1234"}` | Label for the next run to start; `""` clears it |
| `GET /runs/<id>` | – | Run record + stats |
| `PATCH /runs/<id>` | `{"label":"…","notes":"…"}` | Edit label (≤ 100 chars) / notes (≤ 2000) |
| `GET /runs/<id>/telemetry?max_points=2000` | – | Samples of the run, averaged into buckets if more |
| `GET /runs/<id>.csv` | – | All samples as CSV (streamed) |

`POST /control/manual`, `/control/timer` and `/control/profile` accept an optional `"label"` on start / run. 

Settings endpoints (**dashboard login only**, API keys get `401`; writes need `X-Requested-With: p3-dashboard`):

| Method & path | Body | Notes |
|---|---|---|
| `GET /settings` | – | Field definitions + current values (DB password never returned) |
| `POST /settings` | `{"SERIAL_BAUD":9600, ...}` | Validate, write `.env`, apply live; returns changed keys |
| `GET /settings/serial-ports` | – | Detected adapters |
| `GET /settings/lockouts` | – | Current locks and failed-attempt counts |
| `POST /settings/password` | `{"current":"…","new":"…","confirm":"…"}` | Change the dashboard password; other sessions are signed out |
| `POST /settings/lockouts/unlock` | `{"scope":"ip","subject":"1.2.3.4"}` or `{"all":true}` | Clear a lock (scope `user`, `ip` or `api`) |
| `POST /settings/test-serial` | serial fields (optional) | Test with these values, current ones for anything omitted |
| `POST /settings/detect-serial` | serial fields + `address` (optional) | Baud/parity scan at that address |
| `GET /settings/ovens` | – | Oven list with live status |
| `PUT /settings/ovens` | `{"ovens":[{"id":1,"name":"…","address":1,"enabled":true},{"name":"New","address":4}]}` | Replace the list (display order). No `id` = new oven; left out = removed. Applied live |
| `POST /settings/ovens/test` | `{"address":2}` | Read one address on the bus |
| `POST /settings/ovens/scan` | `{"from":1,"to":16}` | Find controllers (≤ 64 addresses per scan) |
| `GET /settings/export?secrets=1` | – | Settings + oven list as a JSON file (with `secrets=1`: also DB password, sign-in, API keys) |
| `POST /settings/import-secrets` | `{"WEB_USERNAME","WEB_PASSWORD_HASH","API_KEYS"}` | Restore sign-in and API keys from such a file |
| `GET /settings/users` | – | Accounts (without password hashes) and roles |
| `POST /settings/users` | `{"username","name","role","password"}` | Add an account |
| `PATCH /settings/users/<name>` | any of `{"name","role","enabled","password"}` | Change / disable / reset password |
| `DELETE /settings/users/<name>` | – | Remove an account |
| `POST /settings/password` | `{"current","new","confirm"}` | Change your own password (any signed-in user) |
| `GET /settings/update` | – | Installed version/commit, available update with changelog, last result |
| `POST /settings/update/check` | – | Look on GitHub now |
| `POST /settings/update/install` | `{"confirm_runs":true}` if a run is in progress (else `409`) | Update and restart |
| `POST /settings/update/rollback` | same | Back to the version before the last update |
| `POST /settings/test-db` | DB fields (optional) | Connection test |

Errors: `400` bad input / wrong mode, `401` no or bad key, `403` control disabled, `502` controller did not respond or write-verify failed, `503` database unavailable.

```bash
KEY='scada:...'; KEY=${KEY#*:}
curl -H "X-API-Key: $KEY" http://pi:8000/api/v1/status
curl -H "X-API-Key: $KEY" -H 'Content-Type: application/json' -d '{"mode":"manual"}'   http://pi:8000/api/v1/control/mode
curl -H "X-API-Key: $KEY" -H 'Content-Type: application/json' -d '{"value":120}'       http://pi:8000/api/v1/control/setpoint
curl -H "X-API-Key: $KEY" -H 'Content-Type: application/json' -d '{"action":"start"}'  http://pi:8000/api/v1/control/manual
curl -H "X-API-Key: $KEY" -H 'Content-Type: application/json' -d '{"oven":2,"action":"run","profile":3,"label":"LOT-88"}' http://pi:8000/api/v1/control/profile
curl -H "X-API-Key: $KEY" http://pi:8000/api/v1/ovens
```

The dashboard uses the same API with its login session; cookie-authenticated writes must carry `X-Requested-With: p3-dashboard` (CSRF guard).

## Safety notes

- The serial port is opened **exclusively**. While the service runs, `python -m app.tools test-connection [address]` reports *Could not exclusively lock port*. Use **Settings → Test connection** instead, or stop the service first. This stops two programs from talking on the RS-485 bus at once.

- The Protocol 3 high-limit relay is the oven's hardware safety. This app **cannot reset a tripped high limit** (that needs the Reset key on the controller after the cause is fixed) and high-limit writes are off by default. Per the owner's manual, set the high limit 5–15° above the highest programmed setpoint, or below the product's damage temperature.
- Remote start means the oven can heat with nobody present – keep `CONTROL_ENABLED=false` where that is not acceptable.
- Settings written over Modbus are stored in the controller's non-volatile memory; avoid scripts that write the same register in a tight loop.

## Project layout

```
app/
  __init__.py     app factory, starts poller
  config.py       .env loading and validation
  registers.py    Modbus register map (edit here if addresses differ)
  controller.py   Modbus RTU client (minimalmodbus) + simulator
  ovens.py        oven list (OVENS), per-oven controller / live state / runs / profiles, ?oven= helpers
  updater.py      software update: git fetch / fast-forward, pip, import check, restart, roll back, auto window
  poller.py       one loop over the bus: polls each oven in turn, backoff for silent ovens, housekeeping
  db.py           PostgreSQL schema, partitions, queries
  purge.py        disk / retention purge
  auth.py         API key + session auth, throttling
  api.py          REST API
  settings.py     editable settings: schema, validation, .env writer, serial/DB tests
  settings_api.py settings endpoints + live apply
  profile_proto.py  E-106 2.9 profile messages, function-23 framing
  profile_sim.py    simulated profile memory (simulator + tests)
  profiles.py       profile read/validate/write/backup service
  params.py         controller parameter catalog (E-106), backup / compare / restore; params_api.py
  users.py          dashboard accounts and roles (users.json); auth.py checks them
  profiles_api.py   profile endpoints
  runs.py         run tracking (start/end detection, stats, queries)
  runs_api.py     runs endpoints, CSV export
  events.py       event categories/severity, queries, CSV, process-event detection
  lockout.py      lock after failed sign-ins / API keys, client address, local-network matching
  templates/_header.html   shared header with tabs
  templates/_userbox.html  header user / local badge
  templates/overview.html  ovens overview (static/overview.js); index.html = one oven's dashboard
  web.py          login + dashboard routes
  tools.py        gen-secret, gen-key, hash-password, test-connection
  templates/, static/
deploy/           systemd unit, install.sh, setup_db.sql
setup.sh          venv + requirements + .env bootstrap
install-service.sh  systemd service for the folder it lives in
tests/            pytest (purge policy)
wsgi.py           entry point
VERSION           app version (single source)
```
