# V2.4.7 — Short-Circuit Zone Classification Fix

## Short zone classification
- Removed the unsafe current-only SHORT zone fallback that could map a Zone-A short to Zone C.
- SHORT zone classification now first uses the calibrated Point-A/Point-B voltage pattern:
  - A LOW + B LOW = ZONE A
  - A HIGH + B LOW = ZONE B
  - A HIGH + B HIGH = ZONE C
- Calibrated short signatures are used only when the voltage pattern is ambiguous.
- If neither voltage classification nor calibrated signatures can identify a zone, the firmware reports `UNKNOWN` instead of guessing.

## Server workflow protection
- When a fault is latched and the relay is TRIPPED, the explicit Arduino `FAULT` zone is authoritative.
- Flask no longer creates a second workflow in another zone from a transient telemetry-zone mismatch.
