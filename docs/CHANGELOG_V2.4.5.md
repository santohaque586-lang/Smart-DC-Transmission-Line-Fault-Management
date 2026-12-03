# V2.4.5 — ADC Channel Settling and Startup Calibration Recovery

## Root cause addressed

The startup log showed Point A with a 0.004–3.861 V range and 1.607 V standard deviation while Point B was stable. The firmware was using a single ADC conversion for each voltage sample after switching away from A2. On an Arduino UNO, ADC multiplexing plus high-impedance divider inputs can contaminate the first conversion.

## Changes
- Point A/B voltage measurements now discard the first conversion after a channel switch and average 8 settled conversions.
- ACS712 current measurement discards the first A2 conversion after switching from the voltage channels.
- Healthy voltage stability is calculated from the same 40-sample calibration window rather than an unrelated short diagnostic window.
- Firmware reports `POWERSTATE|CALIBRATION_FAILED` whenever startup calibration is not ready and power is isolated.
- LCD remains on `CAL FAILED / POWER OFF` instead of reverting to generic standby.
- Removed an accidental duplicate Flask serial-line parse that processed every line twice.
- Added `STARTUP_CALIBRATE` so Admin/Manager can retry startup calibration without resetting the Arduino.
- RESTORE remains blocked until `CAL_READY|1` is genuinely reported by the Arduino.

This release does not bypass voltage-stability protection. If Point A remains genuinely unstable after ADC settling, the firmware continues to refuse automatic readiness and the physical A0 signal/wiring should be checked.
