# V2.4.1 Restore Transport Reliability Changelog

## Problem fixed
A Restore command could remain in `SENT` indefinitely when the Arduino acknowledgement was not correlated to the exact command row. The dashboard would then report that a restore command was already in progress on subsequent clicks.

## Fixes
- Edge Gateway tracks outbound command IDs and command text.
- `CMD_ACK` lines are handled directly by the gateway and sent to `/api/edge/command_ack` with the exact command ID.
- Same-type command acknowledgements cannot accidentally complete an older command.
- Server marks genuinely unacknowledged in-flight commands `ACK_TIMEOUT` after 12 seconds.
- A delayed real Arduino `OK` can reconcile an `ACK_TIMEOUT` command to `COMPLETED`.
- Dashboard polls the exact command ID for up to 15 seconds and displays the final result.
- Database watchdog commits command state before writing audit records, avoiding a secondary SQLite write lock.

## Safety
A timeout does not energize the relay. Actual power state continues to come from Arduino telemetry. A restore is considered successful only after the Arduino reports its controlled restore result.
