"""WeldSense bench logger: saves the ESP32's CSV output to a file and sends your keyboard commands to the ESP32.

    py -m pip install pyserial                     (once)
    py hardware\\bench_logger.py --port COM5 --out data\\bench\\dev\\run01.csv --ambient 27.5

The heater and fan are switched BY HAND. Type the key the moment you switch, then press Enter:
    h   I have just switched the heater ON      (logged as heater_on = 1)
    o   I have just switched the heater OFF     (logged as heater_on = 0)
    f   I have just switched the fan            (logged as fan_on, toggles)
    q   stop logging and write the manifest entry
heater_on / fan_on are therefore operator-reported events (manifest: heater_state_source), not measured currents.

The file is the RAW recording: do not edit it afterwards. Lines starting with '#' (ESP32 messages) are shown on
screen and saved separately in <out>.events.txt. At the end the script adds/updates this run in runs.json in the same
folder (kind MEASURED, recorded_on today, sensor, ambient, target) — check the values it prints.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import threading
from pathlib import Path

HEADER = "time_s,temp_C,heater_on,fan_on"


def is_data_row(line: str) -> bool:
    """A data row from the firmware: time (number), temperature (number or empty), heater 0/1, fan 0/1.
    Does NOT depend on having seen the header (the ESP32 may not reset when the port opens)."""
    parts = line.split(",")
    if len(parts) != 4 or parts[2] not in ("0", "1") or parts[3] not in ("0", "1"):
        return False
    try:
        float(parts[0])
        if parts[1] != "":
            float(parts[1])
    except ValueError:
        return False
    return True


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", required=True, help="serial port of the ESP32, e.g. COM5 (Windows) or /dev/ttyUSB0")
    ap.add_argument("--out", required=True, help="CSV file to write, e.g. data\\bench\\dev\\run01.csv")
    ap.add_argument("--ambient", type=float, required=True, help="room temperature in °C, measured before the run")
    ap.add_argument("--target", type=float, default=150.0, help="demo target °C for this run (default 150)")
    ap.add_argument("--sensor", default="K-type thermocouple + MAX6675, ESP32, 0.5 s",
                    help="sensor description written to runs.json")
    ap.add_argument("--notes", default="", help="free text for runs.json (block size, fan, base, ...)")
    ap.add_argument("--baud", type=int, default=115200)
    a = ap.parse_args()

    try:
        import serial  # pyserial
    except ImportError:
        sys.exit("pyserial is not installed: run  py -m pip install pyserial")

    out = Path(a.out)
    if out.exists():
        sys.exit(f"{out} already exists — use a new file name; raw recordings are never overwritten.")
    out.parent.mkdir(parents=True, exist_ok=True)
    events = out.with_suffix(out.suffix + ".events.txt")

    ser = serial.serial_for_url(a.port, baudrate=a.baud, timeout=1)   # also accepts COM5 / /dev/ttyUSB0
    stop = threading.Event()

    def keyboard():
        while not stop.is_set():
            try:
                cmd = input().strip().lower()
            except EOFError:
                break
            if cmd == "q":
                stop.set()
            elif cmd in ("h", "o", "f"):
                ser.write(cmd.encode())
            elif cmd:
                print("keys: h = heater switched ON, o = heater switched OFF, f = fan switched, q = quit")

    threading.Thread(target=keyboard, daemon=True).start()
    import time
    time.sleep(2.0)          # the ESP32 may restart when the port opens; give it time, then ask for CSV rows
    ser.reset_input_buffer()
    ser.write(b"c")
    last_c = time.time()
    print(f"Logging to {out}. Keys (then Enter): h = heater switched ON, o = heater switched OFF, "
          "f = fan switched, q = quit")
    rows = 0
    with open(out, "w", encoding="utf-8", newline="") as f, open(events, "w", encoding="utf-8") as ev:
        f.write(HEADER + "\n")
        while not stop.is_set():
            line = ser.readline().decode("utf-8", errors="replace").strip()
            if rows == 0 and time.time() - last_c > 3.0:      # no CSV rows yet: ask again (e.g. after a restart)
                ser.write(b"c")
                last_c = time.time()
            if not line or line.startswith(">"):               # readable-mode lines are not data
                continue
            if line.startswith("#"):
                stamp = dt.datetime.now().isoformat(timespec="seconds")
                print(line)
                ev.write(f"{stamp} {line}\n")
                ev.flush()
                continue
            if line == HEADER:
                continue
            if not is_data_row(line):
                print(f"  (ignored line: {line[:60]})")
                continue
            parts = line.split(",")
            f.write(line + "\n")
            f.flush()
            rows += 1
            if rows % 4 == 0:                                   # readable view every 2 s
                temp = f"{float(parts[1]):8.2f} °C" if parts[1] else "    ---- °C (sensor open/invalid)"
                print(f"  Time {float(parts[0]):7.1f} s | Temp {temp} | Heater {'ON ' if parts[2] == '1' else 'OFF'}"
                      f" | Fan {'ON' if parts[3] == '1' else 'OFF'}")
    ser.close()

    man_path = out.parent / "runs.json"
    man = json.loads(man_path.read_text(encoding="utf-8")) if man_path.exists() else []
    man = [m for m in man if m.get("file") != out.name]
    entry = {"file": out.name, "ambient_C": a.ambient, "target_C": a.target, "kind": "MEASURED",
             "recorded_on": dt.date.today().isoformat(), "sensor": a.sensor,
             "heater_state_source": "operator key presses (h/o) at the moment of manual switching",
             "notes": a.notes}
    man.append(entry)
    man_path.write_text(json.dumps(man, indent=2), encoding="utf-8")
    print(f"\nSaved {rows} rows to {out}\nManifest entry written to {man_path}:\n{json.dumps(entry, indent=2)}")


if __name__ == "__main__":
    main()
