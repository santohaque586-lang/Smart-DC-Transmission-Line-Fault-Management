# V2.4 Adaptive Protection Changelog

## Why V2.4 exists

V2.4 used a fixed percentage of one healthy-current average to derive the OPEN threshold. Testing showed that this can be too sensitive to the particular load and can produce false OPEN indications, especially for Zone C where both monitored voltages remain HIGH.

## V2.4 changes

- Replaced single-sample/mean-only OPEN calibration with a 40-sample healthy-load distribution.
- Calculates healthy-current mean, P10 and standard deviation.
- Derives the OPEN threshold from the measured healthy distribution and clamps it to a safe prototype range of 0.20–1.20 A.
- Adds slow adaptive healthy-current tracking only while the line is clearly healthy.
- Uses filtered current for OPEN supervision while retaining raw averaged current for fast SHORT protection.
- Keeps SHORT confirmation at 500 ms.
- Keeps OPEN confirmation at 2500 ms.
- Adds adaptive A/B voltage thresholds based on the measured healthy A/B voltages.
- Uses a voltage hysteresis band: HIGH requires the upper threshold; LOW requires the lower threshold; intermediate values are UNKNOWN.
- OPEN faults are not latched from an UNKNOWN A/B pattern.
- Zone C remains A=HIGH, B=HIGH, but must satisfy the same persistent low-current rule.
- Keeps the existing serial telemetry and command protocol compatible with the Flask/Edge Gateway application.
- Keeps EEPROM signature layout compatible with the previous release.
- Fresh healthy calibration is required on every boot before automatic OPEN detection is enabled.

## Important limitation

Adaptive calibration improves robustness but does not prove that a low-current condition is an OPEN fault for every possible load. The prototype assumes the healthy load has a reasonably stable operating-current envelope. Fresh hardware measurements must be used for the research paper.
