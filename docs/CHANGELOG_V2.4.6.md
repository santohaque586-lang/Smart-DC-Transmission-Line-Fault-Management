# V2.4.6 — Startup Retry, Fault Evidence, and Fault Animation

## Startup calibration retry
- The RETRY STARTUP CALIBRATION control is enabled whenever the Arduino is connected, relay is safely TRIPPED, calibration is not running, and `CAL_READY=0`.
- The dashboard now polls commands returned as `QUEUED_FOR_EDGE`, so Edge Gateway delivery is visible instead of appearing to do nothing.
- The API reports `ALREADY_READY` instead of silently queuing a redundant retry.

## Fault evidence storage
- Alerts preserve the first detected current/A/B values and startup open-current threshold.
- Alerts continuously track peak current, A/B minimum and maximum values, and number of fault telemetry samples.
- Every fault telemetry sample is stored in `fault_measurements` for later inspection.
- RESPONSE PROGRESS displays the stored electrical evidence.
- Fault CSV export includes the preserved evidence fields.

## Corridor animation
- NORMAL + relay ON: normal cyan current-flow animation.
- OPEN: current-flow animation stops/fades, representing loss of current.
- SHORT: fast red current-flow animation indicates excessive current.
- Power-off/standby states stop the flow animation.
