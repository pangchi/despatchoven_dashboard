# Changelog

All notable changes to this project are documented here. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow semantic versioning.

## [3.8.0] - 2026-12-23

### Added
- **Engineer role** between operator and administrator: everything an operator can do, plus create, edit, delete and
  restore profiles (Profiles page and `/api/v1/profiles` writes).

### Changed
- **Operators can no longer change profiles** - they still select and run them, set setpoints, start/stop and label
  runs. Give users who write profiles the Engineer role in Settings › Users.

## [3.7.0] - 2026-12-23

### Added
- **Several dashboard users with roles.** Settings › **Users** (administrators): add accounts with a user name,
  name, role and first password; change name or role; disable (signs out at once); reset password; remove.
  - Roles: **Administrator** (everything), **Operator** (run the ovens, edit/restore profiles, label runs, back up
    parameters - no Settings), **Viewer** (look only).
  - The `.env` account stays as the built-in administrator: always there, can't be removed or demoted, works with
    the database down. Other accounts are stored in `users.json` next to `.env` (mode 600, git-ignored).
  - **Account page** (click your name): your role and **change your own password** - for every user.
  - Header shows the role tag for operators and viewers; Settings is locked (🔒) for non-administrators and shows
    "This page needs an administrator"; the profile editor and Parameters page enable writing by role.
  - Every action is logged as `web:<user name>`; `user_created`, `user_updated`, `user_deleted` events; sign-ins
    record the role.
  - A full settings backup (with passwords & API keys) includes the user list and can restore it.
  - API: `GET/POST /api/v1/settings/users`, `PATCH/DELETE /api/v1/settings/users/<name>`;
    `POST /api/v1/settings/password` now works for every signed-in user (own password).

### Changed
- Sign-in looks up the user name among all accounts (unknown names still take the same time to reject); lockouts
  count per account and per address as before.
- Profile writes need an operator or administrator; parameter restore, Settings, users and updates need an
  administrator.

## [3.6.1] - 2026-12-22

### Added
- Run page: a legend under the **Events & relays** lanes with each event's name and what it does (e.g. "E3 N2 purge –
  high-flow nitrogen purge valve: displaces oxygen before heating"), and what the relay lanes R1–R5 show.
  The descriptions are shared with the profile editor's legend (one list in `chart.js`).

## [3.6.0] - 2026-12-22

### Added
- **Run log records events and relays.**
  - Telemetry gets `event_bits`: the profile events 1-5 programmed for the active segment (from the profile
    stored in the controller - read once in the background when a run starts if the app doesn't know it yet;
    the controller has no register for them). The relay outputs (`relay_bits`) were already logged.
  - The event log (and so each run's event list) gets **events_changed** ("Segment 4: event 3 (N2 purge),
    event 4 (N2 maintain) on · event 1 (Cooling) off") and **relays_changed** ("relay 3, relay 4 on").
  - The run page shows an **Events & relays** chart under the trend: one lane per event (with its name from
    Settings › Profile events) and per relay, lined up with the temperature chart.
  - Run CSV export: `event_bits` plus one column per event and relay (`event_1` … `event_5`, `relay_1` …
    `relay_5`, 1 = on).
- The simulator switches relays 1-5 with the running segment's events.

## [3.5.1] - 2026-12-22

### Changed
- Default event 2 name is now **Unused** (was "End of cycle"): on a standard LCC/LCD1-16 relay 2 is not connected
  (Despatch manual C-244, Table 13 "Relay Assignments"). Defaults: `Cooling|Unused|N2 purge|N2 maintain|End of cycle / door`.
  Only affects installations that have not set their own names in Settings › Profile events.

## [3.5.0] - 2026-12-22

### Added
- **Event legend in the profile editor**: under the segments, what events 1-5 do - by default 1 Cooling,
  2 End of cycle, 3 N₂ purge, 4 N₂ maintain, 5 End of cycle / door, each with a short description - plus how
  events behave (on for the whole segment; kept after an End segment only with "Control off, keep events" or
  "Hold last setpoint"). Each event checkbox has the same text as a tooltip.
- Settings › **Profile events** › *Event names* (`EVENT_NAMES`, "|"-separated) to match how your ovens are
  wired. Standard names keep their description; other names are shown as typed.

## [3.4.4] - 2026-12-22

### Fixed
- **Profiles showed the first segment twice, and every save added another copy of it to the controller.**
  E-106 does not say clearly whether segment numbers start at 0 or 1, so the app probed by reading segment 0 and
  took "it answered" as "numbering starts at 0". A real Protocol 3 starts at 1 but answers a read of segment 0 with
  segment 1, so the first segment was read twice; saving wrote that phantom copy back as a real segment (the
  read-back then reported "segments: wrote 5, read 6"). Numbering now starts at 1 (E-106 2.9.5.4) unless segments
  0 and 1 read back as different segments. The same mistake had also put an extra first segment into the profile
  map and into profile backups taken by this version.
- The simulator now answers segment 0 with segment 1 like the real controller; a test reproduces the old fault.

**After updating:** open each profile you saved with 3.x and remove repeated copies of its first segment, then
save (the read-back now verifies). Profile backups made with 3.x carry the same extra first segment - check them
before restoring.

## [3.4.3] - 2026-12-22

### Fixed
- **"read-back did NOT match" after saving a profile** on a real Protocol 3. The check compared every field the
  controller sends back, including ones E-106 marks as unused ("Null": a dwell's or end's target, a step's time,
  the start day/time when the profile starts straight away, the recovery time when not used, auto-hold values when
  auto-hold is off). The controller may store anything there. Only the fields that are used are compared now.
- When a read-back really differs, the message now says exactly what, e.g. "segment 3 (ramp_time) b: wrote 150,
  read 140" (also in the event log as `differences`).
- **Deleting or inserting a segment now keeps loops pointing at the same segment**: a loop's "go to segment"
  number is shifted with the segments, so a loop after the change still repeats the right part.

## [3.4.2] - 2026-12-22

### Fixed
- **Saving a profile failed with "controller refused: start day invalid"** (0xF004) on a real Protocol 3. For
  profiles that start straight away or after a delay the app sent start day 0; the controller checks the day
  whatever the start type and only accepts 1-11. A profile now keeps the day it had, or gets 11 (all week) when
  the day is not used - also for profiles restored from older backup files. The simulator now refuses day 0 the
  same way, so this is covered by tests.

## [3.4.1] - 2026-12-22

### Fixed
- **Profile map empty when a profile was started.** The map needs the profile's segments; reading them from the
  controller at the start of a run can fail (the controller is busy, or refuses while running), and the page then
  gave up for good with an empty chart. Now:
  - the dashboard reads the selected profile while the oven is still idle in profile mode, so it is ready at the start;
  - the server remembers every profile it has read or written and uses that copy while the profile runs (a running
    profile cannot be changed), and if the controller won't answer it uses the newest stored profile backup
    (`GET /api/v1/profiles/<n>/plan`);
  - a failed read is retried every 20 s, the note above the map says what is happening ("reading the profile…",
    "plan from backup #…", or the controller's error), and the measured PV/SP is drawn in the meantime.
- The map redraws after the window is resized.

## [3.4.0] - 2026-12-22

### Added
- **Profile map** on the dashboard while a profile runs: one chart with the measured PV, SP and high-limit PV since
  the run started, a "now" line, and the planned setpoint (dashed) for the rest of the profile, with segment bands,
  segment numbers and held periods. The plan comes from the profile stored in the controller, starts at the
  controller's current position (segment and time in segment, loops followed) and is scaled to end at the
  controller's estimated finish. The note above the map shows how far the run is behind or ahead of the original
  plan. Refreshes every 15 s and on every segment change.
- `profilePlan()` in `chart.js` (shared planner) and a dashed "planned" series and "now" marker in the trend chart.

## [3.3.0] - 2026-12-21

### Added
- **Parameters tab – controller configuration backup.** Reads 112 configuration values per oven (process and
  high-limit input, setpoint limits, PID and power limits, tuning, alarms 1-5, high-limit alarm, relay and linear
  output usage, power-fail recovery, data recorder, display; communication settings for reference) from E-106.
  - *Back up now* with a label; the last 100 backups per oven are kept; download as JSON.
  - *Compare* a backup or an uploaded file with the controller: saved vs now, differences highlighted.
  - *Restore selected* writes ticked values in a safe order (input configuration first) and verifies each one.
    Needs a password sign-in, the new *Parameter restore* setting (`PARAM_WRITE_ENABLED`, off by default) and an
    idle oven. A "before restore" backup is taken first so it can be undone. High-limit values also need
    `ALLOW_HIGH_LIMIT_WRITE`; communication settings are never restored.
  - Copy settings between ovens: download from one, *Compare with a file…* on another.
  - API: `/api/v1/params` (catalog, read, backup, backups, compare, restore). Events `params_backup`,
    `params_restored`, `params_backup_deleted`.
  - The simulator has realistic parameter values and refuses the cool-only ones, like a heat-only controller.
- **Dashboard settings backup** – Settings › *Back up & restore these settings*: download all settings and the oven
  list (optionally with passwords and API keys); load a file to fill the form for review before *Save & apply*;
  restore sign-in and API keys from a full file. API `GET /api/v1/settings/export`, `POST …/import-secrets`.

## [3.2.0] - 2026-12-21

### Added
- **Software update from the UI** – Settings › Software update: installed version and commit, *Check now*, the
  CHANGELOG of what's new, **Update to vX** and **Roll back**. The header shows "update x.y.z" when one is available.
  - Update = `git merge --ff-only origin/main`, `pip install -r requirements.txt` only if it changed, an import check
    of the new code in a separate process, then a restart (systemd brings the app back in about 10 s; the page
    reloads itself). A failed pip or import check rolls the folder back and does not restart.
  - Refuses when files were changed on the Pi; asks for confirmation while a run is in progress.
  - Settings: *Check for updates* (every 6 h, on), *Install updates automatically* (off) and *Automatic update hour*
    (default 3 = 03:00-04:00); automatic installs only happen when no oven has a run in progress.
  - API: `GET /api/v1/settings/update`, `POST …/update/check`, `…/update/install`, `…/update/rollback`
    (password session only).
  - Events: `update_available`, `update_installed`, `update_completed`, `update_failed`, `update_rolled_back`.
- README: one-time steps to turn an installed folder into a git copy.

### Fixed
- `.gitignore` now also covers `.env.bak` (holds the previous settings, including secrets).

## [3.1.0] - 2026-12-21

### Added
- **Profile progress on the dashboard**: while a profile runs, the Run card shows a progress bar for the profile
  (elapsed, remaining, estimated finish time) and one for the current segment ("Segment 3 of 6 · dwell": elapsed,
  remaining, when it ends). Held profiles show "paused" and the total time held; a start delay is added to the finish.
- The ovens overview cards show the % done and "ends ~hh:mm".
- `data.timing` in `/api/v1/status` and `/api/v1/ovens`: the controller's profile/segment elapsed and remaining
  seconds, hold time, start delay, plus `progress`, `segment_progress`, `eta`, `segment_eta`.

### Changed
- The controller's profile timing registers (8235-8239, and 8233 while delayed) are read as one block, only while
  a profile is active. A controller that refuses the block read is read register by register instead.
- The simulator reports profile and segment timing and hold time.

## [3.0.1] - 2026-12-21

### Fixed
- **Profiles page failed while a profile was running** with "controller: unexpected response 0xF015". A real
  Protocol 3 refuses the "segments remaining" request (SR) with error code 0x15 while a profile runs; that code is not
  listed in E-106, so it was not recognised. The profile list and the profiles now load as normal; the
  segment-memory bar reads "segment memory can't be read while a profile is running" instead.
- Any 0xF0 + code reply is now reported as a controller refusal with its code (e.g. "error 0x15 (not listed in
  E-106 …)") rather than "unexpected response".
- The simulator refuses SR the same way while a profile runs, so this is covered by tests.

## [3.0.0] - 2026-11-27

### Added
- **Several ovens on one RS-485 bus.** Each Protocol 3 has its own Modbus address; port, baud and parity are shared.
  - **Settings › Ovens on the bus**: add, rename, re-address, enable/disable, reorder and remove ovens; **Test** an
    address; **Scan bus** for controllers (with an *Add* button). Applied live; stored in `.env` as `OVENS`.
  - **Dashboard**: ovens overview with a card per oven (PV, SP, power, mode, current run and label, alarm flags,
    2-hour trend); click through to the full per-oven dashboard at `/oven/<id>`, with pills to switch ovens.
    With one oven the Dashboard is unchanged.
  - **Profiles**: oven selector; reads, writes, backups and restores go to the selected oven. Restoring one oven's
    backup onto another copies its profiles.
  - **Runs / Events**: *Oven* filter (or all) and an Oven column; CSV exports name the oven.
  - **API**: `?oven=<id>` or `"oven": <id>` on status, telemetry, control, profile and current-run calls (default
    oven 1, so 2.x clients keep working); `GET /api/v1/ovens` overview; `/health` reports `ovens` and `ovens_ok`;
    `/settings/ovens` (GET/PUT), `/settings/ovens/test`, `/settings/ovens/scan`.
  - `tools/virtual_controller.py` answers several addresses (`… 19200 N 1,2,3`), each its own simulated oven.
  - `python -m app.tools test-connection [address]`.

### Changed
- One poll loop reads the enabled ovens in turn over one shared, locked serial port. A silent oven is retried with
  growing gaps (up to 30 s) so it does not slow the others, and a no-answer error no longer closes the shared port
  (only real port errors reopen it).
- Database: `oven_id` on telemetry, runs, events (NULL for events not about one oven) and profile backups;
  next-run labels are kept per oven. **Upgrade from 2.x is automatic**: existing rows become oven 1.
- Settings: the serial section is now "RS-485 bus"; *Modbus address* moved to the Ovens list, and *Test connection* /
  *Auto-detect* ask which oven to use.

## [2.2.0] - 2026-11-26

### Changed
- **Profiles page reads every profile from the oven when it opens**: the profile selected on the oven (or the
  first one, or `?n=`) opens straight away while the rest load, with progress and a "read at" time. The list shows
  segment count and run time per profile; switching is instant from the cache; ↻ re-reads all; saves, deletes
  and restores refresh only the affected profiles.
- Revert returns to the latest copy read from the oven.

### Added
- Before overwriting an existing profile, the editor re-reads it and asks if it was changed on the controller
  since it was loaded (protects keypad edits).

## [2.1.0] - 2026-11-26

### Changed
- **Tab navigation**: one shared header on every page with tabs Dashboard · Profiles · Runs · Events · Settings,
  replacing the different button sets per page. The active tab is underlined; the run detail page highlights Runs
  and has a "← All runs" link. Settings shows 🔒 for passwordless local users.
- The SIMULATOR badge shows on every page.
- Phones: tabs on their own row (scrolls sideways if needed), controller status shown as a coloured dot,
  version and DB tag hidden below 480 px.

## [2.0.0] - 2026-11-21

### Added
- **Profile editor** (`/profiles`): list profiles and segment-memory use; edit profile settings (name, cycles, start
  trigger, power-fail recovery, abort action) and segments (ramp time/rate, step, dwell, hold, loop, join, end,
  repeat-then-end) with auto-hold and events 1–5. Move, insert and delete segments; live server-side validation;
  setpoint preview with loops expanded; copy, delete, download, run.
- Profile protocol per E-106 V2 section 2.9: CP/WP/EP/WS/IS/ES/DP/DS/SR/RP/RS/PN/PS messages via function 23 on
  register 8198, sent as raw RTU frames on the app's own serial port. Read commands are retried; changing commands
  are never resent.
- Write safety: `PROFILE_WRITE_ENABLED` (off by default, in Settings), password sign-in only, refused while a
  profile is running/held/delayed, automatic backup before every change, delete-then-rewrite (WP keeps old
  segments), read-back verification, automatic roll-back if writing fails part-way.
- Profile backups (`profile_backups` table, newest 500): Back up all (JSON download), backup list with download and
  restore, restore from file.
- Detection of E-106 ambiguities: segment numbering base (0/1) and the read-segment reply length (12/11 registers;
  when events can't be read, existing profiles are not rewritten).
- Events: `profile_saved`, `profile_save_failed`, `profile_deleted`, `profile_backup`, `profile_restored`.
- Simulator: profile memory following the E-106 rules (seeded with two demo profiles) and runs of stored profiles
  (`P3_SIM_SPEED`); the virtual RS-485 test slave answers function 23.
- README: first-test checklist for the real oven.
- Tests for message layouts, response decoding, validation, read/write/rollback, both numbering variants, and the
  short reply.

### Fixed
- **Alarm status registers 2–5 were mapped to the wrong alarm blocks** (now 6148/6164/6180/6196/6212 for alarms 1–5,
  checked against E-106).
- Relay commands are refused in profile mode (registers 8249–8252 are read-only profile events there).
- Baud rates limited to those the controller supports (4800–115200); Modbus address range 1–255.
- The preview chart no longer breaks lines between widely spaced points.

### Changed
- Every register address re-checked against the E-106 V2 manual.

## [1.8.0] - 2026-11-20

### Added
- **Change password** card on the Settings page: current password plus the new one twice, live length and match
  hints, and a Show toggle. The new hash is written to `.env` (backup kept) and applied immediately.
- Changing the password **signs out every other browser**, while the one that made the change stays signed in
  (each session stores a fingerprint of the password hash).
- New-password rules: at least 8 characters, different from the current one, not the user name, not a repeated
  character.
- A wrong current password counts toward the sign-in lockout; locked attempts get `429`.
- Events `password_changed` and `password_change_failed` (Access category).
- API: `POST /api/v1/settings/password` (dashboard password session only).

### Changed
- Sessions created before 1.8.0 have no password fingerprint and must sign in once more after the update.

## [1.7.0] - 2026-11-20

### Added
- **Dashboard without password on trusted networks** (optional, off by default):
  - `LOCAL_NETWORKS` takes `localhost`, CIDRs and single IPs; `LOCAL_ACCESS` is `control` or `view`;
    `ALLOWED_HOSTS` adds extra host names. All are editable in Settings → Login security.
  - Passwordless users get a green **Local · <address>** badge with a **Sign in** button. In view-only mode the control
    panel and label editing are hidden, and commands are refused with 403.
  - Settings always need a password sign-in; the login page explains why when redirected there.
  - Events: `local_access` (once per address per hour). Commands are logged as `local:<address>`.
- Safeguards: forwarded requests are never local unless `TRUST_PROXY` is on; a host-name check blocks DNS rebinding;
  the cross-site header check still applies; `0.0.0.0/0` and `::/0` are refused.
- Unit tests for network matching, host check and validation.

## [1.6.0] - 2026-11-20

### Added
- **Lock after consecutive failed attempts**: counted per dashboard account, per address signing in, and per address
  using API keys (kept separate). Default 5 attempts; the first lock lasts 2 min and each further lock doubles, up to
  60 min; counts reset on success and after 24 h without failures. All of this is configurable (`LOCKOUT_*`) in
  `.env` or on the Settings page.
- Locks are stored in PostgreSQL (`auth_lockouts`) and survive restarts, with an in-memory fallback while the
  database is down.
- Login page shows how long sign-in is locked, and warns when 2 or fewer attempts are left. Locked API requests get
  `429` with `Retry-After`.
- Settings → **Login security**: limits, a list of current locks and failing addresses, Unlock / Reset / Unlock all
  (`/api/v1/settings/lockouts`, dashboard login only).
- CLI on the Pi: `python -m app.tools lockouts` and `unlock [all | user <name> | ip <addr> | api <addr>]`, for when
  you lock yourself out.
- Events: `login_locked` / `api_locked` (alarm), `login_unlocked`, and attempts left on `login_failed` /
  `api_key_rejected`.
- `TRUST_PROXY` setting.
- Unit tests for the lockout policy and client-address handling.

### Changed
- **Security fix:** `X-Real-IP` / `X-Forwarded-For` were trusted from any client, so a fake address on every attempt
  avoided the old block. They are now ignored unless `TRUST_PROXY=true`.
- Replaced the in-memory "10 failures in 5 min per IP" throttle, which was cleared on every restart.
- The password hash is checked even for a wrong username, so response time no longer reveals valid usernames.
- A dashboard session is no longer blocked because its address has failed API-key attempts.

## [1.5.0] - 2026-11-19

### Added
- **Event log page** (`/events`): severity chips with counts, category chips, text search (including event details),
  source, date/time range, failures only, paging, live updates with highlighted new rows, expandable raw detail,
  links to runs, filters kept in the URL, **CSV export**; stacked card layout on phones. Linked from the dashboard
  header and its Recent events panel.
- **Process events** detected from the controller: alarm 1–5 on/off, high limit tripped/reset, control and
  high-limit thermocouple open/OK, and mode change, setpoint change, profile hold/resume and segment change made at
  the controller. States already abnormal at monitor start are logged once. Changes made through this app are not
  logged twice.
- **Access events**: sign-out, failed sign-in (username tried, IP), sign-in blocked after repeated failures, and
  rejected API key (IP and path; the key is never stored).
- Every event has a `category` (control / process / run / settings / access / system) and a `severity`
  (info / warning / alarm). Existing events are classified when the database upgrades.
- API: `/api/v1/events` gains `offset`, `category`, `severity`, `source`, `action`, `q` and `failed` filters, plus
  `total` and per-severity `counts`; new `/api/v1/events.csv`.
- Plain-language event text shared by the dashboard, run page and event log.
- Simulator: `P3_SIM_ALARM1` raises alarm 1 above a PV, for testing.
- Unit tests for event detection and classification.

### Changed
- `run_ended` is a warning only for aborted, error or interrupted runs; normal stops are info.

## [1.4.1] - 2026-11-13

### Added
- `VERSION` file as the single source of the app version.
- Version shown in every page header, on the login page, in the dashboard System panel and on the Settings page.
- `version` in `/api/v1/health`, `/status` and `/system`, plus an `X-App-Version` header on every response.
- `python -m app.tools version`; `setup.sh` and `install-service.sh` print the version they install.

### Changed
- Static files carry `?v=<version>`, so browsers pick up new JS/CSS right after an update.
- Header wraps on narrow screens, and the username is hidden below 480 px wide.

## [1.4.0] - 2026-11-12

### Added
- **Per-run logging.** Every profile, manual and timer run gets a record in the new `runs` table, and every telemetry
  row carries `run_id`. Each record holds start/end, result (completed / aborted / stopped / error / interrupted),
  profile number, who started it, label, notes and stats: PV min/max/avg, max SP, max PV − SP while running,
  high-limit PV max, average power, alarms, high-limit trip, thermocouple break, hold time and last segment.
- Runs survive a monitor restart: the same run resumes if the controller is still running it; otherwise it is closed
  as `interrupted` at its last sample with an approximate end time.
- Lot/batch labels: set the label for the next run from the dashboard or `POST /api/v1/runs/next-label` (persisted
  in the new `app_state` table), pass `"label"` with a start command, or edit it later.
- **Runs** page (search, filters, paging) and **run detail** page (stats, chart with segment bands and hold shading,
  label/notes editing, events during the run, CSV download, live while running).
- Current-run card on the dashboard (running run with elapsed time, or the next-run label).
- API: `/api/v1/runs`, `/runs/current`, `/runs/next-label`, `/runs/<id>` (GET/PATCH), `/runs/<id>/telemetry`,
  `/runs/<id>.csv`; `/events` accepts `from`/`to`.
- Unit tests for run start/end classification.

### Changed
- Run start/end always forces a telemetry row, so the first and last state of every run is captured.
- Chart drawing moved to a shared `static/chart.js` (dashboard and run pages).
- Simulator: `P3_SIM_SEGMENT_S` sets the demo profile segment length; holds keep the profile setpoint.
- Dashboard: the process-value tile no longer wraps its unit onto a second line.

### Upgrade notes
- The schema upgrades itself on start (`ALTER TABLE telemetry ADD COLUMN run_id`, new `runs` and `app_state`
  tables). Telemetry logged before this version has no run.

## [1.3.0] - 2026-11-12

### Added
- **Settings page** (`/settings`, linked from the dashboard header) for the controller connection, database,
  sampling, storage/purge and control limits. Saves to `.env` (comments and order kept, `.env.bak` backup,
  atomic write, `chmod 600`) and applies changes live, with no restart.
- Serial tools: adapter dropdown (`/dev/serial/by-id` first), **Test connection** and **Auto-detect baud / parity**
  (scans 1200–115200 × N/E/O at the configured address).
- **Test database** button. A new database is connected and its schema created before settings are saved;
  if that fails, nothing is written.
- Settings endpoints under `/api/v1/settings` (dashboard login only; API keys are refused).
- Audit log entries for settings tests and saves (DB password masked).
- Unit tests for settings validation and `.env` writing.

### Changed
- The app starts even when PostgreSQL is unreachable: the dashboard shows the DB error, data endpoints return `503`,
  and the connection is retried every 30 s, so database settings can be fixed from the UI.
- The serial port is opened with its own fully configured `serial.Serial` object and an exclusive lock,
  instead of minimalmodbus's shared per-device cache. Reconnecting with different settings no longer inherits
  a stale configuration, and a second program can no longer share the RS-485 port.
- Auto-detect skips baud/parity combinations the adapter cannot set, instead of aborting the scan.
- The poller can pause between polls (used by tests and live apply); `/status` reports `paused`.

## [1.2.0] - 2026-11-12

### Added
- `install-service.sh`: installs the app as a systemd service from the folder it lives in (e.g.
  `/opt/oven-dashboard`) using the existing venv and `.env`. Options `--port`, `--user` (creates a system user
  if missing), `--name`, `--no-start`, `--dry-run`, `--uninstall`. Adds the user to `dialout`, fixes
  ownership and `.env` permissions, waits for PostgreSQL when it is local, checks `/api/v1/health` after
  start and prints the journal if the service fails. Safe to re-run.

### Changed
- README: the service section now uses `install-service.sh`; `deploy/install.sh` is documented as the older
  all-in-one route.

## [1.1.2] - 2026-11-11

### Changed
- `setup.sh` skips piwheels by default on 64-bit Pi OS (aarch64). pip was still fetching some files from
  piwheels alongside PyPI and stalling on dropped connections. New `--piwheels` flag keeps it.
  32-bit Pi OS is unchanged.

## [1.1.1] - 2026-11-11

### Added
- `setup.sh --pypi-only`: ignore `/etc/pip.conf` (piwheels) and install from pypi.org only.
- `setup.sh --wheels DIR`: offline install from a folder of wheels; on failure the script prints the
  matching `pip download` command for the Pi's architecture and Python version.
- `setup.sh --upgrade-pip`: opt-in pip self-upgrade.

### Changed
- pip runs with a 60 s timeout and 10 retries (overridable via `PIP_DEFAULT_TIMEOUT` / `PIP_RETRIES`).
- When the install fails with piwheels configured on 64-bit Pi OS, it retries automatically from pypi.org.
- The pip self-upgrade is no longer done by default; one less download over a flaky link.
- Network failures print diagnostics (PyPI/piwheels reachability, clock, proxy) instead of a generic error.

## [1.1.0] - 2026-11-11

### Added
- `setup.sh`: creates the virtual environment, installs `requirements.txt`, verifies imports and creates `.env`
  from `.env.example` with generated `SECRET_KEY`, API key, dashboard password hash and `DB_PASSWORD`.
  Options `--yes`, `--simulator`, `--dev`, `--recreate`; `PYTHON` / `VENV_DIR` overrides; safe to re-run.
- Auto-detects a single USB serial adapter and sets `SERIAL_PORT` to its `/dev/serial/by-id/` path.

### Changed
- `/api/v1/health` reports `db_ok: true` right after startup instead of waiting for the first logged row.

## [1.0.0] - 2026-11-06

### Added
- Modbus RTU client for the Despatch Protocol 3 over RS-485 (minimalmodbus), with retries, write read-back
  verification and automatic port reopen after comm loss.
- Register map (`app/registers.py`) from the Protocol 3 Modbus Communications manual (E-106), 1-decimal format.
- Background poller with live snapshot and adaptive DB logging: active / idle rates, immediate logging on
  state changes, idle hold-off and optional PV threshold.
- PostgreSQL storage: `telemetry` partitioned by day, `events` audit table; schema and partitions created automatically.
- Disk-pressure purge (drop oldest daily partitions above 80 % until 75 %), optional retention in days,
  manual trigger via API.
- REST API v1 with API-key auth (`X-API-Key` / Bearer), named keys recorded in the audit log, failed-attempt throttling.
- Control endpoints: mode, setpoint (clamped to controller and `.env` limits), manual, timer, profile, relays,
  high limit (disabled by default).
- Web dashboard with session login, live tiles, alarm flags, trend chart with server-side downsampling,
  controls, system/disk panel and recent events; light/dark and mobile layouts, no external CDN.
- Oven simulator (`SERIAL_PORT=SIMULATOR`) for development without hardware.
- Helper CLI: `gen-secret`, `gen-key`, `hash-password`, `test-connection`.
- Deployment: systemd unit (single gunicorn worker), `install.sh`, `setup_db.sql`, `.env.example`.
- Unit tests for the purge policy.
