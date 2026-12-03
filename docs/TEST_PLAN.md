# Final Test Plan — Stable V2

## 1. Safe startup and automatic current calibration

- Power Arduino.
- Verify relay starts OFF.
- Verify ACS712 zero-current calibration runs automatically.
- Verify no zone wire needs to be disconnected.
- Verify the OPEN-current threshold is automatically learned immediately after zero calibration.
- Verify the learned threshold appears on the dashboard.
- Verify relay remains OFF after calibration and no false OPEN alert is created.
- Verify Admin/Manager RESTORE is required to energize the prototype.

## 2. Normal operation

- Admin/Manager clicks RESTORE POWER.
- Verify the Arduino performs a controlled re-energization test.
- Verify relay ON.
- Verify status NORMAL.
- Verify current is in the expected prototype range.
- Verify dashboard LIVE and no active alert exists.

## 3. Fault trip

For each Zone A, B and C:

1. Apply the tested fault.
2. Verify the Arduino identifies the zone.
3. Verify the relay trips after the confirmation delay.
4. Verify the original fault type/zone remains displayed while relay is TRIPPED.
5. Verify exactly one active alert exists for the physical zone.
6. Verify the correct zone technician is automatically assigned.
7. Verify the assigned technician sees an in-app message and browser notification when notification permission is available.

## 4. Technician workflow

- Verify Admin cannot press/execute ACK or RESOLVED.
- Verify Manager cannot press/execute ACK or RESOLVED.
- Assigned Technician ACK.
- Verify ACK user/time appears in Admin/Manager response progress.
- Repair the physical condition.
- Assigned Technician RESOLVED.
- Verify RESOLVED user/time appears in Admin/Manager response progress.
- Verify power remains OFF.

## 5. Restore workflow

- Admin/Manager clicks RESTORE POWER.
- If an active alert remains, restore is rejected.
- If all alerts are resolved, the Arduino performs the controlled re-energization test.
- Learned-threshold <= current <= 1.50 A -> relay remains ON.
- Current below learned threshold or above 1.50 A -> relay trips again.
- Verify the restore result is recorded in the command/audit history.

## 6. Failed restore

While relay is TRIPPED and the physical fault is still present:

- Complete the technician response workflow only as an intentional test.
- Attempt RESTORE POWER.
- Verify Arduino briefly energizes, detects unsafe current, and immediately trips again.
- Verify the dashboard reports the new blocked restore cause.

## 7. Zone calibration

- Ensure no active alerts exist.
- Start ZONE CALIBRATION from the dashboard.
- Verify the line is confirmed NORMAL before calibration starts.
- Apply Zone A, then B, then C.
- Verify multiple samples are captured for each.
- Verify timeout occurs if a fault is not applied or not released.
- Verify successful completion stores signatures and leaves relay OFF.
- Verify power requires an explicit RESTORE after calibration.

## 8. Fault/action CSV export

- Admin/Manager opens Audit / Command Log.
- Click DOWNLOAD FAULT CSV.
- Verify the CSV includes fault ID, detection measurements, assigned technician, ACK, RESOLVED, action details and restore-related actions.

## 9. Security and roles

- Viewer: monitoring only; cannot ACK/RESOLVE or operate controls.
- Technician: assigned-zone ACK/RESOLVE; no power controls.
- Manager: power controls and operational oversight; cannot resolve technician faults.
- Admin: administration and power controls; cannot resolve technician faults.
- Verify CSRF-protected POST requests.
- Verify idle session expiration.

## 10. Edge robustness

- Restart gateway while a command is queued.
- Verify claimed commands are not duplicated indefinitely.
- Verify non-DATA calibration/command events are forwarded once.
- Disconnect Arduino and verify the gateway reconnects.
- Reconnect Arduino and verify telemetry returns.


## Alert lifecycle regression test

For each Zone A/B/C fault, verify the dashboard never reports the workflow as complete before the assigned technician explicitly performs the required workflow:

`NEW → ACKNOWLEDGED → RESOLVED → ADMIN/MANAGER RESTORE`

If the relay is TRIPPED and the fault cause is OPEN/SHORT while no technician resolution exists, the dashboard must show `FAULT ACTIVE — TECHNICIAN ACTION REQUIRED`.

Restart the Flask server while the fault remains physically tripped. The fault must remain active or be reconstructed as a new active alert; it must never become RESOLVED automatically.


## Additional V2.4 strict regression tests

- Trigger a fault, complete technician RESOLVED, leave the physical fault unrepaired, and request RESTORE. The Arduino must return `BLOCKED_UNSAFE`; the server must reopen the alert to `ACKNOWLEDGED` and record `RESTORE_FAILED_REOPENED`.
- Disconnect/stop the edge gateway until telemetry becomes stale, then attempt RESTORE. The server must reject the request before sending a restore command.
- With the relay manually TRIPPED, attempt ZONE CALIBRATION. The server must reject it.
- With the line OFF after startup, attempt ZONE CALIBRATION. The server must reject it until live telemetry reports `RELAY ON` and `NORMAL`.
- Send duplicate/concurrent OPEN telemetry for the same zone. Only one `NEW`/`ACKNOWLEDGED` alert may exist for that zone.
