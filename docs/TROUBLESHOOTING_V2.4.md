# V2.4/V2.4.1 Troubleshooting

## Dashboard says Protection Active at clean startup
A clean boot with relay OFF and no fault is `STANDBY_OFF`. The dashboard should show `SYSTEM STANDBY — POWER OFF`, not a protection fault.

## RESTORE says “A restore command is already in progress” for a long time
V2.4.1 fixes the restore transport path. The Edge Gateway now maps the Arduino `CMD_ACK` to the exact command ID. The dashboard waits for the result for a short period. If the serial acknowledgement is genuinely lost, the command is marked `ACK_TIMEOUT` after 12 seconds instead of blocking Restore forever. Check the gateway console for `[COMMAND]` and `[ACK]` lines.

Expected successful sequence:
1. Dashboard creates `POWER|RESTORE`.
2. Gateway logs `[COMMAND] #N -> POWER|RESTORE`.
3. Arduino performs the controlled restore test.
4. Arduino emits `CMD_ACK|POWER_RESTORE|OK` (or `BLOCKED_UNSAFE|...`).
5. Gateway logs `[ACK] #N <- ...`.
6. Command becomes `COMPLETED` or `FAILED`.

## RESTORE remains blocked
The Arduino can legitimately reject restoration if fresh calibration is unavailable, monitored voltages are not healthy, or current is outside the learned safe range. In that case the relay must remain OFF. Do not bypass the protection; inspect the displayed/serial reason.

## LCD appears to vibrate/flicker
Normal telemetry does not call `lcd.clear()`. If the physical LCD still flickers, inspect I2C wiring/power and the 5 V rail.

## OPEN C false trips
V2.4 uses filtered current, adaptive healthy-load thresholding, a stable A/B zone requirement, and 2500 ms OPEN persistence. Collect fresh healthy-load baseline/threshold values and test brief vs sustained current dips before changing thresholds.
