# Smart Fault Industry V2.4 — Release Audit

## Scope

This release was audited across the Arduino firmware, Flask server, edge gateway, web UI, configuration, documentation, and bundled database state.

## Fixed issues

### 1. Version mismatch — FIXED
The archive contained V2.4 firmware but V2.1 release/version documents. All release documents now identify V2.4.

### 2. EEPROM OPEN-threshold persistence mismatch — FIXED
The runtime firmware could learn/store 0.25–1.20 A, while the EEPROM loader previously accepted only 0.20–0.45 A. A learned value above 0.45 A could therefore revert after reboot.

V2.4 uses one authoritative range:

- Default: 0.25 A
- Minimum: 0.25 A
- Maximum: 1.20 A

The EEPROM loader uses the same runtime bounds.

### 3. OPEN-threshold calibration documentation mismatch — FIXED
Documentation previously described the threshold as being learned from the isolated ACS712 noise floor. The firmware actually energizes the healthy prototype load after zero calibration and derives the threshold from healthy operating current.

The documentation now matches the implementation.

### 4. Duplicate Point-B serial field — FIXED
`CAL_SIGNATURE` previously emitted Point B twice. The V2.4 serial message now contains:

`CAL_SIGNATURE|ZONE|A|B|CURRENT`

with each measurement represented once.

### 5. Controlled RESTORE classification edge case — FIXED
A restore attempt with a LOW monitored point and sub-short current could fall into the wrong classification branch. V2.4 uses:

- Current >= 1.50 A → SHORT
- Either monitored point LOW or current below learned threshold → OPEN
- Only both points HIGH plus learned threshold <= current <= 1.50 A → NORMAL / keep power ON

### 6. Restore audit attribution — FIXED
The server previously attached a completed restore action to the latest resolved fault without considering whether a later manual emergency trip had occurred. V2.4 prevents a manual-trip restore from being attributed to an unrelated historical fault and prevents duplicate restore actions for the same fault.

### 7. Role naming — FIXED
The application role is `manager`, not `Transmission Manager`. Documentation and UI terminology are unified to:

- Admin
- Manager
- Technician
- Viewer

### 8. Configuration secret exposure — FIXED
The supplied archive contained real-looking `SECRET_KEY` and `EDGE_DEVICE_TOKEN` values. The release `config.env` contains placeholders only.

Generate new secrets before use.

### 9. Historical database contamination — FIXED
The supplied `app.db` contained earlier test measurements whose values did not match the current V2.4 thresholds/logic. The database is intentionally excluded from the final release. The server creates a clean database on first start.

Those historical measurements must not be presented as V2.4 validation results.

### 10. Development artifacts — CLEANED
The final package excludes:

- `.venv`
- Python `__pycache__`
- Python bytecode
- historical SQLite database

## Automated verification

`tools/verify_release.py` checks release version, threshold consistency, serial output structure, restore logic markers, documentation terminology, configuration placeholders, Python syntax, and clean-database behavior.

The final release passed all automated checks during packaging.

## Hardware verification still required

Software/static review cannot prove physical electrical behavior. Before using the release for your final demonstration or research measurements, run `docs/TEST_PLAN.md` with the actual V2.4 firmware and hardware.

In particular, record fresh V2.4 measurements for:

- Healthy current and learned OPEN threshold
- Zone A OPEN
- Zone B OPEN
- Zone C OPEN
- Zone A SHORT
- Zone B SHORT
- Zone C SHORT
- Restore with healthy line
- Failed restore with fault still present
- Relay trip timing
- False-positive/false-negative observations

For the research paper, preserve the firmware version, calibration values, test conditions, and exported CSV alongside the measured results.

## 2026-10-01 — Fault lifecycle deep audit

### Critical bug fixed
The previous server startup routine `cleanup_duplicate_alerts()` converted duplicate active alerts (`NEW`/`ACKNOWLEDGED`) directly to `RESOLVED` with `resolved_by=SYSTEM_CLEANUP`. This violated the documented workflow:

`DETECTED -> ASSIGNED -> TECHNICIAN ACK -> PHYSICAL REPAIR -> TECHNICIAN RESOLVED -> ADMIN/MANAGER RESTORE`

It could therefore make the dashboard show a completed/repaired fault without any technician action, particularly after a server restart or when duplicate active rows existed for one zone.

The cleanup routine now performs an audit-only operation. It records `DUPLICATE_ACTIVE_ALERT_DETECTED` and leaves every active alert in its existing state. Only the authenticated assigned-technician `/api/alerts/<id>/resolve` workflow can set an alert to `RESOLVED`.

### Command lifecycle hardening
The Edge Gateway transport-level `SENT` update can no longer overwrite a command that has already reached `COMPLETED` or `FAILED`. Command acknowledgements may also identify the command row explicitly, reducing ambiguity when identical commands are queued.

### Dashboard wording
When there are no active alerts while the relay is still physically tripped, the dashboard now says `FAULT WORKFLOW COMPLETE — POWER REMAINS OFF` rather than implying that the software itself repaired the physical fault.

### Verification
The release verification script now checks the alert-lifecycle invariant, command terminal-state protection, Python syntax, version consistency, configuration safety, and absence of historical test database/bytecode artifacts.


## 2026-10-01 — False "workflow complete" / missing-active-alert deep audit

### Critical UI bug fixed
The dashboard previously displayed `FAULT WORKFLOW COMPLETE — POWER REMAINS OFF` whenever there were no active alert rows and the relay was `TRIPPED`. That condition did **not** prove that a technician had acknowledged and resolved the fault. A missing alert row could therefore be presented as a completed technician workflow.

The dashboard now distinguishes three cases:

1. **Technician-resolved fault exists** → workflow complete, waiting for controlled restore.
2. **Relay is tripped with an OPEN/SHORT cause but no technician resolution exists** → `FAULT ACTIVE — TECHNICIAN ACTION REQUIRED`.
3. **Relay is tripped but no fault workflow record exists** → `PROTECTION ACTIVE — WORKFLOW RECORD MISSING`.

### Critical backend invariant fixed
Fault telemetry is now reconciled on every genuine OPEN/SHORT sample instead of only when the telemetry state changes. If the Arduino reports a real tripped OPEN/SHORT condition and no active workflow exists, the server recreates the required `NEW` alert automatically.

A RESOLVED alert suppresses recreation only when:

- it contains an explicit `TECHNICIAN_RESOLVED` action, and
- it has not received `POWER_RESTORE_COMPLETED`.

A historical RESOLVED row alone can therefore never make a current fault appear repaired.

### Database-write hardening
Repeated telemetry no longer updates the same alert unnecessarily every 350 ms. Alert measurements are written only when relevant values change.

### Regression coverage
The release now includes `tools/test_alert_lifecycle.py`, covering:

- fault creates an active alert;
- repeated telemetry does not duplicate alerts;
- only explicit technician resolution suppresses recreation while awaiting restore;
- a post-restore tripped fault creates a new alert; and
- duplicate cleanup never resolves an alert automatically.

## 2026-10-01 — Strict second-pass audit

### 11. Restore failure could leave a technician-resolved fault looking complete — FIXED
A technician RESOLVED action is not electrical proof that the repaired circuit is safe. Previously, an Arduino `BLOCKED_UNSAFE` restore result left the alert in `RESOLVED`, so the UI could continue to describe the workflow as complete while the controlled restore had actually failed.

V2.4 now reopens the same alert to `ACKNOWLEDGED` after an Arduino `BLOCKED_UNSAFE` restore result and records `RESTORE_FAILED_REOPENED`. The technician must inspect the fault again and explicitly resolve it before another restore attempt.

Transport-level command failures are not treated as physical restore failures; only the Arduino's explicit `BLOCKED_UNSAFE` result reopens the fault.

### 12. Stale/offline telemetry could authorize RESTORE — FIXED
RESTORE now requires fresh Arduino telemetry (less than six seconds old) and a live gateway/Arduino connection. This prevents a stale `TRIPPED` flag from being used to authorize a physical re-energization attempt after communications have failed.

### 13. Zone calibration could bypass a manual trip or pending restore — FIXED
Zone calibration energizes the prototype. The server now requires fresh telemetry, relay `ON`, and `NORMAL` status before queuing calibration. Firmware also refuses calibration while a fault is latched. This prevents calibration from silently overriding an emergency trip or a technician-resolved fault waiting for controlled restore.

### 14. Concurrent telemetry could create duplicate active alerts — HARDENED
The server now serializes fault-alert reconciliation with a SQLite `BEGIN IMMEDIATE` transaction and uses a partial unique index (`idx_alerts_one_active_per_zone`) on clean databases. This prevents simultaneous telemetry requests from both observing an empty active state and inserting duplicate active workflow records.

### 15. Regression test path — FIXED
`tools/test_alert_lifecycle.py` previously assumed it was launched from the `server` directory and could fail with `ModuleNotFoundError: app` when run from the project root. The test now resolves the server directory relative to its own file location.

The container used for this audit does not include the project's Flask dependency set and has no network access to install it, so the runtime Flask regression test could not be executed here. Python AST/syntax verification and source-level release checks were executed successfully. Run the regression test after the project's BAT setup creates its `.venv`.
