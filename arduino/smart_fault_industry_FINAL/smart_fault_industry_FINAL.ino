#include <Wire.h>
#include <LiquidCrystal_I2C.h>
#include <EEPROM.h>
#include <string.h>
#include <stdio.h>
#include <math.h>

// V2.4.7 ADAPTIVE STABLE PROTECTION FIRMWARE
// Arduino UNO / 5 V educational prototype
//
// Design goals:
//  - fast SHORT protection
//  - conservative, adaptive OPEN detection
//  - fresh healthy-load calibration on every boot
//  - adaptive A/B voltage classification from the measured healthy voltage
//  - filtering + persistence to reject brief load/current fluctuations
//  - no automatic OPEN decision from a stale EEPROM threshold
//  - preserve the existing serial protocol used by the Edge Gateway/Flask app

LiquidCrystal_I2C lcd(0x27, 16, 2);

#define POINT_A A0
#define POINT_B A1
#define ACS_PIN A2
#define RELAY_PIN 7
#define BUZZER_PIN 8

// ===== Electrical limits =====
const float ADC_VREF = 5.0;
const float ADC_MAX = 1023.0;
const float ACS_SENSITIVITY = 0.185;       // ACS712-5A, V/A
const float NORMAL_MIN_FOR_AUTO_CAL = 0.40;
const float NORMAL_MAX = 1.50;
const float SHORT_MIN = 1.50;

// OPEN threshold is learned from the healthy-load distribution, not a single
// instantaneous current value.  The two factors below are intentionally
// conservative and are easy to tune for the actual prototype.
const float OPEN_P10_FACTOR = 0.90;        // conservative fraction of healthy P10
const float OPEN_BASELINE_FACTOR = 0.68;   // conservative fraction of healthy mean
const float MIN_OPEN_THRESHOLD = 0.15;
const float MAX_OPEN_THRESHOLD = 1.20;
const float DEFAULT_OPEN_THRESHOLD = 0.25;

// Healthy voltage classification is learned at boot.  These ratios create a
// hysteresis band: HIGH requires a healthy fraction; LOW must fall well below it.
const float VOLTAGE_HIGH_RATIO = 0.75;
const float VOLTAGE_LOW_RATIO = 0.55;
const float MIN_HIGH_VOLTAGE = 1.00;
const float MIN_LOW_VOLTAGE = 0.50;

// ===== Protection timing =====
const unsigned long SHORT_CONFIRM_MS = 500UL;
const unsigned long OPEN_CONFIRM_MS = 2500UL;
const unsigned long RESTORE_SETTLE_MS = 700UL;          // ignore relay bounce + load inrush
const unsigned long RESTORE_CHECK_INTERVAL_MS = 120UL;  // spacing of post-restore health checks
const uint8_t RESTORE_MAX_CHECKS = 10;                  // give up after ~1.5 s of checks
const uint8_t RESTORE_GOOD_NEEDED = 3;                  // consecutive healthy checks required
const uint8_t RESTORE_SHORT_CONFIRM_CHECKS = 3;         // consecutive SHORT checks to abort early
const unsigned long CAL_FAULT_TIMEOUT_MS = 30000UL;
const unsigned long CAL_RELEASE_TIMEOUT_MS = 20000UL;

// ===== Sampling =====
const uint16_t CURRENT_SAMPLES = 100;
const uint16_t ZERO_SAMPLES = 1200;
const uint8_t HEALTHY_CAL_SAMPLES = 40;
const unsigned long HEALTHY_CAL_INTERVAL_MS = 100UL;
const uint8_t SIGNATURE_SAMPLES = 24;
const unsigned long SIGNATURE_SAMPLE_DELAY_MS = 22UL;

// Slow adaptive tracking. It changes the baseline only while the system is
// clearly healthy and never while an OPEN/SHORT candidate is active.
const float BASELINE_ALPHA = 0.015;
const float MIN_ADAPTIVE_CHANGE_RATIO = 0.55;
const float MAX_ADAPTIVE_CHANGE_RATIO = 1.45;

// ===== EEPROM layout: kept compatible with previous V2.2 signature storage =====
const int EEPROM_MAGIC_ADDR = 0;
const int EEPROM_ZERO_ADDR = 1;       // float: 1..4
const int EEPROM_OPEN_TH_ADDR = 5;    // uint16_t: 5..6
const int EEPROM_SIG_ADDR = 8;        // signatures begin at 8
const byte EEPROM_MAGIC = 0xB6;

struct Signature {
  float a;
  float b;
  float current;
  byte valid;
};

Signature sigA, sigB, sigC;

float zeroVoltage = 2.5;
float openThreshold = DEFAULT_OPEN_THRESHOLD;
float normalCurrentBaseline = 0.0;
float healthyCurrentP10 = 0.0;
float healthyCurrentStd = 0.0;
float healthyVoltageA = 5.0;
float healthyVoltageB = 5.0;

bool openThresholdCalibratedThisBoot = false;
bool voltageCalibrationReady = false;

bool relayOn = false;
bool faultLatched = false;
bool calibrationRunning = false;
bool calibrationCancelled = false;
bool emergencyTripDuringCalibration = false;

bool faultCandidate = false;
unsigned long faultSince = 0;
char faultCandidateType[8] = "";
char faultCandidateZone[10] = "NONE";

char latchedFaultType[12] = "";
char latchedFaultZone[10] = "NONE";

// Small deferred command queue. Commands received while startup/zone calibration
// is running must never be silently discarded. Emergency TRIP is still executed
// immediately; other commands are queued for the normal loop.
const uint8_t COMMAND_QUEUE_SIZE = 4;
char commandQueue[COMMAND_QUEUE_SIZE][48];
uint8_t commandQueueHead = 0;
uint8_t commandQueueTail = 0;
uint8_t commandQueueCount = 0;

// LCD shadowing prevents continuous clear/redraw flicker.
char lcdLastLine1[17] = "";
char lcdLastLine2[17] = "";
unsigned long lastLcdTelemetryMs = 0;

float filteredOpenCurrent = 0.0;
bool currentFilterReady = false;

void copyText(char *dst, size_t dstSize, const char *src) {
  if (dstSize == 0) return;
  strncpy(dst, src, dstSize - 1);
  dst[dstSize - 1] = '\0';
}

// The UNO ADC multiplexes A0/A1/A2. A direct one-shot analogRead after
// switching from A2 to A0 can retain charge from the previous channel,
// especially with the high-impedance voltage-divider inputs used by the
// prototype. That can create a false, wildly varying Point-A voltage even
// when the physical line is stable. Always discard the first conversion and
// average several settled conversions.
float readVoltage(int pin) {
  const uint8_t VOLTAGE_SAMPLES = 8;
  (void)analogRead(pin); // discard the first conversion after MUX/channel change
  unsigned long total = 0;
  for (uint8_t i = 0; i < VOLTAGE_SAMPLES; i++) {
    total += analogRead(pin);
  }
  float adc = total / (float)VOLTAGE_SAMPLES;
  return adc * (ADC_VREF / ADC_MAX);
}

float readCurrent() {
  // Discard the first A2 conversion after the voltage channels.
  (void)analogRead(ACS_PIN);
  unsigned long total = 0;
  for (uint16_t i = 0; i < CURRENT_SAMPLES; i++) {
    total += analogRead(ACS_PIN);
  }

  float adc = total / (float)CURRENT_SAMPLES;
  float sensorVoltage = adc * (ADC_VREF / ADC_MAX);
  float current = (sensorVoltage - zeroVoltage) / ACS_SENSITIVITY;
  if (current < 0.0) current = -current;
  return current;
}

void updateCurrentFilter(float current) {
  if (!currentFilterReady) {
    filteredOpenCurrent = current;
    currentFilterReady = true;
  } else {
    // Open detection uses a filtered value; SHORT uses the raw averaged value.
    filteredOpenCurrent = 0.35 * current + 0.65 * filteredOpenCurrent;
  }
}

void setRelay(bool on) {
  if (relayOn == on) return;
  relayOn = on;
  // The current filter keeps tracking ~0 A while the relay is OFF. Re-seed it on
  // every power-up so the first samples are not judged against a stale OFF value
  // (that made a healthy restored line look like an OPEN fault).
  if (on) currentFilterReady = false;
  // Active LOW relay: LOW = line ON, HIGH = line isolated.
  digitalWrite(RELAY_PIN, on ? LOW : HIGH);
  Serial.print(F("POWER|"));
  Serial.println(on ? F("ON") : F("TRIPPED"));
}

void setBuzzer(bool on) {
  digitalWrite(BUZZER_PIN, on ? HIGH : LOW);
}

void lcdWriteFixedLine(uint8_t row, const char *text) {
  char line[17];
  for (uint8_t i = 0; i < 16; i++) line[i] = ' ';
  line[16] = '\0';
  for (uint8_t i = 0; i < 16 && text[i] != '\0'; i++) line[i] = text[i];
  lcd.setCursor(0, row);
  lcd.print(line);
}

void lcdShow(const char *line1, const char *line2) {
  char a[17], b[17];
  strncpy(a, line1, 16); a[16] = '\0';
  strncpy(b, line2, 16); b[16] = '\0';
  lcdWriteFixedLine(0, a);
  lcdWriteFixedLine(1, b);
  strncpy(lcdLastLine1, a, 16); lcdLastLine1[16] = '\0';
  strncpy(lcdLastLine2, b, 16); lcdLastLine2[16] = '\0';
}

void lcdShow(const __FlashStringHelper *line1, const __FlashStringHelper *line2) {
  lcd.clear();
  lcd.setCursor(0, 0); lcd.print(line1);
  lcd.setCursor(0, 1); lcd.print(line2);
  lcdLastLine1[0] = '\0';
  lcdLastLine2[0] = '\0';
}

void lcdShow(const __FlashStringHelper *line1, const char *line2) {
  lcd.clear();
  lcd.setCursor(0, 0); lcd.print(line1);
  lcd.setCursor(0, 1); lcd.print(line2);
  lcdLastLine1[0] = '\0';
  lcdLastLine2[0] = '\0';
}

void lcdShow(const char *line1, const __FlashStringHelper *line2) {
  lcd.clear();
  lcd.setCursor(0, 0); lcd.print(line1);
  lcd.setCursor(0, 1); lcd.print(line2);
  lcdLastLine1[0] = '\0';
  lcdLastLine2[0] = '\0';
}

void lcdRenderTelemetry(const char *status, float current, const char *zone) {
  // Telemetry UI is updated only when the displayed text actually changes.
  // No lcd.clear() is used here, eliminating the visible flicker/vibration.
  char currentText[8];
  char line1[17];
  char line2[17];

  if (!openThresholdCalibratedThisBoot && !calibrationRunning && !relayOn && !faultLatched) {
    strncpy(line1, "CAL FAILED", sizeof(line1) - 1);
    line1[sizeof(line1) - 1] = '\0';
    strncpy(line2, "POWER OFF", sizeof(line2) - 1);
    line2[sizeof(line2) - 1] = '\0';
  } else {
    dtostrf(current, 5, 2, currentText);
    snprintf(line1, sizeof(line1), "%.5s %.5sA", status, currentText);

  if (!strcmp(status, "STANDBY")) {
    strncpy(line2, "POWER OFF", sizeof(line2) - 1);
    line2[sizeof(line2) - 1] = '\0';
  } else if (!strcmp(status, "NORMAL")) {
    strncpy(line2, "POWER ON", sizeof(line2) - 1);
    line2[sizeof(line2) - 1] = '\0';
  } else if (faultLatched && !relayOn) {
    snprintf(line2, sizeof(line2), "TRIP %.10s", zone);
  } else {
    strncpy(line2, zone, sizeof(line2) - 1);
    line2[sizeof(line2) - 1] = '\0';
  }
  }

  // Avoid rewriting the I2C display more than about twice per second unless the
  // displayed state changes. This keeps the screen stable while preserving useful current updates.
  if (strcmp(line1, lcdLastLine1) == 0 && strcmp(line2, lcdLastLine2) == 0) return;
  if ((millis() - lastLcdTelemetryMs) < 450UL &&
      strcmp(status, "OPEN") && strcmp(status, "SHORT")) return;

  lcdWriteFixedLine(0, line1);
  lcdWriteFixedLine(1, line2);
  strncpy(lcdLastLine1, line1, 16); lcdLastLine1[16] = '\0';
  strncpy(lcdLastLine2, line2, 16); lcdLastLine2[16] = '\0';
  lastLcdTelemetryMs = millis();
}

void lcdShowZeroDone() {
  lcd.clear();
  lcd.setCursor(0, 0); lcd.print(F("ZERO CAL DONE"));
  lcd.setCursor(0, 1); lcd.print(zeroVoltage, 3); lcd.print(F("V"));
}

void lcdShowOpenThreshold() {
  lcd.clear();
  lcd.setCursor(0, 0); lcd.print(F("OPEN THRESHOLD"));
  lcd.setCursor(0, 1); lcd.print(openThreshold, 3); lcd.print(F("A"));
}

// ===== Adaptive voltage classification =====
// Return HIGH, LOW, or UNKNOWN for one monitored point.
const char *classifyPoint(float voltage, float healthyVoltage) {
  float highThreshold = healthyVoltage * VOLTAGE_HIGH_RATIO;
  float lowThreshold = healthyVoltage * VOLTAGE_LOW_RATIO;
  if (highThreshold < MIN_HIGH_VOLTAGE) highThreshold = MIN_HIGH_VOLTAGE;
  if (lowThreshold < MIN_LOW_VOLTAGE) lowThreshold = MIN_LOW_VOLTAGE;

  if (voltage >= highThreshold) return "HIGH";
  if (voltage <= lowThreshold) return "LOW";
  return "UNKNOWN";
}

const char *openZone(float a, float b) {
  const char *aState = classifyPoint(a, healthyVoltageA);
  const char *bState = classifyPoint(b, healthyVoltageB);

  if (!strcmp(aState, "LOW") && !strcmp(bState, "LOW")) return "ZONE A";
  if (!strcmp(aState, "HIGH") && !strcmp(bState, "LOW")) return "ZONE B";
  if (!strcmp(aState, "HIGH") && !strcmp(bState, "HIGH")) return "ZONE C";

  // A LOW + B HIGH is not one of the defined physical zones. Do not guess.
  return "UNKNOWN";
}

void clearFaultCandidate() {
  faultCandidate = false;
  faultSince = 0;
  faultCandidateType[0] = '\0';
  copyText(faultCandidateZone, sizeof(faultCandidateZone), "NONE");
}

void startFaultCandidate(const char *type, const char *zone) {
  faultCandidate = true;
  faultSince = millis();
  copyText(faultCandidateType, sizeof(faultCandidateType), type);
  copyText(faultCandidateZone, sizeof(faultCandidateZone), zone);
}

bool faultCandidateStillMatches(const char *type, const char *zone) {
  if (!faultCandidate || strcmp(faultCandidateType, type) != 0) return false;

  // A SHORT remains protected by the raw-current persistence timer even if
  // its nearest calibrated zone moves slightly because of measurement noise.
  if (!strcmp(type, "SHORT")) return true;

  // OPEN requires the same physically valid A/B zone for the whole window.
  return !strcmp(faultCandidateZone, zone);
}

bool isOpenCandidate(float current) {
  return openThresholdCalibratedThisBoot && filteredOpenCurrent < openThreshold;
}

void updateAdaptiveBaseline(float current, float a, float b) {
  if (!openThresholdCalibratedThisBoot || faultLatched || faultCandidate) return;

  const char *zone = openZone(a, b);
  if (strcmp(zone, "ZONE C") != 0) {
    // Healthy operation should normally have both monitored points HIGH.
    // If it does not, do not learn from the sample.
    return;
  }

  if (current < NORMAL_MIN_FOR_AUTO_CAL || current > NORMAL_MAX) return;

  if (normalCurrentBaseline <= 0.0) {
    normalCurrentBaseline = current;
    return;
  }

  float ratio = current / normalCurrentBaseline;
  if (ratio < MIN_ADAPTIVE_CHANGE_RATIO || ratio > MAX_ADAPTIVE_CHANGE_RATIO) return;

  normalCurrentBaseline = (1.0 - BASELINE_ALPHA) * normalCurrentBaseline + BASELINE_ALPHA * current;

  // Re-use the same calibration formula during slow healthy adaptation so the
  // boot calibration and long-term tracking cannot silently diverge.
  float adaptiveP10 = normalCurrentBaseline * 0.90;
  float adaptiveMean = normalCurrentBaseline * OPEN_BASELINE_FACTOR;
  float adaptive = adaptiveP10 < adaptiveMean ? adaptiveP10 : adaptiveMean;
  if (adaptive < MIN_OPEN_THRESHOLD) adaptive = MIN_OPEN_THRESHOLD;
  if (adaptive > MAX_OPEN_THRESHOLD) adaptive = MAX_OPEN_THRESHOLD;
  openThreshold = adaptive;
}

void saveCalibrationValues() {
  EEPROM.update(EEPROM_MAGIC_ADDR, EEPROM_MAGIC);
  EEPROM.put(EEPROM_ZERO_ADDR, zeroVoltage);
  uint16_t thresholdMilli = (uint16_t)(openThreshold * 1000.0 + 0.5);
  EEPROM.put(EEPROM_OPEN_TH_ADDR, thresholdMilli);
}

void saveSignatures() {
  saveCalibrationValues();
  EEPROM.put(EEPROM_SIG_ADDR, sigA);
  EEPROM.put(EEPROM_SIG_ADDR + sizeof(Signature), sigB);
  EEPROM.put(EEPROM_SIG_ADDR + 2 * sizeof(Signature), sigC);
}

void loadCalibrationAndSignatures() {
  memset(&sigA, 0, sizeof(sigA));
  memset(&sigB, 0, sizeof(sigB));
  memset(&sigC, 0, sizeof(sigC));

  if (EEPROM.read(EEPROM_MAGIC_ADDR) != EEPROM_MAGIC) return;

  EEPROM.get(EEPROM_ZERO_ADDR, zeroVoltage);
  if (zeroVoltage < 2.0 || zeroVoltage > 3.0) zeroVoltage = 2.5;

  uint16_t thresholdMilli = 0;
  EEPROM.get(EEPROM_OPEN_TH_ADDR, thresholdMilli);
  if (thresholdMilli >= (uint16_t)(MIN_OPEN_THRESHOLD * 1000.0 + 0.5) &&
      thresholdMilli <= (uint16_t)(MAX_OPEN_THRESHOLD * 1000.0 + 0.5)) {
    openThreshold = thresholdMilli / 1000.0;
  } else {
    openThreshold = DEFAULT_OPEN_THRESHOLD;
  }

  EEPROM.get(EEPROM_SIG_ADDR, sigA);
  EEPROM.get(EEPROM_SIG_ADDR + sizeof(Signature), sigB);
  EEPROM.get(EEPROM_SIG_ADDR + 2 * sizeof(Signature), sigC);
}

const char *nearestShortZone(float a, float b, float current) {
  // For a real short, the two monitored point voltages encode the physical
  // location directly. This MUST take priority over current magnitude.
  // Current alone cannot distinguish Zone A/B/C because the same load and
  // source conditions can produce overlapping short-circuit currents.
  const char *pointZone = openZone(a, b);
  if (strcmp(pointZone, "UNKNOWN") != 0) return pointZone;

  // If the voltage pattern is temporarily ambiguous, use the calibrated
  // signatures as a secondary classifier. Never use a current-only fallback
  // because that previously mapped ordinary Zone-A shorts to Zone-C.
  if (sigA.valid && sigB.valid && sigC.valid) {
    float da = sq((a - sigA.a) / 0.50) + sq((b - sigA.b) / 0.50) + sq((current - sigA.current) / 0.50);
    float db = sq((a - sigB.a) / 0.50) + sq((b - sigB.b) / 0.50) + sq((current - sigB.current) / 0.50);
    float dc = sq((a - sigC.a) / 0.50) + sq((b - sigC.b) / 0.50) + sq((current - sigC.current) / 0.50);

    if (da <= db && da <= dc) return "ZONE A";
    if (db <= da && db <= dc) return "ZONE B";
    return "ZONE C";
  }

  // No trustworthy zone evidence: do not guess.
  return "UNKNOWN";
}

void captureSignature(byte zoneNumber, float a, float b, float current) {
  Signature *s;
  const char *name;
  if (zoneNumber == 1) { s = &sigA; name = "A"; }
  else if (zoneNumber == 2) { s = &sigB; name = "B"; }
  else { s = &sigC; name = "C"; }

  s->a = a;
  s->b = b;
  s->current = current;
  s->valid = 1;

  Serial.print(F("CAL_SIGNATURE|ZONE ")); Serial.println(name);
  Serial.print(F("CAL_SIGNATURE|")); Serial.print(name); Serial.print(F("|"));
  Serial.print(a, 3); Serial.print(F("|"));
  Serial.print(b, 3); Serial.print(F("|"));
  Serial.println(current, 3);
}

void trimCommand(char *s) {
  size_t start = 0;
  while (s[start] == ' ' || s[start] == '\r' || s[start] == '\n' || s[start] == '\t') start++;
  if (start > 0) memmove(s, s + start, strlen(s + start) + 1);

  size_t len = strlen(s);
  while (len > 0 && (s[len - 1] == ' ' || s[len - 1] == '\r' || s[len - 1] == '\n' || s[len - 1] == '\t')) {
    s[len - 1] = '\0';
    len--;
  }
}

bool readRawSerialLine(char *out, size_t outSize) {
  if (!Serial.available() || outSize < 2) return false;
  size_t n = Serial.readBytesUntil('\n', out, outSize - 1);
  out[n] = '\0';
  trimCommand(out);
  return out[0] != '\0';
}

void clearCommandQueue() {
  commandQueueHead = 0;
  commandQueueTail = 0;
  commandQueueCount = 0;
}

bool enqueueCommand(const char *command) {
  if (commandQueueCount >= COMMAND_QUEUE_SIZE) return false;
  copyText(commandQueue[commandQueueTail], sizeof(commandQueue[commandQueueTail]), command);
  commandQueueTail = (commandQueueTail + 1) % COMMAND_QUEUE_SIZE;
  commandQueueCount++;
  return true;
}

bool dequeueCommand(char *out, size_t outSize) {
  if (commandQueueCount == 0 || outSize < 2) return false;
  copyText(out, outSize, commandQueue[commandQueueHead]);
  commandQueueHead = (commandQueueHead + 1) % COMMAND_QUEUE_SIZE;
  commandQueueCount--;
  return true;
}

bool readCommand(char *out, size_t outSize) {
  if (dequeueCommand(out, outSize)) return true;
  return readRawSerialLine(out, outSize);
}

bool serialCancelRequested() {
  // During long calibration routines, preserve non-cancel commands instead of
  // consuming and silently discarding them. This fixes the startup RESTORE race:
  // an Edge Gateway may queue RESTORE while Arduino is still boot-calibrating.
  while (Serial.available() && commandQueueCount < COMMAND_QUEUE_SIZE) {
    char command[48];
    if (!readRawSerialLine(command, sizeof(command))) break;

    if (!strcmp(command, "CALIBRATE_CANCEL") || !strcmp(command, "ZERO_CALIBRATE_CANCEL")) {
      calibrationCancelled = true;
      clearCommandQueue();
      Serial.print(F("CMD_ACK|")); Serial.print(command); Serial.println(F("|OK"));
      continue;
    }

    if (!strcmp(command, "POWER|TRIP")) {
      calibrationCancelled = true;
      clearCommandQueue();
      emergencyTripDuringCalibration = true;
      faultLatched = true;
      copyText(latchedFaultType, sizeof(latchedFaultType), "MANUAL TRIP");
      copyText(latchedFaultZone, sizeof(latchedFaultZone), "NONE");
      clearFaultCandidate();
      setRelay(false);
      setBuzzer(true);
      Serial.println(F("CMD_ACK|POWER_TRIP|OK"));
      continue;
    }

    if (!enqueueCommand(command)) break;
  }
  return calibrationCancelled || emergencyTripDuringCalibration;
}

bool calibrateZeroCurrent() {
  calibrationRunning = true;
  calibrationCancelled = false;
  emergencyTripDuringCalibration = false;
  setBuzzer(false);
  setRelay(false);
  delay(350);

  Serial.println(F("CAL_STATUS|ZERO_STARTED"));
  lcdShow(F("ZERO CALIBRATION"), F("POWER OFF"));

  unsigned long total = 0;
  for (uint16_t i = 0; i < ZERO_SAMPLES; i++) {
    total += analogRead(ACS_PIN);
    if ((i % 60) == 0 && serialCancelRequested()) {
      calibrationRunning = false;
      setRelay(false);
      Serial.println(F("CAL_STATUS|ZERO_CANCELLED"));
      lcdShow(F("ZERO CAL"), F("CANCELLED"));
      return false;
    }
    delayMicroseconds(110);
  }

  float averageADC = total / (float)ZERO_SAMPLES;
  float measuredZero = averageADC * (ADC_VREF / ADC_MAX);

  if (measuredZero < 2.0 || measuredZero > 3.0) {
    calibrationRunning = false;
    setRelay(false);
    Serial.println(F("CAL_STATUS|ZERO_FAILED|INVALID_OFFSET"));
    lcdShow(F("ZERO CAL FAILED"), F("OFFSET INVALID"));
    return false;
  }

  zeroVoltage = measuredZero;
  EEPROM.put(EEPROM_ZERO_ADDR, zeroVoltage);
  Serial.print(F("ZERO_VOLTAGE|")); Serial.println(zeroVoltage, 4);
  Serial.println(F("CAL_STATUS|ZERO_COMPLETE"));
  lcdShowZeroDone();
  delay(350);
  calibrationRunning = false;
  setRelay(false);
  return true;
}

// Simple insertion sort is sufficient for 40 samples on an Arduino UNO.
void sortFloatArray(float *values, uint8_t count) {
  for (uint8_t i = 1; i < count; i++) {
    float key = values[i];
    int8_t j = i - 1;
    while (j >= 0 && values[j] > key) {
      values[j + 1] = values[j];
      j--;
    }
    values[j + 1] = key;
  }
}

bool calibrateOpenThreshold() {
  calibrationRunning = true;
  calibrationCancelled = false;
  openThresholdCalibratedThisBoot = false;
  voltageCalibrationReady = false;

  uint8_t calShortHits = 0;

  // Start from a known safe state, then energize only for healthy-load calibration.
  setRelay(true);
  delay(700);

  float currentSamples[HEALTHY_CAL_SAMPLES];
  float sumCurrent = 0.0;
  float sumA = 0.0;
  float sumB = 0.0;
  float sumSqA = 0.0;
  float sumSqB = 0.0;
  float minA = 100.0, maxA = -100.0, minB = 100.0, maxB = -100.0;

  Serial.println(F("CAL_STATUS|OPEN_THRESHOLD_STARTED"));
  lcdShow(F("HEALTHY CAL"), F("MEASURING..."));

  for (uint8_t i = 0; i < HEALTHY_CAL_SAMPLES; i++) {
    if (serialCancelRequested()) {
      setRelay(false);
      calibrationRunning = false;
      openThresholdCalibratedThisBoot = false;
      voltageCalibrationReady = false;
      openThreshold = DEFAULT_OPEN_THRESHOLD;
      Serial.println(F("CAL_STATUS|OPEN_THRESHOLD_CANCELLED"));
      return false;
    }

    float a = readVoltage(POINT_A);
    float b = readVoltage(POINT_B);
    float current = readCurrent();

    // Safety: calibration may run on a line that still has a real fault. If the
    // current stays at SHORT level for 3 samples in a row, cut power immediately.
    if (current >= SHORT_MIN) {
      if (++calShortHits >= 3) {
        setRelay(false);
        calibrationRunning = false;
        openThresholdCalibratedThisBoot = false;
        voltageCalibrationReady = false;
        openThreshold = DEFAULT_OPEN_THRESHOLD;
        Serial.println(F("CAL_STATUS|OPEN_THRESHOLD_FAILED|SHORT_DETECTED_ABORT"));
        return false;
      }
    } else {
      calShortHits = 0;
    }

    currentSamples[i] = current;
    sumCurrent += current;
    sumA += a;
    sumB += b;
    sumSqA += a * a;
    sumSqB += b * b;
    if (a < minA) minA = a; if (a > maxA) maxA = a;
    if (b < minB) minB = b; if (b > maxB) maxB = b;
    delay(HEALTHY_CAL_INTERVAL_MS);
  }

  float healthyA = sumA / HEALTHY_CAL_SAMPLES;
  float healthyB = sumB / HEALTHY_CAL_SAMPLES;
  float healthyCurrent = sumCurrent / HEALTHY_CAL_SAMPLES;

  // Use the exact samples gathered during the healthy-load window for the
  // voltage stability test. This is more meaningful than a separate 8-sample
  // window and avoids falsely failing a stable line because one ADC MUX
  // transition happened to occur at the start of the short diagnostic window.
  float voltageVarA = (sumSqA / HEALTHY_CAL_SAMPLES) - (healthyA * healthyA);
  float voltageVarB = (sumSqB / HEALTHY_CAL_SAMPLES) - (healthyB * healthyB);
  if (voltageVarA < 0.0) voltageVarA = 0.0;
  if (voltageVarB < 0.0) voltageVarB = 0.0;
  float voltageStdA = sqrt(voltageVarA);
  float voltageStdB = sqrt(voltageVarB);

  sortFloatArray(currentSamples, HEALTHY_CAL_SAMPLES);
  uint8_t p10Index = (uint8_t)((HEALTHY_CAL_SAMPLES - 1) * 0.10);
  healthyCurrentP10 = currentSamples[p10Index];

  float variance = 0.0;
  for (uint8_t i = 0; i < HEALTHY_CAL_SAMPLES; i++) {
    float d = currentSamples[i] - healthyCurrent;
    variance += d * d;
  }
  healthyCurrentStd = sqrt(variance / HEALTHY_CAL_SAMPLES);

  bool pointsHealthy = healthyA >= MIN_HIGH_VOLTAGE && healthyB >= MIN_HIGH_VOLTAGE;
  bool voltageStable = voltageStdA <= max(0.15, healthyA * 0.10) &&
                       voltageStdB <= max(0.15, healthyB * 0.10);
  bool currentHealthy = healthyCurrent >= NORMAL_MIN_FOR_AUTO_CAL && healthyCurrent <= NORMAL_MAX;
  bool currentStable = healthyCurrentStd <= (healthyCurrent * 0.25);

  if (!pointsHealthy || !voltageStable || !currentHealthy || !currentStable) {
    setRelay(false);
    calibrationRunning = false;
    openThresholdCalibratedThisBoot = false;
    voltageCalibrationReady = false;
    openThreshold = DEFAULT_OPEN_THRESHOLD;
    Serial.print(F("CAL_STATUS|OPEN_THRESHOLD_FAILED|"));
    if (!pointsHealthy) Serial.println(F("POINT_VOLTAGE_LOW"));
    else if (!voltageStable) Serial.println(F("POINT_VOLTAGE_UNSTABLE"));
    else if (!currentHealthy) Serial.println(F("CURRENT_OUT_OF_RANGE"));
    else Serial.println(F("CURRENT_UNSTABLE"));
    Serial.print(F("HEALTHY_VOLTAGE_A|")); Serial.println(healthyA, 3);
    Serial.print(F("HEALTHY_VOLTAGE_B|")); Serial.println(healthyB, 3);
    Serial.print(F("VOLTAGE_STD_A|")); Serial.println(voltageStdA, 3);
    Serial.print(F("VOLTAGE_STD_B|")); Serial.println(voltageStdB, 3);
    Serial.print(F("VOLTAGE_RANGE_A|")); Serial.print(minA, 3); Serial.print(F("|")); Serial.println(maxA, 3);
    Serial.print(F("VOLTAGE_RANGE_B|")); Serial.print(minB, 3); Serial.print(F("|")); Serial.println(maxB, 3);
    Serial.print(F("HEALTHY_BASELINE|")); Serial.println(healthyCurrent, 3);
    Serial.print(F("HEALTHY_P10|")); Serial.println(healthyCurrentP10, 3);
    Serial.print(F("HEALTHY_STD|")); Serial.println(healthyCurrentStd, 3);
    lcdShow(F("HEALTHY CAL"), F("FAILED - OFF"));
    return false;
  }

  healthyVoltageA = healthyA;
  healthyVoltageB = healthyB;
  normalCurrentBaseline = healthyCurrent;

  // Use the more conservative (lower) of the two healthy-distribution estimates.
  // This deliberately avoids turning ordinary load variation into an OPEN trip.
  float thresholdFromP10 = healthyCurrentP10 * OPEN_P10_FACTOR;
  float thresholdFromMean = healthyCurrent * OPEN_BASELINE_FACTOR;
  float learned = thresholdFromP10 < thresholdFromMean ? thresholdFromP10 : thresholdFromMean;

  if (learned < MIN_OPEN_THRESHOLD) learned = MIN_OPEN_THRESHOLD;
  if (learned > MAX_OPEN_THRESHOLD) learned = MAX_OPEN_THRESHOLD;

  openThreshold = learned;
  openThresholdCalibratedThisBoot = true;
  voltageCalibrationReady = true;
  currentFilterReady = false;

  uint16_t thresholdMilli = (uint16_t)(openThreshold * 1000.0 + 0.5);
  EEPROM.put(EEPROM_OPEN_TH_ADDR, thresholdMilli);

  Serial.print(F("HEALTHY_BASELINE|")); Serial.println(normalCurrentBaseline, 3);
  Serial.print(F("HEALTHY_P10|")); Serial.println(healthyCurrentP10, 3);
  Serial.print(F("HEALTHY_STD|")); Serial.println(healthyCurrentStd, 3);
  Serial.print(F("HEALTHY_VOLTAGE_A|")); Serial.println(healthyVoltageA, 3);
  Serial.print(F("HEALTHY_VOLTAGE_B|")); Serial.println(healthyVoltageB, 3);
  Serial.print(F("VOLTAGE_STD_A|")); Serial.println(voltageStdA, 3);
  Serial.print(F("VOLTAGE_STD_B|")); Serial.println(voltageStdB, 3);
  Serial.print(F("CAL_STATUS|OPEN_THRESHOLD_CALIBRATED|")); Serial.println(openThreshold, 3);
  lcdShowOpenThreshold();
  delay(350);

  calibrationRunning = false;
  setRelay(false);
  return true;
}

bool runStartupCalibration() {
  // Retry is ALWAYS allowed (even with a latched fault or relay ON). Calibration
  // starts by turning the relay OFF, and calibrateOpenThreshold() aborts at once
  // if it sees a real short, so this is safe on a faulted line. A latched fault
  // is NOT cleared here: RESTORE and the technician workflow still decide that.
  bool zeroOk = calibrateZeroCurrent();
  bool thresholdOk = false;
  if (zeroOk) thresholdOk = calibrateOpenThreshold();
  setRelay(false);
  setBuzzer(faultLatched);
  if (zeroOk && thresholdOk && openThresholdCalibratedThisBoot && voltageCalibrationReady) {
    if (faultLatched) lcdShow(latchedFaultType, latchedFaultZone);
    else lcdShow(F("SYSTEM READY"), F("POWER OFF"));
    Serial.println(F("STARTUP_CHECK|READY|POWER_OFF"));
    Serial.println(F("POWER_STATE|STANDBY_OFF|CAL_READY|1"));
    Serial.println(F("CMD_ACK|STARTUP_CALIBRATE|OK"));
    return true;
  }
  lcdShow(F("CALIBRATION FAIL"), F("POWER OFF"));
  Serial.println(F("STARTUP_CHECK|NOT_READY|POWER_OFF"));
  Serial.println(F("POWER_STATE|CALIBRATION_FAILED|CAL_READY|0"));
  Serial.println(F("CMD_ACK|STARTUP_CALIBRATE|FAILED|CALIBRATION_NOT_READY"));
  return false;
}

bool waitForFault() {
  unsigned long started = millis();
  while (millis() - started < CAL_FAULT_TIMEOUT_MS) {
    if (serialCancelRequested()) return false;
    float current = readCurrent();
    if (current >= SHORT_MIN) return true;
    delay(80);
  }
  return false;
}

bool waitForRelease() {
  unsigned long started = millis();
  while (millis() - started < CAL_RELEASE_TIMEOUT_MS) {
    if (serialCancelRequested()) return false;
    float current = readCurrent();
    if (current <= NORMAL_MAX) return true;
    delay(80);
  }
  return false;
}

bool averagedSignature(float &a, float &b, float &current) {
  float sumA = 0.0, sumB = 0.0, sumI = 0.0;
  for (uint8_t i = 0; i < SIGNATURE_SAMPLES; i++) {
    if (serialCancelRequested()) return false;
    sumA += readVoltage(POINT_A);
    sumB += readVoltage(POINT_B);
    sumI += readCurrent();
    delay(SIGNATURE_SAMPLE_DELAY_MS);
  }
  a = sumA / SIGNATURE_SAMPLES;
  b = sumB / SIGNATURE_SAMPLES;
  current = sumI / SIGNATURE_SAMPLES;
  return current >= SHORT_MIN;
}

bool runZoneCalibration() {
  if (faultLatched || !openThresholdCalibratedThisBoot || !voltageCalibrationReady) {
    Serial.println(F("CAL_STATUS|FAILED|LINE_NOT_READY"));
    lcdShow(F("CAL FAILED"), F("LINE NOT READY"));
    return false;
  }

  calibrationRunning = true;
  calibrationCancelled = false;
  emergencyTripDuringCalibration = false;
  setBuzzer(false);
  setRelay(true);
  delay(500);

  float initialA = readVoltage(POINT_A);
  float initialB = readVoltage(POINT_B);
  float initialCurrent = readCurrent();
  const char *initialZone = openZone(initialA, initialB);

  if (strcmp(initialZone, "ZONE C") != 0 || initialCurrent < openThreshold || initialCurrent > NORMAL_MAX) {
    setRelay(false);
    calibrationRunning = false;
    Serial.println(F("CAL_STATUS|FAILED|LINE_NOT_NORMAL"));
    lcdShow(F("CAL FAILED"), F("LINE NOT NORMAL"));
    return false;
  }

  Serial.println(F("CAL_STATUS|STARTED"));
  lcdShow(F("ZONE CALIBRATION"), F("A THEN B THEN C"));

  Signature oldA = sigA, oldB = sigB, oldC = sigC;
  bool success = true;

  for (byte z = 1; z <= 3; z++) {
    const char *zoneName = z == 1 ? "A" : (z == 2 ? "B" : "C");
    char line2[17];
    snprintf(line2, sizeof(line2), "ZONE %s", zoneName);
    lcdShow(F("PRESS FAULT"), line2);

    Serial.print(F("CAL_STATUS|READY|ZONE ")); Serial.println(zoneName);

    if (!waitForFault()) {
      success = false;
      Serial.println(calibrationCancelled ? F("CAL_STATUS|CANCELLED") : F("CAL_STATUS|FAILED|FAULT_TIMEOUT"));
      break;
    }

    delay(250);
    float a = 0.0, b = 0.0, current = 0.0;
    if (!averagedSignature(a, b, current)) {
      success = false;
      Serial.println(calibrationCancelled ? F("CAL_STATUS|CANCELLED") : F("CAL_STATUS|FAILED|UNSTABLE_SIGNATURE"));
      break;
    }

    captureSignature(z, a, b, current);
    char line1[17];
    snprintf(line1, sizeof(line1), "ZONE %s SAVED", zoneName);
    lcdShow(line1, F("RELEASE FAULT"));

    if (!waitForRelease()) {
      success = false;
      Serial.println(calibrationCancelled ? F("CAL_STATUS|CANCELLED") : F("CAL_STATUS|FAILED|RELEASE_TIMEOUT"));
      break;
    }
    delay(400);
  }

  setRelay(false);
  calibrationRunning = false;

  if (emergencyTripDuringCalibration) {
    faultLatched = true;
    copyText(latchedFaultType, sizeof(latchedFaultType), "MANUAL TRIP");
    copyText(latchedFaultZone, sizeof(latchedFaultZone), "NONE");
    setBuzzer(true);
    Serial.println(F("CAL_STATUS|CANCELLED|EMERGENCY_TRIP"));
    lcdShow(F("CAL CANCELLED"), F("EMERGENCY TRIP"));
    return false;
  }

  if (success) {
    saveSignatures();
    faultLatched = false;
    clearFaultCandidate();
    setBuzzer(false);
    lcdShow(F("CALIBRATION"), F("COMPLETE - OFF"));
    Serial.println(F("CAL_STATUS|COMPLETE"));
    Serial.println(F("CAL_MEMORY|SAVED"));
    return true;
  }

  sigA = oldA; sigB = oldB; sigC = oldC;
  lcdShow(F("CALIBRATION"), F("FAILED - OFF"));
  return false;
}

void latchFault(const char *faultType, const char *zone) {
  faultLatched = true;
  copyText(latchedFaultType, sizeof(latchedFaultType), faultType);
  copyText(latchedFaultZone, sizeof(latchedFaultZone), zone);
  clearFaultCandidate();
  setRelay(false);
  setBuzzer(true);
  lcdShow(faultType, zone);
}

bool controlledRestore(char *reason, size_t reasonSize) {
  if (!openThresholdCalibratedThisBoot || !voltageCalibrationReady) {
    copyText(reason, reasonSize, "CALIBRATION REQUIRED");
    setRelay(false);
    setBuzzer(true);
    return false;
  }

  setBuzzer(false);
  setRelay(true);
  delay(RESTORE_SETTLE_MS);

  // Judge the restored line over several checks instead of one snapshot taken
  // right after the relay closes. Healthy = 3 consecutive good checks. A fault is
  // declared only if the line is still bad after the window, or a real SHORT
  // persists for several consecutive checks.
  float a = 0.0, b = 0.0, current = 0.0;
  uint8_t goodRun = 0;
  uint8_t shortRun = 0;
  for (uint8_t n = 0; n < RESTORE_MAX_CHECKS; n++) {
    a = readVoltage(POINT_A);
    b = readVoltage(POINT_B);
    float current1 = readCurrent();
    float current2 = readCurrent();
    current = (current1 + current2) * 0.5;
    updateCurrentFilter(current);

    bool healthyPoints = !strcmp(classifyPoint(a, healthyVoltageA), "HIGH") &&
                         !strcmp(classifyPoint(b, healthyVoltageB), "HIGH");
    bool healthyNow = healthyPoints && current >= openThreshold && current <= NORMAL_MAX;

    if (healthyNow) {
      shortRun = 0;
      if (++goodRun >= RESTORE_GOOD_NEEDED) {
        faultLatched = false;
        copyText(latchedFaultType, sizeof(latchedFaultType), "");
        copyText(latchedFaultZone, sizeof(latchedFaultZone), "NONE");
        clearFaultCandidate();
        setBuzzer(false);
        copyText(reason, reasonSize, "NORMAL");
        return true;
      }
    } else {
      goodRun = 0;
      if (current >= SHORT_MIN) {
        if (++shortRun >= RESTORE_SHORT_CONFIRM_CHECKS) break;   // real short: cut power now
      } else {
        shortRun = 0;
      }
    }
    delay(RESTORE_CHECK_INTERVAL_MS);
  }

  const char *zone = openZone(a, b);

  if (current >= SHORT_MIN) {
    zone = nearestShortZone(a, b, current);
    snprintf(reason, reasonSize, "SHORT %s", zone);
    copyText(latchedFaultType, sizeof(latchedFaultType), "SHORT");
  } else if (current < openThreshold && strcmp(zone, "UNKNOWN") != 0) {
    snprintf(reason, reasonSize, "OPEN %s", zone);
    copyText(latchedFaultType, sizeof(latchedFaultType), "OPEN");
  } else {
    zone = "UNKNOWN";
    copyText(reason, reasonSize, "UNSAFE RESTORE");
    copyText(latchedFaultType, sizeof(latchedFaultType), "OPEN");
  }

  copyText(latchedFaultZone, sizeof(latchedFaultZone), zone);
  faultLatched = true;
  setRelay(false);
  setBuzzer(true);
  return false;
}

void processCommand(const char *command) {
  if (!strcmp(command, "STARTUP_CALIBRATE")) {
    runStartupCalibration();
    return;
  }

  if (!strcmp(command, "CALIBRATE") || !strcmp(command, "CALIBRATE_ZONES")) {
    runZoneCalibration();
    return;
  }

  if (!strcmp(command, "CALIBRATE_CANCEL") || !strcmp(command, "ZERO_CALIBRATE_CANCEL")) {
    calibrationCancelled = true;
    Serial.print(F("CMD_ACK|")); Serial.print(command); Serial.println(F("|OK"));
    return;
  }

  if (!strcmp(command, "POWER|TRIP")) {
    faultLatched = true;
    copyText(latchedFaultType, sizeof(latchedFaultType), "MANUAL TRIP");
    copyText(latchedFaultZone, sizeof(latchedFaultZone), "NONE");
    clearFaultCandidate();
    setRelay(false);
    setBuzzer(true);
    lcdShow(F("EMERGENCY TRIP"), F("RELAY OFF"));
    Serial.println(F("CMD_ACK|POWER_TRIP|OK"));
    return;
  }

  if (!strcmp(command, "POWER|RESTORE")) {
    if (!openThresholdCalibratedThisBoot || !voltageCalibrationReady) {
      Serial.println(F("CMD_ACK|POWER_RESTORE|BLOCKED_UNSAFE|CALIBRATION_REQUIRED"));
      return;
    }
    if (!faultLatched && relayOn) {
      Serial.println(F("CMD_ACK|POWER_RESTORE|ALREADY_ON"));
      return;
    }

    char reason[32];
    bool ok = controlledRestore(reason, sizeof(reason));
    if (ok) {
      setBuzzer(false);
      lcdShow(F("POWER"), F("RESTORED"));
      Serial.println(F("CMD_ACK|POWER_RESTORE|OK"));
    } else {
      lcdShow(F("RESTORE BLOCKED"), reason);
      Serial.print(F("CMD_ACK|POWER_RESTORE|BLOCKED_UNSAFE|"));
      Serial.println(reason);
    }
    return;
  }

  if (!strcmp(command, "POWER|STATUS")) {
    Serial.print(F("POWER|"));
    Serial.println(relayOn ? F("ON") : F("TRIPPED"));
    return;
  }
}

void emitTelemetry() {
  float voltageA = readVoltage(POINT_A);
  float voltageB = readVoltage(POINT_B);
  float current = readCurrent();
  updateCurrentFilter(current);

  const char *status = "STANDBY";
  const char *zone = "NONE";
  const char *reportFault = faultLatched && latchedFaultType[0] ? latchedFaultType : "NONE";
  const char *reportFaultZone = faultLatched && latchedFaultZone[0] ? latchedFaultZone : "NONE";

  if (faultLatched && !relayOn) {
    if (!strcmp(latchedFaultType, "OPEN") || !strcmp(latchedFaultType, "SHORT")) {
      status = latchedFaultType;
      zone = latchedFaultZone;
    } else {
      status = "TRIPPED";
      zone = "NONE";
    }
  } else if (relayOn) {
    const char *candidateZone = openZone(voltageA, voltageB);

    if (faultCandidate) {
      unsigned long required = !strcmp(faultCandidateType, "SHORT") ? SHORT_CONFIRM_MS : OPEN_CONFIRM_MS;
      if (millis() - faultSince < required) {
        status = "NORMAL";
        zone = "NONE";
      } else {
        status = faultCandidateType;
        zone = faultCandidateZone;
      }
    } else if (current >= SHORT_MIN) {
      status = "SHORT";
      zone = nearestShortZone(voltageA, voltageB, current);
    } else if (isOpenCandidate(current) && strcmp(candidateZone, "UNKNOWN") != 0) {
      status = "OPEN";
      zone = candidateZone;
    } else {
      status = "NORMAL";
      zone = "NONE";
    }
  }

  Serial.print(F("DATA|"));
  Serial.print(voltageA, 2); Serial.print(F("|"));
  Serial.print(voltageB, 2); Serial.print(F("|"));
  Serial.print(current, 2); Serial.print(F("|"));
  Serial.print(status); Serial.print(F("|"));
  Serial.print(zone); Serial.print(F("|RELAY|"));
  Serial.print(relayOn ? F("ON") : F("TRIPPED"));
  Serial.print(F("|FAULT|"));
  Serial.print(reportFault); Serial.print(F("|"));
  Serial.print(reportFaultZone);
  Serial.print(F("|POWERSTATE|"));
  if (faultLatched && !relayOn) {
    if (!strcmp(latchedFaultType, "MANUAL TRIP")) Serial.print(F("MANUAL_TRIP"));
    else if (!strcmp(latchedFaultType, "OPEN") || !strcmp(latchedFaultType, "SHORT")) Serial.print(F("FAULT_TRIPPED"));
    else Serial.print(F("TRIPPED_UNKNOWN"));
  } else if (relayOn) {
    Serial.print(!strcmp(status, "NORMAL") ? F("ONLINE") : F("FAULT_CANDIDATE"));
  } else if (!openThresholdCalibratedThisBoot) {
    Serial.print(F("CALIBRATION_FAILED"));
  } else {
    Serial.print(F("STANDBY_OFF"));
  }
  Serial.print(F("|CAL_READY|")); Serial.println(openThresholdCalibratedThisBoot ? F("1") : F("0"));

  lcdRenderTelemetry(status, current, zone);
}

void setup() {
  Serial.begin(9600);
  Serial.println(F("BOOT|START"));

  pinMode(RELAY_PIN, OUTPUT);
  pinMode(BUZZER_PIN, OUTPUT);
  digitalWrite(RELAY_PIN, HIGH); // active-low relay OFF
  relayOn = false;
  setBuzzer(false);

  lcd.init();
  lcd.backlight();
  lcdShow(F("FAULT DETECTOR"), F("SAFE BOOT"));
  delay(800);

  loadCalibrationAndSignatures();

  // Never use an EEPROM OPEN threshold as the automatic decision threshold
  // until this boot has measured a healthy energized load. A failed calibration
  // leaves the device safely OFF and RESTORE is rejected until calibration succeeds.
  openThresholdCalibratedThisBoot = false;
  voltageCalibrationReady = false;
  currentFilterReady = false;

  bool zeroOk = calibrateZeroCurrent();
  bool thresholdOk = false;
  if (zeroOk) thresholdOk = calibrateOpenThreshold();

  setRelay(false);
  if (zeroOk && thresholdOk && openThresholdCalibratedThisBoot && voltageCalibrationReady) {
    setBuzzer(false);
    lcdShow(F("SYSTEM READY"), F("POWER OFF"));
    Serial.println(F("STARTUP_CHECK|READY|POWER_OFF"));
    Serial.print(F("POWER_STATE|STANDBY_OFF|CAL_READY|")); Serial.println(F("1"));
  } else {
    setBuzzer(false);
    lcdShow(F("CALIBRATION FAIL"), F("POWER OFF"));
    Serial.println(F("STARTUP_CHECK|NOT_READY|POWER_OFF"));
    Serial.print(F("POWER_STATE|CALIBRATION_FAILED|CAL_READY|")); Serial.println(F("0"));
  }
  Serial.print(F("OPEN_THRESHOLD|")); Serial.println(openThreshold, 3);
  Serial.print(F("HEALTHY_BASELINE|")); Serial.println(normalCurrentBaseline, 3);
}

void loop() {
  if (Serial.available() && !calibrationRunning) {
    char command[48];
    if (readCommand(command, sizeof(command))) processCommand(command);
  }

  if (calibrationRunning) return;

  float voltageA = readVoltage(POINT_A);
  float voltageB = readVoltage(POINT_B);
  float current = readCurrent();
  updateCurrentFilter(current);

  if (faultLatched && !relayOn) {
    setBuzzer(true);
  } else if (relayOn) {
    updateAdaptiveBaseline(current, voltageA, voltageB);

    const char *observedStatus = "NORMAL";
    const char *observedZone = "NONE";
    const char *candidateZone = openZone(voltageA, voltageB);

    // SHORT always has priority and uses raw averaged current.
    if (current >= SHORT_MIN) {
      observedStatus = "SHORT";
      observedZone = nearestShortZone(voltageA, voltageB, current);
    }
    // OPEN uses filtered current + a physically valid, stable zone.
    else if (isOpenCandidate(current) && strcmp(candidateZone, "UNKNOWN") != 0) {
      observedStatus = "OPEN";
      observedZone = candidateZone;
    }

    if (!strcmp(observedStatus, "OPEN") || !strcmp(observedStatus, "SHORT")) {
      if (!faultCandidate) {
        startFaultCandidate(observedStatus, observedZone);
      } else if (!faultCandidateStillMatches(observedStatus, observedZone)) {
        startFaultCandidate(observedStatus, observedZone);
      }

      unsigned long required = !strcmp(observedStatus, "SHORT") ? SHORT_CONFIRM_MS : OPEN_CONFIRM_MS;
      if (millis() - faultSince >= required) {
        latchFault(observedStatus, observedZone);
      } else {
        setBuzzer(false);
      }
    } else {
      clearFaultCandidate();
      setBuzzer(false);
    }
  }

  emitTelemetry();
  delay(350);
}
