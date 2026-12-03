from pathlib import Path
import sqlite3
import sys
import tempfile

SERVER_DIR = Path(__file__).resolve().parents[1] / "server"
sys.path.insert(0, str(SERVER_DIR))
import app


def run():
    with tempfile.TemporaryDirectory() as td:
        app.DB = Path(td) / "app.db"
        app.last_state = None
        app.latest.update({
            "a": None, "b": None, "current": None, "status": "OFFLINE",
            "zone": "NONE", "relay": "UNKNOWN", "fault_type": "NONE",
            "fault_zone": "NONE", "timestamp": None, "arduino_connected": False,
            "calibration": "UNKNOWN", "open_threshold": None,
        })
        app.init_db()

        app.process_live(1.0, 0.8, 0.10, "OPEN", "ZONE A", "TRIPPED", "OPEN", "ZONE A")
        conn = sqlite3.connect(app.DB)
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM alerts ORDER BY id DESC LIMIT 1").fetchone()
        assert row and row["state"] == "NEW" and not row["resolved_by"]
        alert_id = row["id"]

        app.process_live(1.0, 0.8, 0.10, "OPEN", "ZONE A", "TRIPPED", "OPEN", "ZONE A")
        assert conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0] == 1

        conn.execute(
            "UPDATE alerts SET state='RESOLVED',resolved_by='tech_a',resolved_at=? WHERE id=?",
            ("2026-10-01T10:00:00+00:00", alert_id),
        )
        conn.execute(
            "INSERT INTO alert_actions(alert_id,created_at,action,username,details) VALUES(?,?,?,?,?)",
            (alert_id, "2026-10-01T10:00:00+00:00", "TECHNICIAN_RESOLVED", "tech_a", "test"),
        )
        conn.commit()
        app.process_live(1.0, 0.8, 0.10, "OPEN", "ZONE A", "TRIPPED", "OPEN", "ZONE A")
        assert conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0] == 1

        conn.execute(
            "INSERT INTO alert_actions(alert_id,created_at,action,username,details) VALUES(?,?,?,?,?)",
            (alert_id, "2026-10-01T10:01:00+00:00", "POWER_RESTORE_COMPLETED", "admin", "test"),
        )
        conn.commit()
        app.process_live(1.0, 0.8, 0.10, "OPEN", "ZONE A", "TRIPPED", "OPEN", "ZONE A")
        assert conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM alerts WHERE state IN ('NEW','ACKNOWLEDGED')").fetchone()[0] == 1

        app.cleanup_duplicate_alerts(conn)
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM alerts WHERE resolved_by='SYSTEM_CLEANUP'").fetchone()[0] == 0

        # The release must enforce at most one active workflow row per zone.
        indexes = [r[1] for r in conn.execute("PRAGMA index_list(alerts)").fetchall()]
        assert "idx_alerts_one_active_per_zone" in indexes

        conn.close()

    print("ALERT LIFECYCLE REGRESSION TEST: PASS")


if __name__ == "__main__":
    run()
