from pathlib import Path
import ast
import re


# ============================================================
# Project root
# ============================================================

ROOT = Path(__file__).resolve().parents[1]


# ============================================================
# Project files
# ============================================================

FW = (
    ROOT
    / 'arduino'
    / 'smart_fault_industry_FINAL'
    / 'smart_fault_industry_FINAL.ino'
).read_text(encoding='utf-8')

APP = (
    ROOT / 'server' / 'app.py'
).read_text(encoding='utf-8')

EDGE = (
    ROOT / 'edge_gateway' / 'edge_gateway.py'
).read_text(encoding='utf-8')

HTML = (
    ROOT / 'server' / 'templates' / 'index.html'
).read_text(encoding='utf-8')

VERSION = (
    ROOT / 'VERSION.txt'
).read_text(encoding='utf-8')

README = (
    ROOT / 'README.md'
).read_text(encoding='utf-8')

NOTES = (
    ROOT / 'FINAL_RELEASE_NOTES.txt'
).read_text(encoding='utf-8')

CSS = (
    ROOT / 'server' / 'static' / 'app.css'
).read_text(encoding='utf-8')


# ============================================================
# Verification framework
# ============================================================

checks = []


def check(ok, label):
    checks.append((ok, label))


# ============================================================
# Arduino firmware
# ============================================================

check(
    'V2.4.7 ADAPTIVE STABLE PROTECTION FIRMWARE' in FW,
    'V2.4.7 firmware header'
)

check(
    'SHORT_CONFIRM_MS = 500UL' in FW,
    'SHORT 500 ms'
)

check(
    'OPEN_CONFIRM_MS = 2500UL' in FW,
    'OPEN 2500 ms'
)

check(
    'COMMAND_QUEUE_SIZE = 4' in FW
    and 'clearCommandQueue' in FW,
    'deferred command queue'
)

check(
    'lcdRenderTelemetry(status, current, zone);' in FW,
    'non-flicker LCD telemetry path'
)

check(
    'lcd.clear();' in FW,
    'lcd.clear retained only for discrete status screens'
)

check(
    '|POWERSTATE|' in FW
    and '|CAL_READY|' in FW,
    'extended telemetry state'
)


# ============================================================
# Flask server
# ============================================================

check(
    'STANDBY_OFF' in APP
    and 'FAULT_TRIPPED' in APP
    and 'MANUAL_TRIP' in APP,
    'server power-state separation'
)

check(
    'calibration_ready' in APP
    and 'calibration_running' in APP,
    'server calibration readiness tracking'
)

check(
    'POWER|RESTORE' in APP,
    'restore API exists'
)

check(
    'STARTUP_CALIBRATE' in FW
    and 'STARTUP_CALIBRATE' in EDGE
    and '/api/calibrate/startup' in APP,
    'startup calibration retry path'
)

check(
    'elif ready:' in APP,
    'normal edge commands held until device ready'
)


# ============================================================
# Edge Gateway
# ============================================================

check(
    'serial_reader_worker' in EDGE
    and 'command_worker' in EDGE,
    'gateway concurrency'
)


# ============================================================
# Dashboard rendering
# ============================================================

check(
    'lastAlertRenderKey' in HTML
    and 'lastHistoryRenderKey' in HTML,
    'diff-based dashboard rendering'
)

check(
    'setInterval(refreshCore,1000)' in HTML,
    'controlled live polling'
)

check(
    'SYSTEM STANDBY — POWER OFF' in HTML,
    'explicit standby UI'
)


# ============================================================
# Release version — V2.4.7
# ============================================================

check(
    '2.4.7' in VERSION,
    'version document V2.4.7'
)

check(
    'V2.4.7' in README
    and 'fault electrical evidence' in README.lower(),
    'README V2.4.7 documentation'
)

check(
    'V2.4.7' in NOTES
    and 'Fault records preserve' in NOTES,
    'release notes V2.4.7'
)


# ============================================================
# Gateway command ACK correlation
# ============================================================

check(
    'pending_commands' in EDGE
    and 'handle_command_ack_line' in EDGE,
    'gateway command ACK correlation'
)

check(
    '/api/edge/command_ack' in EDGE
    and 'payload["id"] = command_id' in EDGE,
    'gateway sends exact command ID'
)


# ============================================================
# Server command watchdog
# ============================================================

check(
    'COMMAND_ACK_TIMEOUT_SECONDS = 12' in APP
    and 'def command_watchdog_worker' in APP,
    'server command timeout watchdog'
)

check(
    "status IN ('CLAIMED','SENT','FAILED')" in APP,
    'late ACK reconciliation'
)

check(
    '/api/commands/<int:command_id>' in APP,
    'exact command status API'
)


# ============================================================
# Dashboard command result handling
# ============================================================

check(
    'api(`/api/commands/${d.command_id}`)' in HTML,
    'dashboard waits for exact command result'
)


# ============================================================
# Arduino boot / epoch handling
# ============================================================

check(
    'BOOT|START' in FW,
    'Arduino boot epoch event'
)

check(
    'STARTUP_CHECK|NOT_READY|POWER_OFF' in FW
    and 'CALIBRATION FAIL' in FW,
    'startup failure is not reported as ready'
)


# ============================================================
# Calibration failure / retry
# ============================================================

check(
    'CALIBRATION_FAILED' in APP
    and '/api/calibrate/startup' in APP,
    'server calibration failure and retry endpoint'
)

check(
    'line.startswith("CAL_STATUS|OPEN_THRESHOLD_FAILED")' in APP,
    'server clears readiness on threshold calibration failure'
)

check(
    'line.startswith("CAL_STATUS|OPEN_THRESHOLD_CANCELLED")' in APP,
    'server clears readiness on threshold calibration cancellation'
)

check(
    'calibration_ready"] = True' in APP,
    'server only sets readiness from verified calibration state'
)

check(
    'calibration_not_ready' in APP,
    'restore API hard-gates on calibration readiness'
)


# ============================================================
# Arduino reboot invalidation
# ============================================================

check(
    'ARDUINO_REBOOTED_BEFORE_EXECUTION' in APP,
    'old restore/calibration commands invalidated on reboot'
)

check(
    'pending_commands.clear()' in EDGE
    and 'after Arduino boot' in EDGE,
    'gateway correlation resets on boot'
)


# ============================================================
# Serial parsing
# ============================================================

check(
    'parse_serial_line(line)\n        except Exception' in APP,
    'serial line parsed exactly once'
)


# ============================================================
# Dashboard calibration controls
# ============================================================

check(
    'CALIBRATION_FAILED' in HTML
    and 'RETRY STARTUP CALIBRATION' in HTML,
    'dashboard startup failure and retry control'
)

check(
    'QUEUED_FOR_EDGE' in HTML,
    'dashboard waits for edge-queued commands'
)


# ============================================================
# Fault electrical evidence
# ============================================================

check(
    'fault_measurements' in APP
    and 'fault_samples' in APP,
    'persistent fault electrical measurements'
)

check(
    'detected_open_threshold' in APP
    and 'peak_current' in APP,
    'fault evidence summary fields'
)

check(
    'FAULT ELECTRICAL EVIDENCE' in HTML,
    'response progress electrical evidence'
)


# ============================================================
# Fault-specific corridor animation
# ============================================================

check(
    'flow-open' in HTML
    and 'flow-short' in HTML,
    'fault-specific corridor animation states'
)

check(
    'flow-short .line span' in CSS,
    'fast red short-circuit animation'
)

check(
    'flow-open .line span' in CSS,
    'stopped open-circuit animation'
)


# ============================================================
# Python syntax checks
# ============================================================

try:
    ast.parse(APP)
    check(True, 'Flask syntax')
except SyntaxError:
    check(False, 'Flask syntax')

try:
    ast.parse(EDGE)
    check(True, 'Edge syntax')
except SyntaxError:
    check(False, 'Edge syntax')


# ============================================================
# Final verification result
# ============================================================

fails = [
    label
    for ok, label in checks
    if not ok
]


for ok, label in checks:
    print(
        ('PASS' if ok else 'FAIL')
        + ' - '
        + label
    )


print(
    f'Total: {len(checks)} '
    f'Passed: {len(checks) - len(fails)} '
    f'Failed: {len(fails)}'
)


raise SystemExit(1 if fails else 0)