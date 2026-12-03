# V2.4.3 — Startup calibration stability fix

- Healthy point-voltage calibration no longer hard-requires 2.8 V; it accepts the prototype's scaled healthy voltage and classifies points relative to the learned baseline.
- Added a short voltage stability check.
- Startup calibration now reports the exact failure reason and measured A/B voltage values.
- This directly addresses V2.4.2 logs where healthy current was valid/stable but calibration still failed as `LINE_NOT_STABLE`.
