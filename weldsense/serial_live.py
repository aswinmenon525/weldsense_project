"""Live ESP32 serial input for the dashboard (Bench Demonstration mode).

ONE owner of the COM port: a LiveSession opens the port in a background thread, reads the firmware's CSV rows
(hardware/esp32_weldsense_bench.ino: time_s,temp_C,heater_on,fan_on every 0.5 s), records them to a CSV file plus an
events file and a runs.json entry, and hands the UI thread-safe snapshots. Do not run bench_logger.py on the same port
at the same time: Windows lets only one program open a COM port.

Heater and fan states are OPERATOR-REPORTED: the dashboard buttons send the firmware's keys (h = heater ON,
o = heater OFF, f = fan toggle), and the ESP32 writes the state into every following row with its own clock. Nothing
here measures heater current or switches the heater, the fan or any mains supply.

Session registry: sessions live at module level (one per port), so Streamlit reruns, page refreshes or a second
browser tab reuse the running session instead of opening the port twice.
"""
from __future__ import annotations

import datetime as dt
import json
import queue
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .provenance import Kind
from .sensing import Reading

HEADER = "time_s,temp_C,heater_on,fan_on"
CSV_REQUEST_EVERY_S = 3.0      # ask the firmware for CSV output until rows arrive (it may restart on port open)
STARTUP_WAIT_S = 2.0           # the ESP32 DevKit usually restarts when the port is opened
NO_DATA_S = 5.0                # no row for this long after rows were arriving -> "no data" (cable unplugged?)
CLOSE_TIMEOUT_S = 2.0          # closing a vanished USB port can block on some drivers: never wait longer
MAX_MESSAGES = 30              # distinct recent ESP32 messages kept for the dashboard (repeats are counted)
SETTINGS_SETTLE_S = 3.0        # a settings change is logged once it has stayed the same this long (no +/- click spam)
MANIFEST_EVERY_S = 30.0        # runs.json is updated this often while recording (a crash leaves an accurate entry)


def parse_row(line: str):
    """(time_s, temp_C or None, heater_on, fan_on) for a firmware CSV data row, else None."""
    parts = line.strip().split(",")
    if len(parts) != 4 or parts[2] not in ("0", "1") or parts[3] not in ("0", "1"):
        return None
    try:
        t = float(parts[0])
        temp = float(parts[1]) if parts[1] != "" else None
    except ValueError:
        return None
    return t, temp, parts[2] == "1", parts[3] == "1"


def list_ports() -> list[str]:
    try:
        from serial.tools import list_ports as lp
        return [p.device for p in lp.comports()]
    except Exception:  # noqa: BLE001
        return []


@dataclass
class Status:
    state: str = "idle"            # idle · connecting · waiting_for_data · receiving · stopped · error
    message: str = ""
    rows: int = 0
    started_wall: str = ""
    last_rx_age_s: float | None = None
    heater_on: bool = False        # as last reported in a row (operator-reported)
    fan_on: bool = False
    csv_path: str = ""
    # recent ESP32 '#' messages and connection events, repeats grouped: (latest ESP32 time s or None, text,
    # count, first ESP32 time s or None). The events file keeps every single line.
    messages: list = field(default_factory=list)


@dataclass
class LiveSession:
    port: str
    baud: int
    out_csv: Path
    manifest_entry: dict
    opener: Callable | None = None           # tests inject a fake port; default = serial.serial_for_url
    _readings: list = field(default_factory=list, init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False)
    _cmds: "queue.Queue[tuple[str, str]]" = field(default_factory=queue.Queue, init=False)
    _stop: threading.Event = field(default_factory=threading.Event, init=False)
    _thread: threading.Thread | None = field(default=None, init=False)
    _status: Status = field(default_factory=Status, init=False)
    _last_rx_mono: float | None = field(default=None, init=False)
    _abandoned: bool = field(default=False, init=False)               # reader stuck in the driver after Disconnect
    _settings: dict = field(default_factory=dict, init=False)          # latest run settings from the dashboard
    _settings_changes: list = field(default_factory=list, init=False)  # [{changed_at, esp32_t_s, changes}]
    _pending: tuple | None = field(default=None, init=False)           # (settings, monotonic time last changed)

    # ---------------------------------------------------------------- lifecycle
    def start(self):
        if self.out_csv.exists():
            raise FileExistsError(f"{self.out_csv} already exists — raw recordings are never overwritten")
        self.out_csv.parent.mkdir(parents=True, exist_ok=True)
        self._status = Status(state="connecting", started_wall=dt.datetime.now().isoformat(timespec="seconds"),
                              csv_path=str(self.out_csv))
        self._settings = {k: self.manifest_entry[k] for k in SETTING_KEYS if k in self.manifest_entry}
        self._write_manifest(complete=False)
        self._thread = threading.Thread(target=self._run, name=f"weldsense-serial-{self.port}", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
        if self._thread is not None and self._thread.is_alive():
            # the reader is stuck inside the serial driver (seen with a vanished USB port): end the run anyway. Every
            # row received so far is already flushed to the CSV; runs.json is closed here.
            self._abandoned = True
            self._set(state="error", message="The serial port stopped responding (USB unplugged?). Recording stopped; "
                                             "the rows received so far are saved. Unplug and replug the ESP32, then "
                                             "connect again with a NEW run file name.")
            self._write_manifest(complete=True)

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._abandoned

    # ---------------------------------------------------------------- UI side (thread-safe)
    def snapshot(self) -> tuple[list[Reading], Status]:
        with self._lock:
            st = Status(**{**vars(self._status), "messages": list(self._status.messages)})
            st.last_rx_age_s = None if self._last_rx_mono is None else time.monotonic() - self._last_rx_mono
            if st.state == "receiving" and st.last_rx_age_s is not None and st.last_rx_age_s >= NO_DATA_S:
                # also decided here, so it shows even if the reader thread is stuck inside the driver
                st.state = "no_data"
                st.message = (f"no data from the ESP32 for {st.last_rx_age_s:.0f} s — USB cable unplugged or ESP32 "
                              "stopped? Check the cable. If it does not recover, press Disconnect and start a new run.")
            return list(self._readings), st

    def now_s(self) -> float | None:
        """Current time on the ESP32's clock: last row's time + time since it arrived. Keeps advancing when no rows
        arrive, so the sensor check reports STALE instead of freezing on the last value."""
        with self._lock:
            if not self._readings or self._last_rx_mono is None:
                return None
            return self._readings[-1].t_s + (time.monotonic() - self._last_rx_mono)

    def settings(self) -> dict:
        """The run settings currently recorded for this session (a tab that joins a running session uses these)."""
        with self._lock:
            return dict(self._pending[0] if self._pending else self._settings)

    def update_settings(self, settings: dict):
        """New run settings from the dashboard (ambient, demo target, confirmations). The change is committed — logged
        in the events file and kept in runs.json (settings at connect AND at the end) — once it has stayed the same
        for SETTINGS_SETTLE_S, so stepping the target 150 → 70 with the +/- buttons is one logged change."""
        new = {k: settings[k] for k in SETTING_KEYS if k in settings}
        with self._lock:
            base = self._pending[0] if self._pending else self._settings
            merged = {**base, **new}
            if merged == base:
                return
            self._pending = (merged, time.monotonic())

    def _commit_settings(self, force: bool = False):
        with self._lock:
            if not self._pending or (not force and time.monotonic() - self._pending[1] < SETTINGS_SETTLE_S):
                return
            new, self._pending = self._pending[0], None
            changed = {k: [self._settings.get(k), v] for k, v in new.items() if self._settings.get(k) != v}
            if not changed:
                return
            self._settings = new
            t = self._readings[-1].t_s if self._readings else None
            self._settings_changes.append({"changed_at": dt.datetime.now().isoformat(timespec="seconds"),
                                           "esp32_t_s": t, "changes": changed})
        self._cmds.put(("settings", "; ".join(f"{k} {a} -> {b}" for k, (a, b) in changed.items())))

    def report(self, event: str):
        """Operator-reported event from the dashboard: heater_on, heater_off, fan_on, fan_off."""
        if event not in ("heater_on", "heater_off", "fan_on", "fan_off"):
            raise ValueError(event)
        self._cmds.put((event, dt.datetime.now().isoformat(timespec="seconds")))

    # ---------------------------------------------------------------- reader thread
    def _set(self, **kw):
        with self._lock:
            for k, v in kw.items():
                setattr(self._status, k, v)

    def _event(self, ev, text: str, from_esp32: bool = False):
        stamp = dt.datetime.now().isoformat(timespec="seconds")
        with self._lock:
            t = self._readings[-1].t_s if self._readings else None
            if from_esp32:
                self._status.messages = _add_message(self._status.messages, t, text)
        if ev is not None:
            ev.write(f"{stamp} [ESP32 t={'—' if t is None else f'{t:.1f} s'}] {text}\n")
            ev.flush()

    def _run(self):
        ser = None
        events_path = self.out_csv.with_suffix(self.out_csv.suffix + ".events.txt")
        try:
            if self.opener is None:
                import serial  # pyserial
                ser = serial.serial_for_url(self.port, baudrate=self.baud, timeout=0.2, write_timeout=1.0)
            else:
                ser = self.opener(self.port, self.baud)
            with open(self.out_csv, "w", encoding="utf-8", newline="") as f, \
                    open(events_path, "w", encoding="utf-8") as ev:
                f.write(HEADER + "\n")
                f.flush()
                self._event(ev, f"port {self.port} opened at {self.baud} baud by the WeldSense dashboard")
                self._set(state="waiting_for_data", message="waiting for the ESP32 (it may restart on connect)")
                self._stop.wait(STARTUP_WAIT_S)
                try:
                    ser.reset_input_buffer()
                except Exception:  # noqa: BLE001
                    pass
                ser.write(b"c")
                last_c = time.monotonic()
                last_t = None
                last_man = time.monotonic()
                while not self._stop.is_set():
                    self._commit_settings()
                    if time.monotonic() - last_man >= MANIFEST_EVERY_S:
                        self._write_manifest(complete=False)       # keeps rows up to date if the program is killed
                        last_man = time.monotonic()
                    self._send_pending(ser, ev)
                    raw = ser.readline()
                    if self._status.rows == 0 and time.monotonic() - last_c > CSV_REQUEST_EVERY_S:
                        ser.write(b"c")
                        last_c = time.monotonic()
                    if not raw:
                        self._check_no_data(ev)
                        continue
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line or line == HEADER or line.startswith(">"):
                        continue
                    if line.startswith("#"):
                        self._event(ev, line, from_esp32=True)
                        continue
                    row = parse_row(line)
                    if row is None:
                        self._check_no_data(ev)
                        continue
                    t, temp, h, fan = row
                    if last_t is not None and t < last_t - 0.25:
                        self._event(ev, "ESP32 clock went backwards (restart?) — recording stopped")
                        self._set(state="error", message="The ESP32 restarted during the run (its clock went "
                                  "backwards). Recording stopped; start a new run.")
                        return
                    last_t = t
                    f.write(line + "\n")
                    f.flush()
                    rd = Reading(t, temp, "TC1", "C", Kind.MEASURED, {"heater_on": h, "fan_on": fan})
                    with self._lock:
                        self._readings.append(rd)
                        self._last_rx_mono = time.monotonic()
                        self._status.rows += 1
                        self._status.heater_on, self._status.fan_on = h, fan
                        resumed = self._status.state == "no_data"
                        self._status.state, self._status.message = "receiving", ""
                    if resumed:
                        self._event(ev, "data received again", from_esp32=True)
                self._commit_settings(force=True)
                self._send_pending(ser, ev)
                self._event(ev, "recording stopped by the user")
                self._set(state="stopped", message="disconnected by the user")
        except Exception as e:  # noqa: BLE001 — serial errors, unplugged cable, port in use
            msg = f"{type(e).__name__}: {e}"
            self._set(state="error", message=f"Connection lost — {msg}. The rows received so far are saved. Check the "
                                             "USB cable, then connect again with a NEW run file name.")
            try:                                                 # the error goes into the events file too
                with open(events_path, "a", encoding="utf-8") as ev2:
                    self._event(ev2, f"CONNECTION ERROR — recording stopped: {msg}", from_esp32=True)
            except Exception:  # noqa: BLE001
                pass
        finally:
            self._commit_settings(force=True)
            self._write_manifest(complete=True)                  # before closing: a close can hang on some drivers
            if ser is not None:
                closer = threading.Thread(target=_quiet_close, args=(ser,), daemon=True)
                closer.start()
                closer.join(CLOSE_TIMEOUT_S)

    def _check_no_data(self, ev):
        """Rows were arriving and then stopped (cable unplugged, ESP32 stalled): say so instead of looking frozen."""
        with self._lock:
            if self._last_rx_mono is None or self._status.state != "receiving":
                return
            gap = time.monotonic() - self._last_rx_mono
            if gap < NO_DATA_S:
                return
            self._status.state = "no_data"
            self._status.message = (f"no data from the ESP32 for {gap:.0f} s — USB cable unplugged or ESP32 stopped? "
                                    "Check the cable. If it does not recover, press Disconnect and start a new run.")
        self._event(ev, f"no data from the ESP32 for {gap:.0f} s", from_esp32=True)

    def _send_pending(self, ser, ev):
        while True:
            try:
                event, stamp = self._cmds.get_nowait()
            except queue.Empty:
                return
            with self._lock:
                h, fan = self._status.heater_on, self._status.fan_on
            if event == "settings":
                self._event(ev, f"operator changed run settings in the dashboard: {stamp}")
                continue
            key = {"heater_on": b"h", "heater_off": b"o"}.get(event)
            if event == "fan_on" and not fan or event == "fan_off" and fan:
                key = b"f"                                      # the firmware's fan key toggles
            if key is None:
                self._event(ev, f"operator reported {event} — no change (already in that state)")
                continue
            ser.write(key)
            self._event(ev, f"operator reported {event} via dashboard (clicked {stamp}); key "
                            f"'{key.decode()}' sent to the ESP32 — OPERATOR-REPORTED, not measured")

    # ---------------------------------------------------------------- manifest (runs.json next to the CSV)
    def _write_manifest(self, complete: bool):
        with _MANIFEST_LOCK:
            self._write_manifest_locked(complete)

    def _write_manifest_locked(self, complete: bool):
        path = self.out_csv.parent / "runs.json"
        try:
            man = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        except Exception:  # noqa: BLE001
            man = []
        man = [m for m in man if m.get("file") != self.out_csv.name]
        with self._lock:
            rows = self._status.rows
            now_settings, changes = dict(self._settings), list(self._settings_changes)
        at_connect = {k: self.manifest_entry[k] for k in SETTING_KEYS if k in self.manifest_entry}
        entry = {"file": self.out_csv.name, **self.manifest_entry, **now_settings, "kind": "MEASURED",
                 "recorded_on": dt.date.today().isoformat(),
                 "heater_state_source": "operator-reported via WeldSense dashboard buttons (keys h/o/f sent to the "
                                        "ESP32, which records them with its own clock)",
                 "recorded_by": "WeldSense dashboard live serial", "rows": rows, "recording_complete": complete}
        if changes:      # top-level values are the LATEST settings; what was set at connect is kept beside them
            entry["settings_at_connect"] = at_connect
            entry["settings_changes"] = changes
        man.append(entry)
        path.write_text(json.dumps(man, indent=2), encoding="utf-8")


_MANIFEST_LOCK = threading.Lock()
SETTING_KEYS = ("ambient_C", "ambient_confirmed", "target_C", "target_confirmed")


def _quiet_close(ser):
    try:
        ser.close()
    except Exception:  # noqa: BLE001
        pass


def _add_message(messages: list, t, text: str) -> list:
    """Group a repeated message with the previous identical one (count + time range) so repeats cannot push other
    messages out; keep the newest MAX_MESSAGES distinct entries."""
    if messages and messages[-1][1] == text:
        _, _, n, t_first = messages[-1]
        return messages[:-1] + [(t, text, n + 1, t_first)]
    return (messages + [(t, text, 1, t)])[-MAX_MESSAGES:]


def heating_while_marked_off(readings: list, now_s: float | None, window_s: float = 60.0, rise_C: float = 3.0,
                             grace_s: float = 180.0) -> str | None:
    """Warning text when the MEASURED block temperature keeps rising while the heater is marked OFF (forgot to press
    Mark Heater ON, or the heater was not really switched off). CALCULATED from the readings; it cannot tell why."""
    if not readings or now_s is None or readings[-1].meta.get("heater_on"):
        return None
    off_t = next((b.t_s for a, b in zip(reversed(readings[:-1]), reversed(readings[1:]))
                  if a.meta.get("heater_on") and not b.meta.get("heater_on")), None)
    if off_t is not None and now_s - off_t < grace_s:
        return None    # overshoot after switching off is normal: about 2 min on the real rig (16 Dec 2026 runs)
    win = [r for r in readings if r.value_C is not None and r.t_s >= now_s - window_s]
    if len(win) < 10 or win[-1].t_s - win[0].t_s < 0.8 * window_s:
        return None
    k = min(5, len(win) // 2)
    rise = sum(r.value_C for r in win[-k:]) / k - sum(r.value_C for r in win[:k]) / k
    if rise < rise_C:
        return None
    if off_t is None:
        return (f"Block temperature rose {rise:.1f} °C in the last {window_s:.0f} s, but the heater is not marked ON. "
                "If you switched the heater on, press Mark Heater ON now — the status and the forecast depend on it.")
    return (f"Block temperature still rose {rise:.1f} °C in the last {window_s:.0f} s, although the heater was marked "
            f"OFF {now_s - off_t:.0f} s ago. Check that the heater is really switched off.")


# ---------------------------------------------------------------- registry (one session per port, per process)
_REGISTRY: dict[str, LiveSession] = {}
_REG_LOCK = threading.Lock()
_SEQ = iter(range(1, 10**9))                       # start order of sessions


def get(port: str) -> LiveSession | None:
    with _REG_LOCK:
        return _REGISTRY.get(port)


def latest() -> LiveSession | None:
    """The most recently started session (running or finished), for the end-of-run screen."""
    with _REG_LOCK:
        return max(_REGISTRY.values(), key=lambda x: getattr(x, "seq", 0), default=None)


def active() -> LiveSession | None:
    with _REG_LOCK:
        return next((s for s in _REGISTRY.values() if s.running), None)


def connect(port: str, baud: int, out_csv: Path, manifest_entry: dict, opener=None) -> LiveSession:
    """Start a session on `port`, or return the one already running there (never opens a port twice)."""
    with _REG_LOCK:
        cur = _REGISTRY.get(port)
        if cur is not None and cur.running:
            return cur
        s = LiveSession(port, baud, Path(out_csv), manifest_entry, opener)
        s.start()
        s.seq = next(_SEQ)
        _REGISTRY[port] = s
        return s


def disconnect(port: str):
    with _REG_LOCK:
        s = _REGISTRY.get(port)
    if s is not None:
        s.stop()


def active_alert(messages: list, now_s: float | None, within_s: float = 6.0) -> tuple[str, str] | None:
    """The ESP32 warning to show NOW, if any: ('danger' | 'action', text). The firmware repeats a warning every 2 s
    while its condition holds, so a warning older than `within_s` (ESP32 clock) is treated as cleared."""
    if now_s is None:
        return None
    for t, text, *_ in reversed(messages):
        if t is None or now_s - t > within_s:
            break
        if "CONNECTION ERROR" in text or text.startswith("no data") or text == "data received again":
            continue
        if "DANGER" in text or "still rising" in text.lower():
            return "danger", text.lstrip("# ").strip()
        if "switch the heater OFF" in text:
            return "action", text.lstrip("# ").replace(", then press o", "").strip()
    return None
