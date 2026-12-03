V2.4.4 — STARTUP STATE SYNCHRONIZATION + RESTORE GATE

Fixed concrete stale-state bugs between Arduino, Edge Gateway, Flask, and dashboard:

- Arduino now emits BOOT|START on every reset so the server immediately invalidates the previous CAL_READY state.
- Flask now clears calibration_ready on every calibration start/failure/cancel, including OPEN_THRESHOLD_FAILED and OPEN_THRESHOLD_CANCELLED.
- Flask now parses CAL_READY from POWER_STATE lines instead of ignoring it.
- RESTORE is rejected server-side unless current Arduino state reports calibration_ready=true.
- Arduino no longer reports STARTUP_CHECK|READY when startup calibration actually failed. It reports STARTUP_CHECK|NOT_READY|POWER_OFF and CAL_READY|0.
- This prevents a stale browser/server state from sending RESTORE after a failed/new startup calibration.

Additional hardening:

- BOOT events now invalidate old RESTORE/CALIBRATE commands so they cannot execute after an Arduino reset.
- Edge Gateway clears command/ACK correlation on every Arduino boot.
- Dashboard distinguishes CALIBRATION_FAILED from healthy standby.
- Manual zone calibration is no longer blocked just because startup auto-calibration did not reach CAL_READY=1; the Arduino remains responsible for safe relay handling.
