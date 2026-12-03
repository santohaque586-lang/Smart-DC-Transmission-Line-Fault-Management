from pathlib import Path
import re
ROOT=Path(__file__).resolve().parents[1]
FW=(ROOT/'arduino'/'smart_fault_industry_FINAL.ino').read_text(encoding='utf-8')
APP=(ROOT/'server'/'app.py').read_text(encoding='utf-8')
HTML=(ROOT/'server'/'templates'/'index.html').read_text(encoding='utf-8')
EDGE=(ROOT/'edge_gateway'/'edge_gateway.py').read_text(encoding='utf-8')

def has(s): return s in FW

assert 'V2.4 ADAPTIVE STABLE PROTECTION FIRMWARE' in FW
assert 'COMMAND_QUEUE_SIZE = 4' in FW
assert 'clearCommandQueue();' in FW
assert 'lcdRenderTelemetry(status, current, zone);' in FW
assert 'STARTUP_CHECK|READY|POWER_OFF' in FW
assert 'POWERSTATE' in FW and 'CAL_READY' in FW
assert 'STANDBY_OFF' in APP and 'FAULT_TRIPPED' in APP
assert 'calibration_ready' in APP
assert 'serial_reader_worker' in EDGE and 'command_worker' in EDGE
assert 'lastAlertRenderKey' in HTML and 'lastHistoryRenderKey' in HTML
assert 'SYSTEM STANDBY — POWER OFF' in HTML
print('V2.4 invariants: PASS')
