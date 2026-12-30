"""Simulator for demo data (everything produced here is labelled SIMULATED).

Two scenarios, matching the two dashboard modes:
  * bench_run(): a steel block heated by a cartridge heater, then cooling in air (optionally with a fan that
    the operator switches on by hand at a chosen time). It uses S355 steel properties and assumed heat-loss values, so it
    is NOT a model of our real rig, which heats an aluminium block.
  * weld_job(): a multi-pass weld on an S355 plate, lumped (mean plate temperature), heat input per pass
    from the entered welding parameters.

Physics: lumped heat balance m*cp(T)*dT/dt = P_in - h*A*(T - Ta) - eps*sigma*A*(T^4 - Ta^4) - fixture loss.
cp(T) from the material database. Convection coefficients and emissivity are ASSUMED (typical textbook
orders of magnitude for still air / small fan); the predictor does NOT use them — it fits the readings.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .matdb import Material
from .provenance import Kind
from .sensing import Reading

SIGMA = 5.670e-8
SENSOR_RESOLUTION_C = 0.25   # MAX6675: 12-bit reading, 0.25 C per step


@dataclass
class SimSettings:
    h_still: float = 10.0        # W/m2K still air (ASSUMED)
    h_fan: float = 35.0          # W/m2K small fan (ASSUMED)
    emissivity: float = 0.7      # oxidised steel surface (ASSUMED)
    h_fixture: float = 3.0       # W/m2K equivalent conduction into supports (ASSUMED)
    noise_sd_C: float = 0.4      # thermocouple noise (ASSUMED)
    dropout_p: float = 0.0       # share of readings lost
    sample_s: float = 0.5        # 2 readings per second
    seed: int = 1


def _loss(T: float, Ta: float, area: float, h: float, s: SimSettings) -> float:
    Tk, Tak = T + 273.15, Ta + 273.15
    return (h + s.h_fixture) * area * (T - Ta) + s.emissivity * SIGMA * area * (Tk ** 4 - Tak ** 4)


def _sensor(T: float, rng, s: SimSettings) -> float | None:
    if s.dropout_p and rng.random() < s.dropout_p:
        return None
    v = T + rng.normal(0, s.noise_sd_C)
    return round(v / SENSOR_RESOLUTION_C) * SENSOR_RESOLUTION_C


def bench_run(mat: Material, block_mm=(100.0, 60.0, 25.0), heater_W: float = 250.0, T_amb: float = 28.0,
              heat_to_C: float = 260.0, record_s: float = 900.0, fan_on_at_s: float | None = None,
              s: SimSettings | None = None, fault_from_s: float | None = None) -> tuple[list[Reading], np.ndarray]:
    """Heat the block until heat_to_C, switch the heater off, record cooling. Returns readings and the
    true temperature trace [t, T]. fault_from_s: thermocouple disconnected (no readings) from that time."""
    s = s or SimSettings()
    rng = np.random.default_rng(s.seed)
    L, W, H = (x / 1000 for x in block_mm)
    vol, area = L * W * H, 2 * (L * W + L * H + W * H)
    mass = vol * mat.density()
    T, t, dt, heater = T_amb, 0.0, 0.1, True
    readings, truth, next_sample = [], [], 0.0
    while t <= record_s + 1e-9:
        if heater and T >= heat_to_C:
            heater = False
        fan = fan_on_at_s is not None and t >= fan_on_at_s
        P = heater_W if heater else 0.0
        T += (P - _loss(T, T_amb, area, s.h_fan if fan else s.h_still, s)) * dt / (mass * mat.specific_heat(T))
        t += dt
        if t >= next_sample - 1e-9:
            v = None if (fault_from_s is not None and t >= fault_from_s) else _sensor(T, rng, s)
            readings.append(Reading(round(t, 2), v, "TC1", "C", Kind.SIMULATED,
                                    {"heater_on": heater, "fan_on": fan}))
            truth.append((t, T))
            next_sample += s.sample_s
    return readings, np.array(truth)


@dataclass
class WeldPass:
    number: int
    arc_start_s: float
    arc_end_s: float
    heat_into_plate_J: float


def weld_job(mat: Material, plate_mm=(400.0, 300.0, 6.0), passes: int = 6, U: float = 24.0, I: float = 200.0,
             v_mm_s: float = 5.0, pass_len_mm: float = 300.0, eta: float = 0.8, gap_s: float = 90.0,
             T_amb: float = 28.0, T_start: float = 28.0, s: SimSettings | None = None,
             fault_from_s: float | None = None) -> tuple[list[Reading], np.ndarray, list[WeldPass]]:
    """Multi-pass job: arc on for pass_len/v seconds (net heat eta*U*I into the plate), then a fixed
    handling gap (the simulated welder does not wait for WeldSense). Lumped plate: readings represent the
    plate temperature at the measurement location; readings during arc-on are flagged arc_on and are not
    used for interpass decisions."""
    s = s or SimSettings()
    rng = np.random.default_rng(s.seed)
    L, W, H = (x / 1000 for x in plate_mm)
    area = 2 * L * W
    mass = L * W * H * mat.density()
    arc_s = pass_len_mm / v_mm_s
    P_arc = eta * U * I
    T, t, dt = T_start, 0.0, 0.1
    readings, truth, plan, next_sample = [], [], [], 0.0
    t_cursor = gap_s / 2
    for k in range(passes):
        plan.append(WeldPass(k + 1, t_cursor, t_cursor + arc_s, P_arc * arc_s))
        t_cursor += arc_s + gap_s
    end = t_cursor + gap_s
    while t <= end:
        arc = any(p.arc_start_s <= t < p.arc_end_s for p in plan)
        T += ((P_arc if arc else 0.0) - _loss(T, T_amb, area, s.h_still, s)) * dt / (mass * mat.specific_heat(T))
        t += dt
        if t >= next_sample - 1e-9:
            v = None if (fault_from_s is not None and t >= fault_from_s) else _sensor(T, rng, s)
            readings.append(Reading(round(t, 2), v, "TC1", "C", Kind.SIMULATED, {"arc_on": arc}))
            truth.append((t, T))
            next_sample += s.sample_s
    return readings, np.array(truth), plan
