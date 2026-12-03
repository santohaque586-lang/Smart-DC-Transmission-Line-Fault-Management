# V2.4 Release Changelog

## Technical fixes retained from earlier V2.4 passes

- Unified release version to V2.4.
- Fixed EEPROM OPEN-threshold persistence range mismatch.
- Fixed duplicated Point-B value in `CAL_SIGNATURE` serial messages.
- Corrected controlled RESTORE classification.
- Added duplicate protection for restore audit actions.
- Removed automatic `RESOLVED` transitions from startup duplicate-alert cleanup.
- Prevented late gateway acknowledgements from overwriting terminal command states.
- Reopened workflows when Arduino controlled RESTORE returns `BLOCKED_UNSAFE`.
- Required fresh/live telemetry before RESTORE.
- Protected zone calibration while a fault is latched.
- Serialized fault-alert reconciliation.

## Strict stability patch — 2026-10-01

### OPEN-threshold consistency

- Firmware and documentation now consistently use `OPEN_THRESHOLD_RATIO = 0.25`.
- Corrected stale documentation that still described a 75% threshold ratio.
- A saved EEPROM threshold is not trusted for automatic OPEN detection until fresh healthy-load calibration succeeds during the current boot.
- If healthy-load calibration fails/cancels, automatic OPEN detection is disabled for that boot instead of using a stale threshold.

### False OPEN protection

- SHORT confirmation remains **500 ms**.
- OPEN confirmation is now **2.5 s**.
- OPEN requires the same A/B zone pattern throughout confirmation.
- A transient current dip therefore cancels the OPEN candidate instead of tripping the relay.
- Zone C receives the same persistence protection; because both monitored points remain HIGH for Zone C, the longer current-only confirmation is particularly important.

### Release hygiene

- Removed Python `__pycache__` artifacts from the release archive.
- Kept the historical SQLite database out of the release.
- Kept configuration secrets out of the release.
