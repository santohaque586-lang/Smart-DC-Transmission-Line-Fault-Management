# Relay and Protection Logic — V2.4 Adaptive Protection

## Protection order

1. Arduino boots with the active-low relay OFF.
2. ACS712 zero-current calibration is performed with the relay OFF.
3. The relay is energized only for healthy-load calibration.
4. The firmware measures Point A, Point B and current repeatedly over approximately four seconds.
5. OPEN detection is enabled only if the healthy baseline is valid and stable.
6. A SHORT candidate has priority over OPEN and is confirmed after 500 ms.
7. OPEN uses filtered current, an adaptive threshold and a 2500 ms persistence interval.
8. OPEN also requires a valid and stable zone pattern.
9. A confirmed fault latches, trips the relay and activates the buzzer.
10. The relay cannot be restored merely because a subsequent reading becomes normal; the server/technician workflow remains authoritative.
11. POWER|RESTORE performs a fresh electrical safety check before clearing the latch.

## Adaptive OPEN calibration

V2.4 does not use a fixed `OPEN_THRESHOLD_RATIO` as the sole decision rule.

During healthy-load calibration it collects 40 current measurements and calculates:

- healthy mean current
- 10th-percentile current (P10)
- current standard deviation
- healthy Point A voltage
- healthy Point B voltage

The threshold is derived from the healthy distribution using both the P10 and mean estimates and is constrained to 0.15–1.20 A.

The current boot must pass the stability check before OPEN detection is enabled. A stale EEPROM threshold is not trusted for automatic OPEN detection.

## Adaptive voltage classification

Healthy Point A and Point B voltages are used to derive two thresholds for each point:

- HIGH threshold = 75% of healthy voltage, with a 1 V minimum.
- LOW threshold = 55% of healthy voltage, with a .5 V minimum.

Values between LOW and HIGH are treated as UNKNOWN. The firmware never guesses a physical zone from an UNKNOWN A/B pattern.

OPEN mapping remains:

| Point A | Point B | Zone |
|---|---|---|
| LOW | LOW | Zone A |
| HIGH | LOW | Zone B |
| HIGH | HIGH | Zone C |
| LOW | HIGH | UNKNOWN |

## Filtering and persistence

- ACS712 readings are averaged over 100 ADC samples.
- OPEN uses an additional exponential filter to reject short current fluctuations.
- SHORT uses the raw averaged current so filtering does not unnecessarily delay protection.
- SHORT confirmation: 500 ms.
- OPEN confirmation: 2500 ms.
- The OPEN A/B zone must remain the same for the entire confirmation period.

## Adaptive baseline tracking

While the system is clearly healthy, the normal current baseline changes slowly using an exponential moving average. This lets the threshold follow a long-term healthy-load change without allowing one abnormal sample to redefine the baseline.

Baseline tracking is frozen during any fault candidate or latched fault.

## Safety limitation

No current-only algorithm can prove an OPEN circuit if the connected load is intentionally operating at a low current. The prototype therefore requires a reasonably stable healthy-load envelope and fresh experimental calibration.
