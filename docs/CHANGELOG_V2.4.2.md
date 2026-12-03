# V2.4.2 Restore-State Recovery Changelog

## Issue addressed
The dashboard could continue showing “A restore command is already in progress” when a previous restore command had become stale, or when the Arduino physically changed power state but the command acknowledgement was lost.

## Fixes
- Added stale in-flight restore recovery at the restore API boundary.
- Added telemetry-based command reconciliation:
  - `relay=ON + status=NORMAL` confirms successful restore after a short minimum age.
  - `relay=TRIPPED + OPEN/SHORT` for a sustained period confirms a blocked restore.
- Existing 12-second ACK watchdog remains active.
- Exact command-ID correlation remains in the Edge Gateway.
- Dashboard continues polling the exact command ID.
- No software reconciliation can energize the relay; only Arduino `POWER|RESTORE` logic can do so.

## Safety
Telemetry reconciliation is bookkeeping only. It never turns the relay on. Physical energization remains under Arduino controlled-restore checks.
