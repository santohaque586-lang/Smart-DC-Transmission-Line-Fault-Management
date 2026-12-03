import os
import threading
import time

import requests
import serial

SERVER_URL = os.getenv("SERVER_URL", "http://127.0.0.1:5000").rstrip("/")
TOKEN = os.getenv("EDGE_DEVICE_TOKEN", "CHANGE_ME_EDGE_TOKEN")
ARDUINO_PORT = os.getenv("ARDUINO_PORT", "COM7")
BAUD = int(os.getenv("BAUD", "9600"))

HEADERS = {"X-Edge-Token": TOKEN}
serial_port = None
serial_lock = threading.RLock()
stop_event = threading.Event()
http = requests.Session()
http.headers.update(HEADERS)

# Serial command correlation: the Arduino ACK has no command ID, so the gateway
# associates each outbound command with the ACK that follows it. This prevents
# one command's ACK from completing an older command of the same type.
pending_lock = threading.RLock()
pending_commands = {}  # command_id -> command text



def close_serial():
    global serial_port
    with serial_lock:
        try:
            if serial_port and serial_port.is_open:
                serial_port.close()
        except Exception:
            pass
        serial_port = None


def connect_serial():
    global serial_port
    with serial_lock:
        if serial_port is None or not serial_port.is_open:
            print(f"[SERIAL] Connecting to {ARDUINO_PORT} @ {BAUD}...")
            serial_port = serial.Serial(ARDUINO_PORT, BAUD, timeout=0.20, write_timeout=1)
            # Opening a UNO serial port normally resets it. Allow the reset to settle,
            # but do not block telemetry processing for the entire boot calibration period.
            time.sleep(1.2)
            print("[SERIAL] Connected.")


def write_serial(command):
    connect_serial()
    with serial_lock:
        serial_port.write((command + "\n").encode())
        serial_port.flush()


def send_command_result(command_id, status, result):
    try:
        http.post(
            SERVER_URL + "/api/edge/command_result",
            json={"id": command_id, "status": status, "result": result},
            timeout=2,
        )
    except Exception as exc:
        print("[SERVER] command result error:", exc)


def poll_commands():
    try:
        response = http.get(SERVER_URL + "/api/edge/commands", timeout=2)
        response.raise_for_status()
        commands = response.json()
        for command in commands:
            command_id = int(command["id"])
            command_text = command["command"]
            try:
                # Register correlation BEFORE writing so a very fast Arduino ACK
                # cannot arrive before the gateway knows which command it belongs to.
                with pending_lock:
                    pending_commands[command_id] = command_text
                write_serial(command_text)
                print(f"[COMMAND] #{command_id} -> {command_text}")
                send_command_result(
                    command_id,
                    "SENT",
                    "Command delivered to Arduino; waiting for Arduino acknowledgement.",
                )
            except Exception as exc:
                with pending_lock:
                    pending_commands.pop(command_id, None)
                print("[COMMAND] send error:", exc)
                send_command_result(command_id, "FAILED", str(exc))
    except Exception as exc:
        print("[SERVER] command polling error:", exc)


def handle_command_ack_line(line):
    parts = line.split("|")
    if len(parts) < 3 or parts[0] != "CMD_ACK":
        return False
    key = parts[1]
    status = parts[2]
    result = "|".join(parts[3:]) if len(parts) > 3 else status
    command_map = {
        "POWER_TRIP": "POWER|TRIP",
        "POWER_RESTORE": "POWER|RESTORE",
        "STARTUP_CALIBRATE": "STARTUP_CALIBRATE",
        "CALIBRATE_CANCEL": "CALIBRATE_CANCEL",
        "ZERO_CALIBRATE_CANCEL": "ZERO_CALIBRATE_CANCEL",
    }
    command_text = command_map.get(key)
    if not command_text:
        return False

    command_id = None
    with pending_lock:
        # Prefer the oldest matching command, preserving FIFO semantics for
        # repeated commands while preventing cross-command acknowledgement.
        matches = [cid for cid, text_value in pending_commands.items() if text_value == command_text]
        if matches:
            command_id = min(matches)
            pending_commands.pop(command_id, None)

    payload = {
        "command": command_text,
        "status": "OK" if status in ("OK", "ALREADY_ON") else "FAILED",
        "result": result,
    }
    if command_id is not None:
        payload["id"] = command_id
        print(f"[ACK] #{command_id} <- {line}")
    else:
        print(f"[ACK] unmatched <- {line}")
    try:
        response = http.post(SERVER_URL + "/api/edge/command_ack", json=payload, timeout=2)
        if response.status_code != 200:
            print("[SERVER] command ACK rejected:", response.status_code, response.text)
    except Exception as exc:
        print("[SERVER] command ACK error:", exc)
    return True

def ingest_line(line):
    line = line.strip()
    if not line:
        return
    if handle_command_ack_line(line):
        return
    if line.startswith("BOOT|"):
        # A controller reboot starts a new command correlation epoch.
        # Do not allow an ACK from the new boot to be matched to an old command.
        with pending_lock:
            pending_commands.clear()
        print("[COMMAND] pending command correlation cleared after Arduino boot")
    parts = line.split("|")

    if len(parts) >= 8 and parts[0] == "DATA":
        try:
            payload = {
                "a": float(parts[1]),
                "b": float(parts[2]),
                "current": float(parts[3]),
                "status": parts[4],
                "zone": parts[5],
                "relay": parts[7],
                "fault_type": parts[9] if len(parts) >= 10 else "NONE",
                "fault_zone": parts[10] if len(parts) >= 11 else "NONE",
            }
            # V2.4 extended DATA fields are optional and backward compatible.
            if len(parts) >= 13 and parts[11] == "POWERSTATE":
                payload["power_state"] = parts[12]
            if len(parts) >= 15 and parts[13] == "CAL_READY":
                payload["cal_ready"] = parts[14] == "1"

            response = http.post(SERVER_URL + "/api/edge/ingest", json=payload, timeout=1.5)
            if response.status_code != 200:
                print("[SERVER] telemetry rejected:", response.status_code, response.text)
        except Exception as exc:
            print("[TELEMETRY] parse/send error:", exc)
        return

    try:
        response = http.post(
            SERVER_URL + "/api/edge/event",
            json={"line": line},
            timeout=1.5,
        )
        if response.status_code != 200:
            print("[SERVER] event rejected:", response.status_code, response.text)
    except Exception as exc:
        print("[EVENT] send error:", exc)


def serial_reader_worker():
    while not stop_event.is_set():
        try:
            connect_serial()
            with serial_lock:
                raw = serial_port.readline()
            if raw:
                line = raw.decode(errors="ignore").strip()
                if line:
                    print("[ARDUINO]", line)
                    ingest_line(line)
        except Exception as exc:
            print("[SERIAL READER]", exc)
            close_serial()
            time.sleep(1.5)


def command_worker():
    # Poll often enough for normal controls, while the server deliberately holds
    # non-emergency commands until the Arduino reports itself ready.
    while not stop_event.is_set():
        try:
            poll_commands()
        except Exception as exc:
            print("[COMMAND WORKER]", exc)
        stop_event.wait(0.5)


def main():
    print("============================================")
    print(" SMART FAULT INDUSTRY - EDGE GATEWAY V2.4.6")
    print("============================================")
    print("Server:", SERVER_URL)
    print("Arduino:", ARDUINO_PORT)
    print()

    if TOKEN == "CHANGE_ME_EDGE_TOKEN":
        print("[ERROR] EDGE_DEVICE_TOKEN is still the default.")
        print("Edit config.env and restart.")
        return

    reader = threading.Thread(target=serial_reader_worker, name="serial-reader", daemon=True)
    commands = threading.Thread(target=command_worker, name="command-poller", daemon=True)
    reader.start()
    commands.start()

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nGateway stopped.")
    finally:
        stop_event.set()
        close_serial()


if __name__ == "__main__":
    main()
