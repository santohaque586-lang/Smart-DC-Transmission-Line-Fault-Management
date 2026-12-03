# Smart Fault Industry — FINAL STABLE V2.4.7

V2.4.7 is the current adaptive-protection release with hardened restore-state recovery across the Flask server, Edge Gateway, and Arduino. It retains the V2.4 adaptive sensing/protection behavior and the V2.2/V2.3 workflow protections.

## V2.4 Arduino protection
- Fresh healthy-load calibration on boot.
- Adaptive current threshold and voltage classification.
- SHORT confirmation: 500 ms.
- OPEN confirmation: 2500 ms with stable zone classification.
- Unknown A/B voltage combinations are not silently mapped to a zone.
- Faults latch the relay OFF until controlled restore succeeds.
- Fault electrical evidence is preserved for detected faults, including the detected open threshold, peak current, and fault sample history.

## V2.4.x restore and startup reliability
- Restore commands cannot remain permanently locked by stale QUEUED/CLAIMED/SENT database rows.
- Lost Arduino acknowledgements can be reconciled from authoritative live telemetry.
- Persistently blocked restores are converted to a terminal failed result instead of leaving the dashboard stuck on “in progress”.
- The Arduino remains the physical authority for relay energization.

## Startup
1. Copy/configure local secrets in `config.env` (never commit real secrets).
2. Run `run_server.bat`.
3. Run `run_edge_gateway.bat`.
4. Flash the supplied Arduino firmware.
5. Wait for startup calibration and fresh telemetry.
6. Verify `SYSTEM STANDBY — POWER OFF` before requesting a controlled restore.

Run `docs/TEST_PLAN.md` on the actual hardware before treating the release as experimentally validated.

### V2.4.5 startup-calibration fix
V2.4.5 preserves the removal of the hard 2.80 V healthy-point requirement that could reject a valid scaled prototype line. Healthy A/B voltage is learned from the energized line and zone classification is relative to that learned baseline. A short voltage-stability window is also checked, and calibration now reports the exact failure reason and measured values.

- V2.4.5 adds Arduino ADC channel settling/averaging and a RETRY STARTUP CALIBRATION control.


V2.4.7 fixes short-circuit zone classification so Point-A/Point-B voltage evidence takes priority over current magnitude, and prevents transient zone mismatches from creating a second fault workflow.
