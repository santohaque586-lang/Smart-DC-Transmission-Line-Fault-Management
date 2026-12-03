import csv
import io
import os
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path

from flask import Flask, jsonify, render_template, request, session, redirect, url_for
from werkzeug.security import generate_password_hash, check_password_hash

try:
    import serial
except ImportError:
    serial = None

BASE = Path(__file__).resolve().parent
DB = BASE / "app.db"

app = Flask(__name__, template_folder="templates", static_folder="static")
app.secret_key = os.getenv("SECRET_KEY", "CHANGE_ME_BEFORE_ONLINE")
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.getenv("COOKIE_SECURE", "0") == "1"

PORT = int(os.getenv("PORT", "5000"))
BAUD = int(os.getenv("BAUD", "9600"))
ARDUINO_PORT = os.getenv("ARDUINO_PORT", "COM7")
LOCAL_SERIAL = os.getenv("LOCAL_SERIAL", "0") == "1"
EDGE_TOKEN = os.getenv("EDGE_DEVICE_TOKEN", "CHANGE_ME_EDGE_TOKEN")
SESSION_IDLE_SECONDS = 3600
COMMAND_ACK_TIMEOUT_SECONDS = 12
RESTORE_INFLIGHT_MAX_SECONDS = 15

latest = {
    "a": None,
    "b": None,
    "current": None,
    "status": "OFFLINE",
    "zone": "NONE",
    "relay": "UNKNOWN",
    "fault_type": "NONE",
    "fault_zone": "NONE",
    "timestamp": None,
    "arduino_connected": False,
    "calibration": "UNKNOWN",
    "open_threshold": None,
    "power_state": "OFFLINE",
    "calibration_running": False,
    "calibration_ready": False,
}
history = []
serial_port = None
serial_lock = threading.Lock()
last_state = None
_on_cleanup_done = False
last_telemetry_time = 0.0

READ_ONLY_API = {
    "/api/me",
    "/api/live",
    "/api/history",
    "/api/alerts",
    "/api/service",
}


def now():
    return datetime.now(timezone.utc).isoformat()


def db():
    conn = sqlite3.connect(DB, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_column(conn, table, column, definition):
    cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def cleanup_duplicate_alerts(conn):
    """Audit duplicate active alerts without changing their lifecycle state.

    An alert may only become RESOLVED through the explicit technician
    workflow. Automatically resolving duplicates here caused a serious bug:
    restarting the Flask server could make a real active fault appear fixed
    without any technician action.
    """
    rows = conn.execute(
        """SELECT zone, GROUP_CONCAT(id) AS ids, COUNT(*) AS n
           FROM alerts
           WHERE state IN ('NEW','ACKNOWLEDGED')
           GROUP BY zone
           HAVING COUNT(*) > 1"""
    ).fetchall()
    for row in rows:
        ids = [int(x) for x in row["ids"].split(",") if x]
        conn.execute(
            """INSERT INTO events(created_at,username,event_type,details)
               VALUES(?,?,?,?)""",
            (now(), "SYSTEM", "DUPLICATE_ACTIVE_ALERT_DETECTED",
             f"zone={row['zone']}; active_alert_ids={ids}; no alert was auto-resolved"),
        )


def init_db():
    conn = db()
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY,
        username TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        role TEXT NOT NULL,
        technician_zone TEXT DEFAULT '',
        active INTEGER DEFAULT 1,
        created_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS alerts (
        id INTEGER PRIMARY KEY,
        created_at TEXT NOT NULL,
        status TEXT NOT NULL,
        zone TEXT NOT NULL,
        current REAL,
        point_a REAL,
        point_b REAL,
        severity TEXT NOT NULL,
        state TEXT DEFAULT 'NEW',
        assigned_to TEXT DEFAULT '',
        acknowledged_by TEXT DEFAULT '',
        acknowledged_at TEXT DEFAULT '',
        assigned_at TEXT DEFAULT '',
        resolved_by TEXT DEFAULT '',
        resolved_at TEXT DEFAULT ''
    );

    CREATE TABLE IF NOT EXISTS alert_actions (
        id INTEGER PRIMARY KEY,
        alert_id INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        action TEXT NOT NULL,
        username TEXT NOT NULL,
        details TEXT DEFAULT '',
        FOREIGN KEY(alert_id) REFERENCES alerts(id)
    );

    CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY,
        created_at TEXT NOT NULL,
        username TEXT,
        event_type TEXT NOT NULL,
        details TEXT
    );

    CREATE TABLE IF NOT EXISTS commands (
        id INTEGER PRIMARY KEY,
        created_at TEXT NOT NULL,
        requested_by TEXT NOT NULL,
        command TEXT NOT NULL,
        status TEXT DEFAULT 'QUEUED',
        result TEXT DEFAULT '',
        completed_at TEXT DEFAULT '',
        claimed_at TEXT DEFAULT '',
        claim_owner TEXT DEFAULT ''
    );

    CREATE TABLE IF NOT EXISTS service_tickets (
        id INTEGER PRIMARY KEY,
        created_at TEXT NOT NULL,
        zone TEXT NOT NULL,
        title TEXT NOT NULL,
        description TEXT NOT NULL,
        priority TEXT DEFAULT 'NORMAL',
        state TEXT DEFAULT 'OPEN',
        assigned_to TEXT DEFAULT '',
        created_by TEXT NOT NULL,
        closed_by TEXT DEFAULT '',
        closed_at TEXT DEFAULT ''
    );

    CREATE TABLE IF NOT EXISTS fault_measurements (
        id INTEGER PRIMARY KEY,
        alert_id INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        current REAL,
        point_a REAL,
        point_b REAL,
        open_threshold REAL,
        FOREIGN KEY(alert_id) REFERENCES alerts(id)
    );
    CREATE INDEX IF NOT EXISTS idx_fault_measurements_alert_time
        ON fault_measurements(alert_id, id);
    """)

    ensure_column(conn, "commands", "claimed_at", "TEXT DEFAULT ''")
    ensure_column(conn, "commands", "claim_owner", "TEXT DEFAULT ''")
    ensure_column(conn, "alerts", "acknowledged_at", "TEXT DEFAULT ''")
    ensure_column(conn, "alerts", "assigned_at", "TEXT DEFAULT ''")
    # Preserve a fault's electrical evidence independently from the latest
    # telemetry value.  These fields survive resolution and are shown in the
    # RESPONSE PROGRESS section.
    ensure_column(conn, "alerts", "detected_current", "REAL")
    ensure_column(conn, "alerts", "detected_point_a", "REAL")
    ensure_column(conn, "alerts", "detected_point_b", "REAL")
    ensure_column(conn, "alerts", "detected_open_threshold", "REAL")
    ensure_column(conn, "alerts", "peak_current", "REAL")
    ensure_column(conn, "alerts", "min_point_a", "REAL")
    ensure_column(conn, "alerts", "max_point_a", "REAL")
    ensure_column(conn, "alerts", "min_point_b", "REAL")
    ensure_column(conn, "alerts", "max_point_b", "REAL")
    ensure_column(conn, "alerts", "fault_samples", "INTEGER DEFAULT 0")

    # Prevent concurrent telemetry requests from creating two active workflow
    # records for the same zone. The partial index is valid for SQLite and does
    # not affect historical RESOLVED records.
    active_duplicates = conn.execute(
        """SELECT 1 FROM alerts
           WHERE state IN ('NEW','ACKNOWLEDGED')
           GROUP BY zone HAVING COUNT(*) > 1 LIMIT 1"""
    ).fetchone()
    if not active_duplicates:
        conn.execute(
            """CREATE UNIQUE INDEX IF NOT EXISTS idx_alerts_one_active_per_zone
               ON alerts(zone) WHERE state IN ('NEW','ACKNOWLEDGED')"""
        )

    defaults = [
        ("admin", "ChangeMeNow!", "admin", ""),
        ("manager", "ChangeMeNow!", "manager", ""),
        ("tech_a", "ChangeMeNow!", "technician", "ZONE A"),
        ("tech_b", "ChangeMeNow!", "technician", "ZONE B"),
        ("tech_c", "ChangeMeNow!", "technician", "ZONE C"),
        ("viewer", "ChangeMeNow!", "viewer", ""),
    ]

    for username, password, role, zone in defaults:
        try:
            conn.execute(
                """INSERT INTO users
                   (username,password_hash,role,technician_zone,created_at)
                   VALUES (?,?,?,?,?)""",
                (username, generate_password_hash(password), role, zone, now()),
            )
        except sqlite3.IntegrityError:
            pass

    cleanup_duplicate_alerts(conn)
    conn.commit()
    conn.close()


def audit(username, event_type, details):
    conn = db()
    conn.execute(
        "INSERT INTO events(created_at,username,event_type,details) VALUES(?,?,?,?)",
        (now(), username, event_type, details),
    )
    conn.commit()
    conn.close()


def alert_action(conn, alert_id, action, username, details=""):
    conn.execute(
        "INSERT INTO alert_actions(alert_id,created_at,action,username,details) VALUES(?,?,?,?,?)",
        (alert_id, now(), action, username, details),
    )


# An alert whose technician work is finished stays RESOLVED until the controlled
# restore completes. If it is never marked "restore completed" (restore attached
# to a newer alert, server restart, manual trip...) it becomes a stale token: it
# would hide the NEXT fault in the same zone (no alert, no technician) and could
# be mistaken for technician confirmation by the restore gate. Every fault
# episode is therefore CLOSED once power is back, and closed alerts never count.
def close_unrestored_alerts(conn, reason, actor="SYSTEM"):
    rows = conn.execute(
        """SELECT a.id FROM alerts a
           WHERE a.state='RESOLVED'
             AND NOT EXISTS (SELECT 1 FROM alert_actions y
                             WHERE y.alert_id=a.id
                               AND y.action IN ('POWER_RESTORE_COMPLETED','EPISODE_CLOSED'))"""
    ).fetchall()
    for r in rows:
        alert_action(conn, r["id"], "EPISODE_CLOSED", actor, reason)
    return len(rows)


def current_user():
    uid = session.get("uid")
    if not uid:
        return None

    conn = db()
    row = conn.execute(
        "SELECT * FROM users WHERE id=? AND active=1", (uid,)
    ).fetchone()
    conn.close()

    return dict(row) if row else None


def csrf_ok():
    token = session.get("csrf_token")
    supplied = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token")
    return bool(token and supplied and secrets.compare_digest(token, supplied))


@app.before_request
def protect_session_and_csrf():
    # Idle timeout, excluding dashboard polling requests so passive viewing does
    # not create an endlessly renewable login session.
    if session.get("uid"):
        last = session.get("last_activity", time.time())
        if time.time() - float(last) > SESSION_IDLE_SECONDS:
            session.clear()
            if request.path.startswith("/api/"):
                return jsonify(error="session_expired"), 401
            return redirect(url_for("login"))

        if request.path not in READ_ONLY_API and request.path not in ("/health", "/login"):
            session["last_activity"] = time.time()

    # Web/API state-changing requests require the session CSRF token.
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        if request.path.startswith("/api/edge/"):
            return None
        if request.path == "/login":
            return None
        if not csrf_ok():
            return jsonify(error="csrf_failed"), 403


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not current_user():
            if request.path.startswith("/api/"):
                return jsonify(error="login_required"), 401
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapper


def roles(*allowed):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user = current_user()
            if not user:
                return jsonify(error="login_required"), 401
            if user["role"] not in allowed:
                return jsonify(error="permission_denied"), 403
            return fn(*args, **kwargs)
        return wrapper
    return decorator


def serial_send(command):
    global serial_port

    if not LOCAL_SERIAL:
        return False, "EDGE_MODE"
    if serial is None:
        return False, "pyserial_not_installed"

    with serial_lock:
        try:
            if serial_port is None or not serial_port.is_open:
                serial_port = serial.Serial(ARDUINO_PORT, BAUD, timeout=1)
                time.sleep(1)
            serial_port.write((command + "\n").encode())
            serial_port.flush()
            return True, "SENT"
        except Exception as exc:
            latest["arduino_connected"] = False
            return False, str(exc)


def queue_command(requested_by, command):
    conn = db()
    cur = conn.execute(
        "INSERT INTO commands(created_at,requested_by,command) VALUES(?,?,?)",
        (now(), requested_by, command),
    )
    command_id = cur.lastrowid
    conn.commit()
    conn.close()

    if LOCAL_SERIAL:
        ok, result = serial_send(command)
        conn = db()
        conn.execute(
            "UPDATE commands SET status=?,result=?,completed_at=? WHERE id=?",
            ("SENT" if ok else "FAILED", result, now(), command_id),
        )
        conn.commit()
        conn.close()
        return command_id, ok, result

    return command_id, True, "QUEUED_FOR_EDGE"


def update_calibration(line):
    global last_telemetry_time
    latest["calibration"] = line
    latest["timestamp"] = now()
    latest["arduino_connected"] = True
    parts = line.split("|")
    if (line.startswith("CAL_STATUS|ZERO_STARTED") or
        line.startswith("CAL_STATUS|OPEN_THRESHOLD_STARTED") or
        line.startswith("CAL_STATUS|STARTED")):
        # Every new calibration cycle invalidates the previous boot's
        # readiness.  This prevents a stale CAL_READY=1 from authorizing
        # RESTORE after the Arduino has rebooted or a calibration has failed.
        latest["calibration_running"] = True
        latest["calibration_ready"] = False
        latest["power_state"] = "CALIBRATING"
    if line.startswith("CAL_STATUS|OPEN_THRESHOLD_CALIBRATED"):
        latest["calibration_ready"] = True
        latest["calibration_running"] = False
        try:
            latest["open_threshold"] = float(parts[2])
        except (ValueError, TypeError, IndexError):
            pass
    elif line.startswith("CAL_STATUS|ZERO_COMPLETE"):
        latest["calibration_running"] = True
    elif (line.startswith("CAL_STATUS|FAILED") or
          line.startswith("CAL_STATUS|CANCELLED") or
          line.startswith("CAL_STATUS|ZERO_FAILED") or
          line.startswith("CAL_STATUS|ZERO_CANCELLED") or
          line.startswith("CAL_STATUS|OPEN_THRESHOLD_FAILED") or
          line.startswith("CAL_STATUS|OPEN_THRESHOLD_CANCELLED")):
        # Do not leave the previous successful calibration state cached.
        latest["calibration_running"] = False
        latest["calibration_ready"] = False
        latest["power_state"] = "CALIBRATION_FAILED"
    elif line.startswith("CAL_STATUS|COMPLETE"):
        latest["calibration_running"] = False
        latest["calibration_ready"] = latest.get("calibration_ready", False)
    elif line.startswith("STARTUP_CHECK|READY"):
        latest["calibration_running"] = False
        latest["power_state"] = "STANDBY_OFF" if latest.get("relay") == "TRIPPED" else latest.get("power_state", "STANDBY_OFF")
    last_telemetry_time = time.time()


def apply_command_ack(command_text, status, result, command_id=None):
    conn = db()
    if command_id is not None:
        row = conn.execute(
            """SELECT * FROM commands
               WHERE id=? AND command=? AND status IN ('CLAIMED','SENT','FAILED')""",
            (int(command_id), command_text),
        ).fetchone()
    else:
        row = conn.execute(
            """SELECT * FROM commands
               WHERE command=? AND status IN ('CLAIMED','SENT')
               ORDER BY id ASC LIMIT 1""",
            (command_text,),
        ).fetchone()
    if row:
        # Permit a delayed real Arduino OK ACK to reconcile a transport timeout.
        # A delayed failure does not resurrect a command already failed by timeout.
        if row["status"] == "FAILED" and status != "OK":
            conn.close()
            return
        final_status = "COMPLETED" if status == "OK" else "FAILED"
        conn.execute(
            """UPDATE commands
               SET status=?,result=?,completed_at=?
               WHERE id=?""",
            (final_status, result, now(), row["id"]),
        )
        audit_user = row["requested_by"]
        conn.commit()
        conn.close()
        audit("SYSTEM", "COMMAND_RESULT", f"command={row['id']} {command_text} {final_status}: {result} (requested_by={audit_user})")
        if command_text == "POWER|RESTORE":
            conn2 = db()
            recent = conn2.execute(
                """SELECT id,resolved_at,status FROM alerts
                   WHERE state='RESOLVED' AND status IN ('OPEN','SHORT')
                   ORDER BY id DESC LIMIT 1"""
            ).fetchone()

            # Do not attach a restore to an unrelated historical fault. If an
            # operator manually tripped the relay after the last fault was
            # resolved, that restore belongs to the manual-trip cycle and is
            # already represented by the command/audit history.
            manual_trip = conn2.execute(
                """SELECT created_at FROM events
                   WHERE event_type='POWER_TRIP_REQUEST'
                   ORDER BY id DESC LIMIT 1"""
            ).fetchone()

            eligible = bool(recent)
            if eligible and manual_trip and recent["resolved_at"] and manual_trip["created_at"] > recent["resolved_at"]:
                eligible = False

            if eligible and final_status == "COMPLETED":
                already_logged = conn2.execute(
                    "SELECT 1 FROM alert_actions WHERE alert_id=? AND action='POWER_RESTORE_COMPLETED' LIMIT 1",
                    (recent["id"],),
                ).fetchone()
                if not already_logged:
                    alert_action(conn2, recent["id"], "POWER_RESTORE_COMPLETED", audit_user, result)
                    conn2.commit()
            if final_status == "COMPLETED":
                # Power is back: no earlier resolved alert may stay "pending restore".
                close_unrestored_alerts(conn2, "Power restored; earlier fault episode closed", audit_user)
                conn2.commit()
            elif eligible and final_status == "FAILED" and result.startswith("BLOCKED_UNSAFE"):
                # A technician RESOLVED action is a workflow claim, not proof
                # that the repaired circuit is electrically safe. If the
                # Arduino controlled re-energization test rejects the restore,
                # reopen the same fault so the technician must inspect it again.
                conn2.execute(
                    """UPDATE alerts
                       SET state='ACKNOWLEDGED'
                       WHERE id=? AND state='RESOLVED'""",
                    (recent["id"],),
                )
                alert_action(
                    conn2, recent["id"], "RESTORE_FAILED_REOPENED", "SYSTEM",
                    f"Controlled restore rejected by Arduino: {result}; technician inspection required again.",
                )
                conn2.commit()
                audit(
                    "SYSTEM", "ALERT_REOPENED_AFTER_FAILED_RESTORE",
                    f"Alert {recent['id']} reopened after blocked restore: {result}",
                )
            conn2.close()
    else:
        conn.close()


def derive_power_state(status, relay, fault_type, calibration_running=False):
    status = str(status).upper()
    relay = str(relay).upper()
    fault_type = str(fault_type).upper() if fault_type else "NONE"
    if calibration_running:
        return "CALIBRATING"
    if relay == "ON":
        if status in ("OPEN", "SHORT"):
            return "FAULT_CANDIDATE"
        return "ONLINE"
    if relay == "TRIPPED":
        if status == "STANDBY" and fault_type == "NONE":
            return "STANDBY_OFF"
        if fault_type == "MANUAL TRIP":
            return "MANUAL_TRIP"
        if status in ("OPEN", "SHORT") or fault_type in ("OPEN", "SHORT"):
            return "FAULT_TRIPPED"
        return "TRIPPED_UNKNOWN"
    return "OFFLINE"


def process_live(a, b, current, status, zone, relay, fault_type="NONE", fault_zone="NONE", calibration="UNKNOWN", power_state=None, cal_ready=None):
    global last_state, last_telemetry_time, _on_cleanup_done

    status = str(status).upper()
    zone = str(zone)
    relay = str(relay).upper()
    fault_type = str(fault_type).upper() if fault_type else "NONE"
    fault_zone = str(fault_zone) if fault_zone else "NONE"

    # Once the Arduino has physically latched a fault and opened the relay,
    # its explicit FAULT zone is authoritative. A transient `zone` field from
    # the same packet stream must not create a second workflow in another zone.
    if (relay == "TRIPPED" and status in ("OPEN", "SHORT")
            and fault_type == status
            and fault_zone in ("ZONE A", "ZONE B", "ZONE C")):
        zone = fault_zone

    effective_cal_ready = latest.get("calibration_ready", False) if cal_ready is None else bool(cal_ready)
    effective_power_state = power_state or derive_power_state(status, relay, fault_type, latest.get("calibration_running", False))
    if (not effective_cal_ready and not latest.get("calibration_running", False)
            and relay == "TRIPPED" and effective_power_state == "STANDBY_OFF"):
        effective_power_state = "CALIBRATION_FAILED"

    latest.update(
        a=a,
        b=b,
        current=current,
        status=status,
        zone=zone,
        relay=relay,
        fault_type=fault_type,
        fault_zone=fault_zone,
        timestamp=now(),
        arduino_connected=True,
        calibration=calibration,
        power_state=effective_power_state,
        calibration_ready=effective_cal_ready,
    )
    last_telemetry_time = time.time()

    history.append(dict(latest))
    del history[:-240]

    # Transport-independent restore reconciliation. If the Arduino actually
    # restored power but the CMD_ACK was lost, live telemetry is authoritative
    # and must be allowed to complete the command. Conversely, if a restore has
    # been pending long enough and the Arduino is still reporting a real latched
    # fault, reconcile it as blocked instead of leaving the UI stuck on SENT.
    conn_reconcile = db()
    pending_restore = conn_reconcile.execute(
        "SELECT id,requested_by,created_at FROM commands WHERE command='POWER|RESTORE' AND status IN ('CLAIMED','SENT') ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if pending_restore:
        try:
            restore_age = time.time() - datetime.fromisoformat(pending_restore["created_at"]).timestamp()
        except Exception:
            restore_age = 0
        if relay == "ON" and status == "NORMAL" and restore_age >= 1.0:
            conn_reconcile.execute(
                "UPDATE commands SET status='COMPLETED',result='TELEMETRY_CONFIRMED_ON',completed_at=? WHERE id=? AND status IN ('CLAIMED','SENT')",
                (now(), pending_restore["id"]),
            )
            conn_reconcile.commit()
            audit("SYSTEM", "RESTORE_CONFIRMED_BY_TELEMETRY",
                  f"command={pending_restore['id']} confirmed by Arduino telemetry: relay=ON status=NORMAL")
        elif relay == "TRIPPED" and status in ("OPEN", "SHORT") and restore_age >= 3.0:
            conn_reconcile.execute(
                "UPDATE commands SET status='FAILED',result=?,completed_at=? WHERE id=? AND status IN ('CLAIMED','SENT')",
                (f"TELEMETRY_CONFIRMED_BLOCKED|{status}|{zone}", now(), pending_restore["id"]),
            )
            conn_reconcile.commit()
            audit("SYSTEM", "RESTORE_BLOCKED_BY_TELEMETRY",
                  f"command={pending_restore['id']} still TRIPPED after {restore_age:.1f}s: {status} {zone}")
    conn_reconcile.close()

    state = (status, zone, relay, fault_type, fault_zone)
    changed = state != last_state

    if changed:
        audit(
            "SYSTEM",
            "STATE_CHANGE",
            f"{status} {zone} current={current:.3f}A A={a:.2f}V B={b:.2f}V relay={relay} cause={fault_type} {fault_zone}",
        )

    # Whenever live telemetry shows power flowing, every earlier fault episode is
    # over. Done once per ON period (not on every 350-ms sample).
    if relay == "ON":
        if not _on_cleanup_done:
            conn_close = db()
            close_unrestored_alerts(conn_close, "Power is ON again; earlier fault episode closed")
            conn_close.commit()
            conn_close.close()
            _on_cleanup_done = True
    else:
        _on_cleanup_done = False

    # Reconcile every genuine OPEN/SHORT telemetry sample. This is deliberately
    # independent of `changed`: if a telemetry edge was missed, the Flask process
    # restarted, the database was recreated, or the alert row was lost, a real
    # physically-tripped fault must still have an active workflow record.
    fault_latched = (
        relay == "TRIPPED"
        and (status in ("OPEN", "SHORT") or fault_type in ("OPEN", "SHORT"))
    )
    if (status in ("OPEN", "SHORT") and zone != "NONE") or fault_latched:
        # A latched protection trip ALWAYS needs a workflow record, even when the
        # zone is UNKNOWN/NONE or live status already reads NORMAL. Otherwise the
        # restore gate would see "no active alert" and allow power back on.
        if status not in ("OPEN", "SHORT"):
            status = fault_type
        if zone not in ("ZONE A", "ZONE B", "ZONE C"):
            zone = fault_zone if fault_zone in ("ZONE A", "ZONE B", "ZONE C") else "UNKNOWN"
        conn = db()
        # Serialize the SELECT -> INSERT reconciliation so simultaneous edge
        # telemetry requests cannot both observe "no active alert" and create
        # duplicate workflow records.
        conn.execute("BEGIN IMMEDIATE")
        tech = conn.execute(
            """SELECT username FROM users
               WHERE role='technician' AND active=1
               ORDER BY (technician_zone=? OR technician_zone='ALL') DESC, id
               LIMIT 1""",
            (zone,),
        ).fetchone()
        assigned = tech["username"] if tech else ""
        severity = "CRITICAL" if status == "SHORT" else "HIGH"

        active = conn.execute(
            """SELECT * FROM alerts
               WHERE zone=? AND state IN ('NEW','ACKNOWLEDGED')
               ORDER BY id DESC LIMIT 1""",
            (zone,),
        ).fetchone()
        if active and active["assigned_to"]:
            still_ok = conn.execute(
                "SELECT 1 FROM users WHERE username=? AND role='technician' AND active=1",
                (active["assigned_to"],),
            ).fetchone()
            if still_ok:
                assigned = active["assigned_to"]

        # A RESOLVED row suppresses recreation only when it is demonstrably part
        # of the current technician workflow: it must contain an explicit
        # TECHNICIAN_RESOLVED action and must still be waiting for a successful
        # restore. Historical resolved rows alone are never enough.
        recent_resolved = None
        if not active and relay == "TRIPPED":
            recent_resolved = conn.execute(
                """SELECT a.*
                   FROM alerts a
                   WHERE a.zone=? AND a.state='RESOLVED' AND a.status=?
                     AND EXISTS (
                         SELECT 1 FROM alert_actions aa
                         WHERE aa.alert_id=a.id
                           AND aa.action='TECHNICIAN_RESOLVED'
                     )
                     AND NOT EXISTS (
                         SELECT 1 FROM alert_actions aa2
                         WHERE aa2.alert_id=a.id
                           AND aa2.action IN ('POWER_RESTORE_COMPLETED','EPISODE_CLOSED')
                     )
                   ORDER BY a.id DESC LIMIT 1""",
                (zone, status),
            ).fetchone()

        if active:
            # Only write changing values. Repeated 350-ms telemetry must not
            # generate needless database writes or action-log entries.
            changed_assignment = (active["assigned_to"] or "") != (assigned or "")
            status_changed = active["status"] != status
            values_changed = (
                status_changed
                or changed_assignment
                or active["current"] is None
                or abs(float(active["current"]) - float(current)) >= 0.01
                or active["point_a"] is None
                or abs(float(active["point_a"]) - float(a)) >= 0.01
                or active["point_b"] is None
                or abs(float(active["point_b"]) - float(b)) >= 0.01
            )
            # Preserve every telemetry sample while the workflow is active.
            # The alert row is also updated so the response panel can show a
            # compact live summary without loading the full measurement history.
            stamp = now()
            conn.execute(
                """UPDATE alerts
                   SET status=?,current=?,point_a=?,point_b=?,severity=?,assigned_to=?,
                       assigned_at=CASE WHEN assigned_at='' AND ?!='' THEN ? ELSE assigned_at END,
                       peak_current=CASE WHEN peak_current IS NULL OR ? > peak_current THEN ? ELSE peak_current END,
                       min_point_a=CASE WHEN min_point_a IS NULL OR ? < min_point_a THEN ? ELSE min_point_a END,
                       max_point_a=CASE WHEN max_point_a IS NULL OR ? > max_point_a THEN ? ELSE max_point_a END,
                       min_point_b=CASE WHEN min_point_b IS NULL OR ? < min_point_b THEN ? ELSE min_point_b END,
                       max_point_b=CASE WHEN max_point_b IS NULL OR ? > max_point_b THEN ? ELSE max_point_b END,
                       fault_samples=COALESCE(fault_samples,0)+1
                   WHERE id=?""",
                (status, current, a, b, severity, assigned or "", assigned or "", stamp,
                 current, current, a, a, a, a, b, b, b, b, active["id"]),
            )
            conn.execute(
                """INSERT INTO fault_measurements
                   (alert_id,created_at,current,point_a,point_b,open_threshold)
                   VALUES (?,?,?,?,?,?)""",
                (active["id"], stamp, current, a, b, latest.get("open_threshold")),
            )
            if status_changed or changed_assignment:
                alert_action(
                    conn,
                    active["id"],
                    "ALERT_UPDATED",
                    "SYSTEM",
                    f"status={status}; assigned_to={assigned or 'UNASSIGNED'}; current={current:.3f}A",
                )
            if changed_assignment and assigned:
                alert_action(conn, active["id"], "ALERT_ASSIGNED", "SYSTEM", f"Assigned technician: {assigned}")
        elif recent_resolved:
            # The technician really resolved this fault and power is still
            # isolated. Keep the RESOLVED state pending the controlled restore.
            # Do not repeatedly append an action on every telemetry packet.
            pass
        else:
            # Missing workflow record for a real fault: create it immediately.
            # This is the key invariant that prevents the UI from ever claiming
            # "workflow complete" merely because the active row disappeared.
            detected_at = now()
            cur = conn.execute(
                """INSERT INTO alerts
                   (created_at,status,zone,current,point_a,point_b,severity,state,assigned_to,assigned_at,
                    detected_current,detected_point_a,detected_point_b,detected_open_threshold,
                    peak_current,min_point_a,max_point_a,min_point_b,max_point_b,fault_samples)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (detected_at, status, zone, current, a, b, severity, "NEW", assigned, detected_at if assigned else "",
                 current, a, b, latest.get("open_threshold"), current, a, a, b, b, 1),
            )
            alert_id = cur.lastrowid
            conn.execute(
                """INSERT INTO fault_measurements
                   (alert_id,created_at,current,point_a,point_b,open_threshold)
                   VALUES (?,?,?,?,?,?)""",
                (alert_id, detected_at, current, a, b, latest.get("open_threshold")),
            )
            alert_action(
                conn,
                alert_id,
                "FAULT_DETECTED",
                "SYSTEM",
                f"{status} {zone}; current={current:.3f}A; A={a:.2f}V; B={b:.2f}V",
            )
            if assigned:
                alert_action(conn, alert_id, "TECHNICIAN_ASSIGNED", "SYSTEM", f"Assigned technician: {assigned}")
            else:
                alert_action(conn, alert_id, "TECHNICIAN_UNASSIGNED", "SYSTEM", f"No active technician matched {zone}")

        conn.commit()
        conn.close()

    last_state = state

def parse_serial_line(line):
    line = line.strip()
    parts = line.split("|")

    if len(parts) >= 8 and parts[0] == "DATA":
        try:
            a = float(parts[1])
            b = float(parts[2])
            current = float(parts[3])
        except (ValueError, TypeError):
            return

        status = parts[4]
        zone = parts[5]
        relay = parts[7]
        fault_type = parts[9] if len(parts) >= 10 else "NONE"
        fault_zone = parts[10] if len(parts) >= 11 else "NONE"
        power_state = parts[12] if len(parts) >= 13 and parts[11] == "POWERSTATE" else None
        cal_ready = (parts[14] == "1") if len(parts) >= 15 and parts[13] == "CAL_READY" else None
        process_live(a, b, current, status, zone, relay, fault_type, fault_zone, power_state=power_state, cal_ready=cal_ready)
        return

    if line.startswith("POWER|"):
        latest["relay"] = "ON" if line.endswith("ON") else "TRIPPED"
        latest["timestamp"] = now()
        latest["arduino_connected"] = True
        latest["power_state"] = derive_power_state(latest.get("status", "OFFLINE"), latest["relay"], latest.get("fault_type", "NONE"), latest.get("calibration_running", False))
        global last_telemetry_time
        last_telemetry_time = time.time()
        return

    if line.startswith("BOOT|"):
        # Arduino reset/boot is a new protection epoch.  Any readiness from
        # the previous epoch is invalid until this boot completes calibration.
        # Never let an old RESTORE survive a physical controller reboot.
        conn = db()
        conn.execute(
            """UPDATE commands
               SET status='FAILED',result='ARDUINO_REBOOTED_BEFORE_EXECUTION',completed_at=?
               WHERE status IN ('QUEUED','CLAIMED','SENT')
                 AND command IN ('POWER|RESTORE','STARTUP_CALIBRATE','CALIBRATE','CALIBRATE_ZONES')""",
            (now(),),
        )
        conn.commit()
        conn.close()

        latest["timestamp"] = now()
        latest["arduino_connected"] = True
        latest["calibration_running"] = True
        latest["calibration_ready"] = False
        latest["power_state"] = "CALIBRATING"
        latest["relay"] = "TRIPPED"
        latest["status"] = "STANDBY"
        latest["zone"] = "NONE"
        latest["fault_type"] = "NONE"
        latest["fault_zone"] = "NONE"
        last_telemetry_time = time.time()
        audit("SYSTEM", "ARDUINO_BOOT", "New Arduino boot epoch; stale restore/calibration commands invalidated.")
        return

    if line.startswith("STARTUP_CHECK|READY") or line.startswith("STARTUP_CHECK|NOT_READY") or line.startswith("POWER_STATE|"):
        latest["timestamp"] = now()
        latest["arduino_connected"] = True
        parts = line.split("|")
        if line.startswith("STARTUP_CHECK|READY"):
            latest["power_state"] = "STANDBY_OFF"
            latest["calibration_running"] = False
            latest["calibration_ready"] = True
        elif line.startswith("STARTUP_CHECK|NOT_READY"):
            latest["power_state"] = "CALIBRATION_FAILED"
            latest["calibration_running"] = False
            latest["calibration_ready"] = False
        elif line.startswith("POWER_STATE|CALIBRATION_FAILED"):
            latest["power_state"] = "CALIBRATION_FAILED"
            latest["calibration_running"] = False
        if "CAL_READY" in parts:
            try:
                idx = parts.index("CAL_READY")
                latest["calibration_ready"] = (idx + 1 < len(parts) and parts[idx + 1] == "1")
            except ValueError:
                pass
        last_telemetry_time = time.time()
        return

    if line.startswith("CAL_STATUS|") or line.startswith("CAL_MEMORY|") or line.startswith("CAL_SIGNATURE|"):
        update_calibration(line)
        if line.startswith("CAL_STATUS|COMPLETE"):
            apply_command_ack("CALIBRATE_ZONES", "OK", line)
            apply_command_ack("CALIBRATE", "OK", line)
        elif line.startswith("CAL_STATUS|FAILED"):
            apply_command_ack("CALIBRATE_ZONES", "FAILED", line)
            apply_command_ack("CALIBRATE", "FAILED", line)
        elif line.startswith("CAL_STATUS|CANCELLED"):
            apply_command_ack("CALIBRATE_CANCEL", "OK", line)
            apply_command_ack("CALIBRATE_ZONES", "FAILED", line)
            apply_command_ack("CALIBRATE", "FAILED", line)
        return

    if line.startswith("CMD_ACK|"):
        parts = line.split("|")
        if len(parts) >= 3:
            command_key = parts[1]
            status = parts[2]
            result = "|".join(parts[3:]) if len(parts) > 3 else status
            command_map = {
                "POWER_TRIP": "POWER|TRIP",
                "POWER_RESTORE": "POWER|RESTORE",
                "STARTUP_CALIBRATE": "STARTUP_CALIBRATE",
                "CALIBRATE_CANCEL": "CALIBRATE_CANCEL",
                "ZERO_CALIBRATE_CANCEL": "ZERO_CALIBRATE_CANCEL",
            }
            cmd = command_map.get(command_key)
            if cmd:
                apply_command_ack(cmd, "OK" if status == "OK" or status == "ALREADY_ON" else "FAILED", result)
        return


def serial_worker():
    global serial_port

    while True:
        if not LOCAL_SERIAL or serial is None:
            time.sleep(2)
            continue

        try:
            if serial_port is None or not serial_port.is_open:
                serial_port = serial.Serial(ARDUINO_PORT, BAUD, timeout=1)
                time.sleep(1)
            line = serial_port.readline().decode(errors="ignore")
            if line:
                parse_serial_line(line)
        except Exception:
            latest["arduino_connected"] = False
            try:
                if serial_port:
                    serial_port.close()
            except Exception:
                pass
            serial_port = None
            time.sleep(3)


def command_watchdog_worker():
    """Fail a command that lost its serial acknowledgement instead of blocking forever."""
    while True:
        try:
            cutoff = time.time() - COMMAND_ACK_TIMEOUT_SECONDS
            # SQLite datetime() does not portably accept a Python epoch as its
            # first argument on all supported builds, so compare ISO timestamps
            # in Python after selecting active in-flight commands.
            conn = db()
            rows = conn.execute(
                "SELECT id,command,created_at FROM commands WHERE status IN ('CLAIMED','SENT')"
            ).fetchall()
            timed_out = []
            for row in rows:
                try:
                    created = datetime.fromisoformat(row['created_at']).timestamp()
                except Exception:
                    continue
                if created <= cutoff:
                    changed = conn.execute(
                        """UPDATE commands
                           SET status='FAILED',result='ACK_TIMEOUT',completed_at=?
                           WHERE id=? AND status IN ('CLAIMED','SENT')""",
                        (now(), row['id']),
                    ).rowcount
                    if changed:
                        timed_out.append((row['id'], row['command']))
            conn.commit()
            conn.close()
            for command_id, command_text in timed_out:
                audit('SYSTEM', 'COMMAND_ACK_TIMEOUT',
                      f"command={command_id} {command_text} timed out waiting for Arduino acknowledgement")
        except Exception as exc:
            print('[COMMAND WATCHDOG]', exc)
        time.sleep(2)


def watchdog_worker():
    while True:
        if last_telemetry_time and time.time() - last_telemetry_time > 6:
            latest["arduino_connected"] = False
            latest["status"] = "OFFLINE"
            latest["power_state"] = "OFFLINE"
            latest["calibration_running"] = False
        time.sleep(2)


@app.route("/")
@login_required
def index():
    return render_template("index.html", csrf_token=session.get("csrf_token", ""))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return redirect("/") if current_user() else render_template("login.html")

    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")

    conn = db()
    row = conn.execute(
        "SELECT * FROM users WHERE username=?", (username,)
    ).fetchone()
    conn.close()

    if not row:
        return render_template(
        "login.html",
        error="Invalid username or password"
    ), 401

    if not row["active"]:
        return render_template(
        "login.html",
        error="Your account is permanently blocked. Please contact the administrator."
    ), 403

    if not check_password_hash(row["password_hash"], password):
        return render_template(
        "login.html",
        error="Invalid username or password"
    ), 401

    session.clear()
    session["uid"] = row["id"]
    session["csrf_token"] = secrets.token_urlsafe(32)
    session["last_activity"] = time.time()
    audit(username, "LOGIN", "Successful login")
    return redirect("/")


@app.post("/logout")
@login_required
def logout():
    user = current_user()
    audit(user["username"], "LOGOUT", "User logged out")
    session.clear()
    return redirect("/login")


@app.get("/api/me")
@login_required
def api_me():
    user = current_user()
    return jsonify(
        id=user["id"],
        username=user["username"],
        role=user["role"],
        technician_zone=user["technician_zone"],
        csrf_token=session.get("csrf_token", ""),
    )


@app.get("/api/live")
@login_required
def api_live():
    return jsonify(latest)


@app.get("/api/history")
@login_required
def api_history():
    return jsonify(history[-120:])


@app.get("/api/alerts")
@login_required
def api_alerts():
    user = current_user()
    conn = db()

    if user["role"] == "technician":
        active_rows = conn.execute(
            """SELECT * FROM alerts
               WHERE assigned_to=? AND state IN ('NEW','ACKNOWLEDGED')
               ORDER BY id DESC LIMIT 100""",
            (user["username"],),
        ).fetchall()
        history_rows = conn.execute(
            """SELECT * FROM alerts
               WHERE assigned_to=? AND state='RESOLVED'
               ORDER BY id DESC LIMIT 30""",
            (user["username"],),
        ).fetchall()
    else:
        active_rows = conn.execute(
            """SELECT * FROM alerts
               WHERE state IN ('NEW','ACKNOWLEDGED')
               ORDER BY id DESC LIMIT 100"""
        ).fetchall()
        history_rows = conn.execute(
            """SELECT * FROM alerts
               WHERE state='RESOLVED'
               ORDER BY id DESC LIMIT 50"""
        ).fetchall()

    conn.close()
    return jsonify({
        "active": [dict(row) for row in active_rows],
        "history": [dict(row) for row in history_rows],
        "active_count": len(active_rows),
    })


@app.post("/api/alerts/<int:alert_id>/ack")
@roles("technician")
def acknowledge_alert(alert_id):
    user = current_user()
    conn = db()
    row = conn.execute("SELECT * FROM alerts WHERE id=?", (alert_id,)).fetchone()

    if not row:
        conn.close()
        return jsonify(error="not_found"), 404
    if row["state"] == "RESOLVED":
        conn.close()
        return jsonify(error="already_resolved"), 409
    if row["assigned_to"] != user["username"]:
        conn.close()
        return jsonify(error="permission_denied"), 403
    if row["state"] != "NEW":
        conn.close()
        return jsonify(ok=True, message="Alert is already acknowledged."), 200

    stamp = now()
    conn.execute(
        "UPDATE alerts SET state='ACKNOWLEDGED',acknowledged_by=?,acknowledged_at=? WHERE id=?",
        (user["username"], stamp, alert_id),
    )
    alert_action(conn, alert_id, "TECHNICIAN_ACKNOWLEDGED", user["username"], "Technician acknowledged the assigned fault.")
    conn.commit()
    conn.close()
    audit(user["username"], "ALERT_ACK", f"Alert {alert_id} acknowledged")
    return jsonify(ok=True, message="Fault acknowledged. Inspect and repair the assigned zone.")


@app.post("/api/alerts/<int:alert_id>/resolve")
@roles("technician")
def resolve_alert(alert_id):
    user = current_user()
    conn = db()
    row = conn.execute("SELECT * FROM alerts WHERE id=?", (alert_id,)).fetchone()

    if not row:
        conn.close()
        return jsonify(error="not_found"), 404
    if row["assigned_to"] != user["username"]:
        conn.close()
        return jsonify(error="permission_denied"), 403
    if row["state"] == "RESOLVED":
        conn.close()
        return jsonify(ok=True, message="Alert is already resolved."), 200
    if row["state"] != "ACKNOWLEDGED":
        conn.close()
        return jsonify(error="ack_required", message="Acknowledge the alert before marking it resolved."), 409

    resolved_time = now()
    conn.execute(
        """UPDATE alerts
           SET state='RESOLVED',resolved_by=?,resolved_at=?
           WHERE id=? AND state='ACKNOWLEDGED'""",
        (user["username"], resolved_time, alert_id),
    )
    alert_action(conn, alert_id, "TECHNICIAN_RESOLVED", user["username"], "Technician marked the physical fault resolved; power remains isolated.")
    conn.commit()
    conn.close()

    audit(
        user["username"],
        "ALERT_RESOLVE",
        f"Alert {alert_id} resolved; power remains isolated pending Admin/Manager restore",
    )
    return jsonify(
        ok=True,
        message="FAULT RESOLVED — POWER REMAINS OFF UNTIL ADMIN OR MANAGER RESTORES POWER.",
    )


@app.post("/api/power/trip")
@roles("admin", "manager")
def power_trip():
    user = current_user()
    command_id, ok, result = queue_command(user["username"], "POWER|TRIP")
    audit(user["username"], "POWER_TRIP_REQUEST", f"command={command_id} result={result}")
    return jsonify(ok=ok, command_id=command_id, result=result), 200 if ok else 503


@app.post("/api/power/restore")
@roles("admin", "manager")
def power_restore():
    user = current_user()

    # A restore command must never be issued against stale/offline telemetry.
    # Otherwise the server could ask an unreachable/reconnected Arduino to
    # energize a line based only on an old TRIPPED flag.
    telemetry_age = time.time() - last_telemetry_time if last_telemetry_time else float("inf")
    if not latest["arduino_connected"] or telemetry_age > 6:
        return jsonify(
            ok=False,
            error="telemetry_stale",
            message="Restore blocked because live Arduino telemetry is offline or stale. Reconnect the gateway/Arduino and wait for fresh telemetry.",
        ), 409

    if latest["relay"] != "TRIPPED":
        return jsonify(
            ok=False,
            error="restore_not_required",
            message="Power is not currently OFF/TRIPPED.",
        ), 409

    if latest.get("power_state") == "CALIBRATING":
        return jsonify(ok=False, error="calibration_running", message="Arduino is calibrating. Wait until calibration is complete, then restore power."), 409

    if not latest.get("calibration_ready"):
        return jsonify(
            ok=False,
            error="calibration_not_ready",
            message="Restore blocked: Arduino startup calibration is not ready. Check the Edge Gateway log for the calibration result and keep power OFF until CAL_READY|1 is reported.",
        ), 409

    conn = db()
    # Never let a dead gateway/browser leave RESTORE permanently locked.
    # Reconcile an old in-flight command before deciding that a new restore is blocked.
    inflight = conn.execute(
        "SELECT id,status,created_at FROM commands WHERE command='POWER|RESTORE' AND status IN ('QUEUED','CLAIMED','SENT') ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if inflight:
        try:
            age = time.time() - datetime.fromisoformat(inflight["created_at"]).timestamp()
        except Exception:
            age = RESTORE_INFLIGHT_MAX_SECONDS + 1
        if age > RESTORE_INFLIGHT_MAX_SECONDS:
            conn.execute(
                "UPDATE commands SET status='FAILED',result='STALE_INFLIGHT_RECOVERED',completed_at=? WHERE id=? AND status IN ('QUEUED','CLAIMED','SENT')",
                (now(), inflight["id"]),
            )
            conn.commit()
            audit(
                "SYSTEM", "STALE_RESTORE_RECOVERED",
                f"restore command={inflight['id']} was {inflight['status']} for {age:.1f}s; released for retry",
            )
            inflight = None
        else:
            remaining = max(1, int(RESTORE_INFLIGHT_MAX_SECONDS - age))
            conn.close()
            return jsonify(
                ok=True, command_id=inflight["id"], result=inflight["status"],
                message=f"A restore command is active (#{inflight['id']}). Waiting for Arduino result; timeout in about {remaining}s.",
            ), 200
    rows = conn.execute(
        """SELECT id,zone,status,state FROM alerts
           WHERE state IN ('NEW','ACKNOWLEDGED')
           AND status IN ('OPEN','SHORT')
           ORDER BY id DESC"""
    ).fetchall()

    fault_latched = (
        latest.get("power_state") == "FAULT_TRIPPED"
        or str(latest.get("fault_type", "")).upper() in ("OPEN", "SHORT")
        or str(latest.get("status", "")).upper() in ("OPEN", "SHORT")
    )
    tech_confirmed = True
    if fault_latched and not rows:
        fz = latest.get("fault_zone")
        zone_sql = " AND a.zone=?" if fz in ("ZONE A", "ZONE B", "ZONE C") else ""
        args = (fz,) if zone_sql else ()
        tech_confirmed = conn.execute(
            f"""SELECT a.id FROM alerts a
                WHERE a.state='RESOLVED' AND a.status IN ('OPEN','SHORT')
                  AND a.assigned_to!='' AND a.acknowledged_by=a.assigned_to
                  AND a.resolved_by=a.assigned_to{zone_sql}
                  AND EXISTS (SELECT 1 FROM alert_actions x
                              WHERE x.alert_id=a.id AND x.action='TECHNICIAN_RESOLVED')
                  AND NOT EXISTS (SELECT 1 FROM alert_actions y
                                  WHERE y.alert_id=a.id
                                    AND y.action IN ('POWER_RESTORE_COMPLETED','EPISODE_CLOSED'))
                ORDER BY a.id DESC LIMIT 1""",
            args,
        ).fetchone() is not None
    conn.close()

    if fault_latched and not rows and not tech_confirmed:
        audit(user["username"], "POWER_RESTORE_DENIED",
              "Protection fault latched but no assigned technician has acknowledged and resolved it")
        return jsonify(
            ok=False,
            error="technician_confirmation_required",
            message="Restore blocked: the fault must be assigned to a technician who acknowledges and marks it resolved first.",
        ), 409

    if rows:
        details = ", ".join(
            f"#{r['id']} {r['status']} {r['zone']} ({r['state']})" for r in rows
        )
        return jsonify(
            ok=False,
            error="unresolved_fault_exists",
            message=f"Active fault alert(s) still unresolved: {details}. Resolve the active alert(s) first.",
        ), 409

    # DO NOT reject based on latest status here. While a relay is TRIPPED,
    # the Arduino intentionally retains the original trip cause (e.g. SHORT)
    # even after the technician repairs the physical fault. The Arduino must
    # perform the real controlled re-energization test.
    command_id, ok, result = queue_command(user["username"], "POWER|RESTORE")
    audit(
        user["username"],
        "POWER_RESTORE_REQUEST",
        f"command={command_id} result={result}; operator-authorized controlled restore test",
    )
    return jsonify(
        ok=ok,
        command_id=command_id,
        result=result,
        message="Restore authorized. Arduino will briefly energize the line and keep power ON only if current is normal.",
    ), 200 if ok else 503


# Zero-current sensor calibration is intentionally automatic at Arduino boot.
# There is no dashboard control for it.


@app.post("/api/calibrate/zones")
@roles("admin", "manager")
def calibrate_zones():
    user = current_user()

    # Zone calibration intentionally energizes the prototype so it can capture
    # controlled SHORT signatures. Therefore it must never be allowed while the
    # relay is OFF/TRIPPED, telemetry is stale, or the Arduino is already
    # reporting a fault. This prevents calibration from bypassing an emergency
    # trip or a pending technician/restore workflow.
    telemetry_age = time.time() - last_telemetry_time if last_telemetry_time else float("inf")
    if not latest["arduino_connected"] or telemetry_age > 6:
        return jsonify(
            error="telemetry_stale",
            message="Zone calibration blocked because live Arduino telemetry is offline or stale.",
        ), 409
    if latest.get("power_state") != "ONLINE" or latest["relay"] != "ON" or latest["status"] != "NORMAL":
        return jsonify(
            error="line_not_normal",
            message="Zone calibration requires fresh telemetry showing the line ON and NORMAL.",
        ), 409

    conn = db()
    unresolved = conn.execute(
        "SELECT COUNT(*) AS n FROM alerts WHERE state IN ('NEW','ACKNOWLEDGED')"
    ).fetchone()["n"]
    conn.close()
    if unresolved:
        return jsonify(error="resolve_active_alerts_first", message="Resolve active fault alerts before zone calibration."), 409

    command_id, ok, result = queue_command(user["username"], "CALIBRATE_ZONES")
    audit(user["username"], "ZONE_CALIBRATION_REQUEST", f"command={command_id} result={result}")
    return jsonify(ok=ok, command_id=command_id, result=result), 200 if ok else 503


@app.post("/api/calibrate/cancel")
@roles("admin", "manager")
def calibrate_cancel():
    user = current_user()
    command_id, ok, result = queue_command(user["username"], "CALIBRATE_CANCEL")
    audit(user["username"], "CALIBRATION_CANCEL_REQUEST", f"command={command_id} result={result}")
    return jsonify(ok=ok, command_id=command_id, result=result), 200 if ok else 503


@app.post("/api/calibrate/startup")
@roles("admin", "manager")
def calibrate_startup():
    user = current_user()
    telemetry_age = time.time() - last_telemetry_time if last_telemetry_time else float("inf")
    if not latest["arduino_connected"] or telemetry_age > 6:
        return jsonify(error="telemetry_stale", message="Startup calibration requires a live Arduino connection."), 409
    if latest.get("calibration_running"):
        return jsonify(error="calibration_running", message="Arduino is already calibrating."), 409
    # Retry is always allowed (even when calibration is already ready, a fault is
    # latched, or the relay is ON). Only a dead link or a calibration already in
    # progress can stop it, because the Arduino cannot run two at once.
    conn = db()
    conn.execute(
        """UPDATE commands SET status='FAILED',result='SUPERSEDED_BY_STARTUP_CALIBRATE',completed_at=?
           WHERE command IN ('POWER|RESTORE','STARTUP_CALIBRATE') AND status IN ('QUEUED','CLAIMED','SENT')""",
        (now(),),
    )
    conn.commit()
    conn.close()
    command_id, ok, result = queue_command(user["username"], "STARTUP_CALIBRATE")
    audit(user["username"], "STARTUP_CALIBRATION_REQUEST", f"command={command_id} result={result}")
    return jsonify(ok=ok, command_id=command_id, result=result, message="Startup calibration requested. Power remains OFF until calibration succeeds."), 200 if ok else 503


@app.post("/api/calibrate")
@roles("admin", "manager")
def calibrate_legacy():
    return calibrate_zones()


@app.get("/api/export/faults.csv")
@roles("admin", "manager")
def export_faults_csv():
    conn = db()
    rows = conn.execute(
        """SELECT a.*, aa.created_at AS action_time, aa.action, aa.username AS action_by, aa.details AS action_details
           FROM alerts a
           LEFT JOIN alert_actions aa ON aa.alert_id=a.id
           ORDER BY a.id ASC, aa.id ASC"""
    ).fetchall()
    conn.close()

    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow([
        "fault_id","detected_at","fault_status","zone","current_A","point_A_V","point_B_V",
        "detected_current_A","detected_point_A_V","detected_point_B_V","detected_open_threshold_A",
        "peak_current_A","min_point_A_V","max_point_A_V","min_point_B_V","max_point_B_V","fault_samples",
        "severity","state","assigned_technician","assigned_at","acknowledged_by","acknowledged_at",
        "resolved_by","resolved_at","action_time","action","action_by","action_details"
    ])
    for row in rows:
        writer.writerow([
            row["id"], row["created_at"], row["status"], row["zone"], row["current"], row["point_a"], row["point_b"],
            row["detected_current"], row["detected_point_a"], row["detected_point_b"], row["detected_open_threshold"],
            row["peak_current"], row["min_point_a"], row["max_point_a"], row["min_point_b"], row["max_point_b"], row["fault_samples"],
            row["severity"], row["state"], row["assigned_to"], row["assigned_at"], row["acknowledged_by"], row["acknowledged_at"],
            row["resolved_by"], row["resolved_at"], row["action_time"] or "", row["action"] or "", row["action_by"] or "", row["action_details"] or ""
        ])

    response = app.response_class(out.getvalue(), mimetype="text/csv")
    response.headers["Content-Disposition"] = 'attachment; filename="fault_action_history.csv"'
    return response


@app.get("/api/commands")
@roles("admin", "manager")
def command_history():
    conn = db()
    rows = conn.execute("SELECT * FROM commands ORDER BY id DESC LIMIT 100").fetchall()
    conn.close()
    return jsonify([dict(row) for row in rows])


@app.get("/api/commands/<int:command_id>")
@roles("admin", "manager")
def command_status(command_id):
    conn = db()
    row = conn.execute("SELECT * FROM commands WHERE id=?", (command_id,)).fetchone()
    conn.close()
    if not row:
        return jsonify(error="command_not_found"), 404
    return jsonify(dict(row))


@app.get("/api/events")
@roles("admin", "manager")
def events():
    conn = db()
    rows = conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT 150").fetchall()
    conn.close()
    return jsonify([dict(row) for row in rows])


@app.get("/api/technicians")
@login_required
def technicians():
    conn = db()
    rows = conn.execute(
        """SELECT username,technician_zone,active
           FROM users WHERE role='technician' ORDER BY username"""
    ).fetchall()
    conn.close()
    return jsonify([dict(row) for row in rows])


@app.get("/api/users")
@roles("admin", "manager")
def users():
    conn = db()
    rows = conn.execute(
        """SELECT id,username,role,technician_zone,active,created_at
           FROM users ORDER BY id"""
    ).fetchall()
    conn.close()
    return jsonify([dict(row) for row in rows])


@app.post("/api/users")
@roles("admin")
def create_user():
    user = current_user()
    data = request.get_json(silent=True) or {}

    username = str(data.get("username", "")).strip()
    password = str(data.get("password", ""))
    role = str(data.get("role", "viewer"))
    zone = str(data.get("technician_zone", ""))

    if not username or len(password) < 8:
        return jsonify(error="username_required_and_password_min_8"), 400
    if role not in ("admin", "manager", "technician", "viewer"):
        return jsonify(error="invalid_role"), 400
    if role == "technician" and zone not in ("ZONE A", "ZONE B", "ZONE C", "ALL"):
        return jsonify(error="technician_zone_required"), 400
    if role != "technician":
        zone = ""

    conn = db()
    try:
        conn.execute(
            """INSERT INTO users
               (username,password_hash,role,technician_zone,created_at)
               VALUES (?,?,?,?,?)""",
            (username, generate_password_hash(password), role, zone, now()),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        return jsonify(error="username_exists"), 409

    conn.close()
    audit(user["username"], "USER_CREATE", username)
    return jsonify(ok=True)


# Blocking / unblocking accounts is a MANAGER-only power. An admin can create
# accounts but can never block anyone (including themselves). A manager can
# block/unblock admins, technicians and viewers/consumers, but not managers
# (so a manager cannot lock out themselves or a peer).
BLOCKABLE_ROLES = ("admin", "technician", "viewer")


def _set_user_active(user_id, active):
    user = current_user()
    if user["id"] == user_id:
        return jsonify(error="cannot_change_self", message="You cannot block or unblock your own account."), 400

    conn = db()
    row = conn.execute("SELECT username,role,active FROM users WHERE id=?", (user_id,)).fetchone()
    if not row:
        conn.close()
        return jsonify(error="not_found"), 404
    if row["role"] not in BLOCKABLE_ROLES:
        conn.close()
        return jsonify(error="role_not_blockable",
                       message="Managers can block or unblock only admin, technician and viewer accounts."), 403
    if bool(row["active"]) == bool(active):
        conn.close()
        return jsonify(ok=True, message="Account already " + ("active." if active else "blocked.")), 200

    conn.execute("UPDATE users SET active=? WHERE id=?", (1 if active else 0, user_id))
    conn.commit()
    conn.close()
    audit(user["username"], "USER_UNBLOCK" if active else "USER_BLOCK", row["username"])
    return jsonify(ok=True)


@app.post("/api/users/<int:user_id>/block")
@roles("manager")
def block_user(user_id):
    return _set_user_active(user_id, False)


@app.post("/api/users/<int:user_id>/unblock")
@roles("manager")
def unblock_user(user_id):
    return _set_user_active(user_id, True)


@app.get("/api/service")
@login_required
def service_list():
    user = current_user()
    conn = db()

    if user["role"] == "technician":
        rows = conn.execute(
            """SELECT * FROM service_tickets
               WHERE assigned_to=? AND state!='CLOSED'
               ORDER BY id DESC LIMIT 100""",
            (user["username"],),
        ).fetchall()
    else:
        rows = conn.execute(
            """SELECT * FROM service_tickets
               WHERE state!='CLOSED'
               ORDER BY id DESC LIMIT 100"""
        ).fetchall()

    conn.close()
    return jsonify([dict(row) for row in rows])


@app.post("/api/service")
@roles("admin", "manager", "technician")
def service_create():
    user = current_user()
    data = request.get_json(silent=True) or {}

    zone = str(data.get("zone", "ZONE A"))
    title = str(data.get("title", "")).strip()
    description = str(data.get("description", "")).strip()
    priority = str(data.get("priority", "NORMAL"))

    if zone not in ("ZONE A", "ZONE B", "ZONE C"):
        return jsonify(error="invalid_zone"), 400
    if not title or not description:
        return jsonify(error="title_and_description_required"), 400
    if priority not in ("LOW", "NORMAL", "HIGH", "CRITICAL"):
        return jsonify(error="invalid_priority"), 400

    conn = db()
    tech = conn.execute(
        """SELECT username FROM users
           WHERE role='technician' AND active=1
           AND (technician_zone=? OR technician_zone='ALL')
           ORDER BY id LIMIT 1""",
        (zone,),
    ).fetchone()
    assigned = tech["username"] if tech else ""

    cur = conn.execute(
        """INSERT INTO service_tickets
           (created_at,zone,title,description,priority,state,assigned_to,created_by)
           VALUES (?,?,?,?,?,?,?,?)""",
        (now(), zone, title, description, priority, "OPEN", assigned, user["username"]),
    )
    ticket_id = cur.lastrowid
    conn.commit()
    conn.close()

    audit(user["username"], "SERVICE_CREATE", f"ticket={ticket_id}")
    return jsonify(ok=True, ticket_id=ticket_id)


@app.post("/api/service/<int:ticket_id>/close")
@roles("admin", "manager", "technician")
def service_close(ticket_id):
    user = current_user()
    conn = db()
    row = conn.execute("SELECT * FROM service_tickets WHERE id=?", (ticket_id,)).fetchone()

    if not row:
        conn.close()
        return jsonify(error="not_found"), 404
    if user["role"] == "technician" and row["assigned_to"] != user["username"]:
        conn.close()
        return jsonify(error="permission_denied"), 403

    conn.execute(
        """UPDATE service_tickets
           SET state='CLOSED',closed_by=?,closed_at=?
           WHERE id=?""",
        (user["username"], now(), ticket_id),
    )
    conn.commit()
    conn.close()

    audit(user["username"], "SERVICE_CLOSE", f"ticket={ticket_id}")
    return jsonify(ok=True)


def edge_auth_ok():
    token = request.headers.get("X-Edge-Token", "")
    return bool(EDGE_TOKEN) and EDGE_TOKEN != "CHANGE_ME_EDGE_TOKEN" and token == EDGE_TOKEN


@app.post("/api/edge/ingest")
def edge_ingest():
    if not edge_auth_ok():
        return jsonify(error="edge_auth_failed"), 401

    data = request.get_json(silent=True) or {}
    try:
        process_live(
            float(data["a"]),
            float(data["b"]),
            float(data["current"]),
            str(data["status"]),
            str(data["zone"]),
            str(data.get("relay", "UNKNOWN")),
            str(data.get("fault_type", "NONE")),
            str(data.get("fault_zone", "NONE")),
            str(data.get("calibration", latest.get("calibration", "UNKNOWN"))),
            str(data.get("power_state")) if data.get("power_state") else None,
            bool(data.get("cal_ready")) if "cal_ready" in data else None,
        )
        return jsonify(ok=True)
    except Exception as exc:
        return jsonify(error=str(exc)), 400


@app.post("/api/edge/event")
def edge_event():
    if not edge_auth_ok():
        return jsonify(error="edge_auth_failed"), 401

    data = request.get_json(silent=True) or {}
    line = str(data.get("line", "")).strip()
    if not line:
        return jsonify(error="missing_line"), 400

    parse_serial_line(line)
    return jsonify(ok=True)


@app.get("/api/edge/commands")
def edge_commands():
    if not edge_auth_ok():
        return jsonify(error="edge_auth_failed"), 401

    conn = db()
    conn.execute("BEGIN IMMEDIATE")
    # Reclaim commands whose edge client disappeared after claiming them.
    conn.execute(
        """UPDATE commands
           SET status='QUEUED',claim_owner='',claimed_at=''
           WHERE status='CLAIMED'
           AND claimed_at!=''
           AND datetime(claimed_at) < datetime('now','-30 seconds')"""
    )
    rows = conn.execute(
        """SELECT * FROM commands
           WHERE status='QUEUED'
           ORDER BY id LIMIT 10"""
    ).fetchall()

    # Do not claim ordinary commands until the Arduino has finished startup calibration.
    # Emergency TRIP and calibration-cancel remain deliverable at any time.
    filtered = []
    connected = bool(latest.get("arduino_connected"))
    ready = bool(connected and latest.get("calibration_ready"))
    for row in rows:
        cmd = row["command"]
        if cmd in ("POWER|TRIP", "CALIBRATE_CANCEL", "ZERO_CALIBRATE_CANCEL", "POWER|STATUS"):
            if connected:
                filtered.append(row)
        elif cmd == "STARTUP_CALIBRATE":
            # Startup recalibration is explicitly allowed while the controller
            # is connected and not already calibrating. It is what recovers a
            # failed boot without requiring a USB reset.
            if connected and not latest.get("calibration_running"):
                filtered.append(row)
        elif cmd in ("CALIBRATE", "CALIBRATE_ZONES"):
            # A failed startup calibration must not dead-end the dashboard.
            # Manual zone calibration remains deliverable whenever the Arduino
            # is connected; the Arduino itself keeps the relay safe during it.
            if connected and not latest.get("calibration_running"):
                filtered.append(row)
        elif ready:
            filtered.append(row)

    stamp = now()
    for row in filtered:
        conn.execute(
            """UPDATE commands
               SET status='CLAIMED',claimed_at=?,claim_owner='EDGE'
               WHERE id=? AND status='QUEUED'""",
            (stamp, row["id"]),
        )
    conn.commit()

    claimed = conn.execute(
        """SELECT * FROM commands
           WHERE status='CLAIMED' AND claimed_at=? AND claim_owner='EDGE'
           ORDER BY id""",
        (stamp,),
    ).fetchall()
    conn.close()

    return jsonify([dict(row) for row in claimed])


@app.post("/api/edge/command_result")
def edge_command_result():
    if not edge_auth_ok():
        return jsonify(error="edge_auth_failed"), 401

    data = request.get_json(silent=True) or {}
    command_id = data.get("id")
    if not command_id:
        return jsonify(error="missing_id"), 400

    incoming_status = str(data.get("status", "SENT")).upper()
    incoming_result = str(data.get("result", ""))
    conn = db()
    row = conn.execute("SELECT status FROM commands WHERE id=?", (command_id,)).fetchone()
    if not row:
        conn.close()
        return jsonify(error="command_not_found"), 404

    # The gateway's SENT notification is only transport-level information.
    # It must never overwrite COMPLETED/FAILED, otherwise a late HTTP retry
    # can make a completed command appear pending again.
    if row["status"] in ("QUEUED", "CLAIMED", "SENT") and incoming_status in ("SENT", "FAILED"):
        conn.execute(
            """UPDATE commands
               SET status=?,result=?,completed_at=CASE WHEN ?='FAILED' THEN ? ELSE completed_at END
               WHERE id=? AND status IN ('QUEUED','CLAIMED','SENT')""",
            (incoming_status, incoming_result, incoming_status, now(), command_id),
        )
        conn.commit()
    conn.close()
    return jsonify(ok=True)


@app.post("/api/edge/command_ack")
def edge_command_ack():
    if not edge_auth_ok():
        return jsonify(error="edge_auth_failed"), 401

    data = request.get_json(silent=True) or {}
    command = str(data.get("command", ""))
    status = str(data.get("status", "FAILED")).upper()
    result = str(data.get("result", ""))
    command_id = data.get("id")
    if not command:
        return jsonify(error="missing_command"), 400

    apply_command_ack(command, status, result, command_id=command_id)
    return jsonify(ok=True)


@app.get("/health")
def health():
    return jsonify(
        ok=True,
        service="smart-fault-industry",
        telemetry=latest["arduino_connected"],
        timestamp=now(),
    )


def validate_security_config():
    if app.secret_key == "CHANGE_ME_BEFORE_ONLINE" or not app.secret_key:
        raise SystemExit("SECRET_KEY must be set in config.env before starting the server.")
    if EDGE_TOKEN == "CHANGE_ME_EDGE_TOKEN" or not EDGE_TOKEN:
        raise SystemExit("EDGE_DEVICE_TOKEN must be set in config.env before starting the server.")


if __name__ == "__main__":
    validate_security_config()
    init_db()
    _c = db()
    _n = close_unrestored_alerts(_c, "Server started; stale pending-restore alert closed")
    _c.commit()
    _c.close()
    if _n:
        print(f"[STARTUP] closed {_n} stale resolved-but-unrestored alert(s)")

    if LOCAL_SERIAL:
        threading.Thread(target=serial_worker, daemon=True).start()

    threading.Thread(target=command_watchdog_worker, daemon=True, name="command-watchdog").start()
    threading.Thread(target=watchdog_worker, daemon=True).start()

    app.run(host="0.0.0.0", port=PORT, debug=False)
