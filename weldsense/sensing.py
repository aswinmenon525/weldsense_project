"""Sensor layer: one reading format, quality checks, smoothing, and data sources.

Sources
  * SimulatedSource  - readings produced by WeldSense's simulator (provenance SIMULATED)
  * CsvReplaySource  - plays back a logged CSV, e.g. from the ESP32 bench rig (provenance MEASURED
                       if the file comes from a physical sensor, as declared by the user)
  * Live ESP32 serial - weldsense/serial_live.py (LiveSession), Bench mode; Esp32SerialSource only names it.
"""
from __future__ import annotations

import csv
import math
from dataclasses import dataclass, field
from pathlib import Path

from .provenance import Kind


@dataclass
class Reading:
    t_s: float                  # seconds since the start of the record
    value_C: float | None       # None = no value (dropout)
    sensor_id: str = "TC1"
    unit: str = "C"
    kind: Kind = Kind.SIMULATED
    meta: dict = field(default_factory=dict)   # e.g. {"arc_on": True, "fan_on": False}


# ---- quality checks ------------------------------------------------------------------------------
# Valid ranges per sensor type. K-type thermocouple + MAX31855: about -200 to +1350 C (chip range);
# the plausible range for interpass / bench block use is set by the user (defaults below).
SENSOR_TYPES = {
    "K-type thermocouple (MAX31855)": {"min_C": -20.0, "max_C": 1300.0},
    "Simulated sensor": {"min_C": -20.0, "max_C": 1300.0},
}


@dataclass
class QualitySettings:
    min_C: float = -20.0
    max_C: float = 1300.0
    stale_after_s: float = 5.0          # no valid reading for longer than this -> stale
    max_rate_C_per_s: float = 50.0      # faster change between readings is treated as a spike
    dropout_window: int = 10            # look at the last N readings
    max_dropout_share: float = 0.5      # more than this share missing -> unreliable


@dataclass
class Quality:
    valid: bool
    problems: list[str]
    last_valid_t: float | None
    age_s: float | None


def check_reading(r: Reading, prev_valid: Reading | None, q: QualitySettings) -> list[str]:
    """Problems with one reading (empty list = usable)."""
    if r.value_C is None or (isinstance(r.value_C, float) and math.isnan(r.value_C)):
        return ["dropout"]
    probs = []
    if not (q.min_C <= r.value_C <= q.max_C):
        probs.append("out_of_range")
    if prev_valid is not None and r.t_s > prev_valid.t_s:
        rate = abs(r.value_C - prev_valid.value_C) / (r.t_s - prev_valid.t_s)
        if rate > q.max_rate_C_per_s:
            probs.append("impossible_jump")
    return probs


def clean(readings: list[Reading], q: QualitySettings) -> tuple[list[Reading], list[tuple[Reading, list[str]]]]:
    """Split readings into usable ones and rejected ones (with reasons)."""
    good, bad, prev = [], [], None
    for r in readings:
        p = check_reading(r, prev, q)
        if p:
            bad.append((r, p))
        else:
            good.append(r)
            prev = r
    return good, bad


def assess(readings: list[Reading], now_s: float, q: QualitySettings) -> Quality:
    """Overall sensor state at time now_s."""
    good, bad = clean(readings, q)
    problems = []
    last_t = good[-1].t_s if good else None
    age = None if last_t is None else now_s - last_t
    if last_t is None:
        problems.append("no valid reading")
    elif age > q.stale_after_s:
        problems.append(f"stale: last valid reading {age:.1f} s ago")
    recent = readings[-q.dropout_window:]
    if recent:
        rejected_t = {id(r) for r, _ in bad}
        share = sum(1 for r in recent if id(r) in rejected_t) / len(recent)
        if share > q.max_dropout_share:
            problems.append(f"unreliable: {share:.0%} of the last {len(recent)} readings rejected")
    if readings:
        last = readings[-1]
        lp = check_reading(last, good[-1] if good and good[-1] is not last else None, q)
        if lp and "dropout" not in lp:
            problems.append("latest reading rejected: " + ", ".join(lp))
    return Quality(valid=not problems, problems=problems, last_valid_t=last_t, age_s=age)


# ---- smoothing for display --------------------------------------------------------------------------
class TemperatureFilter:
    """Constant-velocity Kalman filter (state: temperature and its rate of change) for the displayed value.

    It is NOT used by the cooling forecast, which fits the raw valid readings. Its lag is tested
    (tests/test_sensing.py): because it tracks the rate of change, it follows a steady ramp without
    a persistent offset.
    """

    def __init__(self, meas_sd: float = 1.0, accel_sd: float = 0.5):
        self.r = meas_sd ** 2
        self.qa = accel_sd ** 2
        self.x = None
        self.P = None
        self.t = None

    def update(self, t: float, z: float) -> float:
        if self.x is None:
            self.x, self.P, self.t = [z, 0.0], [[self.r, 0.0], [0.0, 100.0]], t
            return z
        dt = max(t - self.t, 1e-6)
        self.t = t
        T, v = self.x
        T, v = T + v * dt, v
        P = self.P
        q11, q12, q22 = self.qa * dt ** 4 / 4, self.qa * dt ** 3 / 2, self.qa * dt ** 2
        p11 = P[0][0] + 2 * dt * P[0][1] + dt * dt * P[1][1] + q11
        p12 = P[0][1] + dt * P[1][1] + q12
        p22 = P[1][1] + q22
        s = p11 + self.r
        k1, k2 = p11 / s, p12 / s
        y = z - T
        self.x = [T + k1 * y, v + k2 * y]
        self.P = [[(1 - k1) * p11, (1 - k1) * p12], [(1 - k1) * p12, p22 - k2 * p12]]
        return self.x[0]


# ---- sources ------------------------------------------------------------------------------------------
_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def parse_state(raw) -> bool | None:
    """Strict on/off parsing for heater_on / fan_on / arc_on: 1/0, true/false, yes/no, on/off (any case).
    Blank or anything else -> None (UNKNOWN), never False."""
    v = ("" if raw is None else str(raw)).strip().lower()
    return True if v in _TRUE else False if v in _FALSE else None


def heater_column_status(readings: list) -> tuple[str, str]:
    """('valid' | 'missing' | 'invalid' | 'no_transition', explanation) for the heater_on data of a log.
    'valid' needs every row to carry a recognised value AND at least one ON reading followed by an OFF reading."""
    vals = [r.meta["heater_on"] for r in readings if "heater_on" in r.meta]
    if not vals:
        return "missing", "no heater_on column"
    bad = sum(v is None for v in vals)
    if bad:
        return "invalid", f"{bad} of {len(vals)} heater_on values are blank or not recognised (use 1/0 or true/false)"
    on_idx = [i for i, v in enumerate(vals) if v]
    if not on_idx:
        return "no_transition", "heater_on is never ON in this log"
    if on_idx[-1] == len(vals) - 1:
        return "no_transition", "heater_on never switches from ON to OFF in this log"
    return "valid", "heater_on recorded for every reading, with an ON-to-OFF transition"


class CsvReplaySource:
    """Plays back a CSV log with columns time_s, temp_C (optional: heater_on, fan_on, arc_on).
    A welding log WITHOUT arc_on cannot separate pre-pass readings from readings during the arc: the engine then
    treats the arc state as unknown (no t8/5) unless the user confirms the log holds pre-pass readings only.

    kind: MEASURED if the file was recorded by a physical sensor (declared by the user), else SIMULATED.
    """

    def __init__(self, path: str | Path, kind: Kind = Kind.MEASURED, sensor_id: str = "TC1"):
        self.path, self.kind, self.sensor_id = Path(path), kind, sensor_id

    def columns(self) -> list[str]:
        with open(self.path, newline="", encoding="utf-8") as f:
            return [c.strip() for c in (next(csv.reader(f), []) or [])]

    def readings(self) -> list[Reading]:
        out = []
        with open(self.path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                raw = (row.get("temp_C") or "").strip()
                v = float(raw) if raw not in ("", "nan", "NaN") else None
                meta = {k: parse_state(row[k]) for k in ("heater_on", "fan_on", "arc_on") if k in row}
                out.append(Reading(float(row["time_s"]), v, self.sensor_id, "C", self.kind, meta))
        return out


class Esp32SerialSource:
    """Live ESP32 input is implemented in weldsense/serial_live.py (LiveSession): the firmware
    (hardware/esp32_weldsense_bench.ino, MAX6675) sends CSV rows time_s,temp_C,heater_on,fan_on over USB serial.
    This class only names the source for the UI."""
    name = "ESP32 serial (live, Bench mode)"
