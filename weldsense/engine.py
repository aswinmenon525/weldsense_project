"""WeldSense V1 engine: Measure → check sensor → estimate → predict cooling → compare with limits → status.

evaluate() turns the readings available at time `now_s` plus the job setup into one structured state.
That state is what the dashboard shows and the ONLY thing the Copilot may explain.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from . import energy as en
from . import forecast as fc
from . import matdb
from . import status as stt
from . import t85 as t85m
from .provenance import Kind
from .sensing import QualitySettings, Reading, TemperatureFilter, assess, clean


@dataclass
class JobConfig:
    mode: str = stt.WELDING                 # "welding" or "bench"
    material_key: str = "S355"
    thickness_mm: float = 6.0
    process: str = "MAG (GMAW)"
    U_V: float = 24.0
    I_A: float = 200.0
    travel_speed_mm_s: float = 5.0
    pass_length_mm: float = 300.0
    arc_time_s: float = 60.0
    eta_thermal: float = 0.85               # EN 1011-2 Annex D, MAG (process 135); 0.80 (EN 1011-1) = sensitivity case
    eta_power_source: float = 0.85
    pulsed: bool = False
    meter_kWh: float | None = None          # MEASURED grid-energy meter reading for one pass (optional)
    ambient_C: float = 28.0
    inputs_confirmed: bool = False          # False: welding parameters are PRESET examples (provenance ASSUMED)
    ambient_confirmed: bool = False         # False: ambient is a PRESET (provenance ASSUMED)
    limits: stt.Limits = field(default_factory=stt.Limits)
    demo_target_C: float | None = None
    demo_target_confirmed: bool = False     # False: the default bench target (provenance ASSUMED)
    t85_range: tuple[float, float] | None = None
    joint_type: str = "butt_between_runs"  # EN 1011-2 Table D.1 configuration (config/en1011_conventions.json)
    F2_user: float | None = None            # only for configurations where Table D.1 gives an F2 range
    measurement_location: str = ""          # REQUIRED for t8/5: T0 must be measured at a defined point
    heater_state: str = "logged"            # bench: "logged" (heater_on in the data) · "cooling_only" (user confirmed
                                            # the log holds only post-heater-off readings) · "unknown"
    arc_state: str = "logged"               # "logged": readings carry arc_on · "prepass_only": user confirmed the log
                                            # holds only pre-pass (arc-off) readings · "unknown": no arc_on information
    data_kind: Kind = Kind.SIMULATED        # provenance of the temperature readings
    quality: QualitySettings = field(default_factory=QualitySettings)


def _active(r: Reading, mode: str = stt.BENCH) -> bool:
    """Heat source on? Bench: the heater (heater_on). Welding: the arc (arc_on) only — a bench heater_on column is
    never read as a welding arc."""
    return bool(r.meta.get("heater_on") if mode == stt.BENCH else r.meta.get("arc_on"))


def _next_pass_t85(mat, Q, cfg: JobConfig, good: list[Reading], sensor_valid: bool, active_now: bool):
    """t8/5 for the NEXT pass uses the pre-pass (interpass) plate temperature: the latest valid reading taken
    with the arc OFF, at the stated measurement location. Unavailable while the arc is on, with an invalid
    sensor, without a measurement location, or with an incomplete joint configuration."""
    why = ""
    T0 = None
    if active_now:
        why = ("arc is ON — the next-pass t8/5 is calculated from the pre-pass temperature measured after this "
               "run, not from readings taken during the arc")
    elif not sensor_valid:
        why = "no valid sensor reading (see sensor health)"
    elif cfg.arc_state == "unknown":
        why = ("the log has no arc_on column, so arc-off (pre-pass) readings cannot be told apart from readings taken "
               "during welding — add arc_on to the CSV, or confirm that the log contains only pre-pass readings")
    elif not cfg.measurement_location.strip():
        why = "measurement location not entered — the pre-pass temperature must be measured at a defined point"
    else:
        off = [r for r in good if not _active(r, stt.WELDING)]
        if not off:
            why = "no reading with the arc off yet"
        else:
            T0 = off[-1].value_C
    try:
        F2, F3, jlabel, _ = t85m.joint_factors(cfg.joint_type, cfg.F2_user)
    except ValueError as e:
        F2 = F3 = None
        jlabel = ""
        why = why or str(e)
        T0 = None
    note = (f"latest valid arc-off reading at {cfg.measurement_location.strip()} ({cfg.data_kind.value})"
            if T0 is not None else "")
    return t85m.estimate(mat, Q, cfg.thickness_mm, T0, F2 or 1.0, F3 or 1.0, cfg.t85_range, joint_label=jlabel,
                         eta_thermal=cfg.eta_thermal, T0_note=note, unavailable_reason=why)


def evaluate(readings: list[Reading], now_s: float, cfg: JobConfig, settings: dict | None = None) -> dict:
    mat = matdb.get(cfg.material_key)
    upto = [r for r in readings if r.t_s <= now_s + 1e-9]
    q = assess(upto, now_s, cfg.quality)
    good, bad = clean(upto, cfg.quality)
    filt = TemperatureFilter()
    T_disp = None
    for r in good:
        T_disp = filt.update(r.t_s, r.value_C)
    T_last = good[-1].value_C if good else None
    active_now = bool(upto and _active(upto[-1], cfg.mode))
    t = np.array([r.t_s for r in good])
    T = np.array([r.value_C for r in good])
    act = np.array([_active(r, cfg.mode) for r in good])

    if cfg.mode == stt.BENCH:
        target = cfg.demo_target_C
    else:
        target = cfg.limits.max_interpass_C
    f = fc.forecast(t, T, cfg.ambient_C, target, now_s, act, settings, sensor_valid=q.valid,
                    heating_trend_when_active=(cfg.mode == stt.BENCH))
    wait = f.time_to_target_s if (f.available and f.direction == "cooling") else None
    # why there is no wait estimate, in plain words: a trend fit while the temperature is flat or rising (e.g. the
    # overshoot just after the heater went off) is not a cooling estimate
    freason = (f.reason if (not f.available or f.direction == "cooling") else
               "the temperature is not falling yet (at or near its peak) — the estimate starts once it cools")

    if cfg.mode == stt.BENCH and cfg.heater_state == "unknown":
        status = stt.Status("INFO_ONLY", "INFORMATION ONLY", "info",
                            "Heater state unknown: the log has no heater_on column, so WeldSense cannot tell heating "
                            "from cooling. Add heater_on to the CSV, or confirm that the log contains only readings "
                            "taken after the heater was switched off.")
        if not q.valid or T_last is None:
            status = stt.bench_status(T_last, q.valid, q.problems, cfg.demo_target_C)
    elif cfg.mode == stt.BENCH:
        last_on = np.where(act)[0].max() if act.any() else -1
        post = T[last_on + 1:] if len(T) else T
        cooled = bool(cfg.demo_target_C is not None and len(post) and (post > cfg.demo_target_C).any())
        status = stt.bench_status(T_last, q.valid, q.problems, cfg.demo_target_C, wait, freason,
                                  heater_on=active_now, cooled_from_above=cooled)
    elif not q.valid or T_last is None:          # a bad sensor outranks everything, including ARC ON
        status = stt.welding_status(T_last, q.valid, q.problems, cfg.limits, mat.readiness_supported,
                                    mat.authoritative, wait, freason)
    elif active_now:
        status = stt.Status("ARC_ON", "ARC ON — WELDING", "info",
                            "Readings during the arc are not used for interpass decisions.")
    else:
        status = stt.welding_status(T_last, q.valid, q.problems, cfg.limits, mat.readiness_supported,
                                    mat.authoritative, wait, freason)
    if cfg.mode == stt.WELDING and cfg.data_kind == Kind.SIMULATED and status.code != "NO_GO_SENSOR":
        status.label = "SIMULATED · " + status.label
        status.reason += " — temperature data are SIMULATED, not measured."

    ein = en.EnergyInputs(cfg.U_V, cfg.I_A, cfg.arc_time_s, cfg.pass_length_mm, cfg.travel_speed_mm_s,
                          cfg.eta_thermal, cfg.eta_power_source, cfg.pulsed, meter_kWh=cfg.meter_kWh,
                          params_kind=Kind.ENTERED if cfg.inputs_confirmed else Kind.ASSUMED)
    energy = en.compute(ein) if cfg.mode == stt.WELDING else None
    Q = energy.values["heat_input"].value if (energy and energy.ok) else None
    t85 = _next_pass_t85(mat, Q, cfg, good, q.valid, active_now) if cfg.mode == stt.WELDING else None

    return {"now_s": now_s, "mode": cfg.mode, "material": mat, "quality": q, "rejected": bad,
            "T_last": T_last, "T_display": T_disp, "active_now": active_now, "forecast": f, "status": status,
            "energy": energy, "t85": t85, "cfg": cfg, "n_readings": len(upto)}


def pass_history(readings: list[Reading], cfg: JobConfig, settings: dict | None = None) -> list[dict]:
    """Welding mode, simulated/replayed data with arc_on flags: for every pass after the first, the measured
    temperature just before the arc started, the status at that moment, and — if the plate was above the
    max interpass limit when the previous arc stopped — WeldSense's wait estimate 20 s after arc-off versus
    the time the data actually took to reach the limit."""
    arcs, prev = [], False
    for i, r in enumerate(readings):
        a = bool(r.meta.get("arc_on"))
        if a and not prev:
            arcs.append([r.t_s, None])
        if not a and prev:
            arcs[-1][1] = r.t_s
        prev = a
    rows = []
    for k, (start, end) in enumerate(arcs, 1):
        before = [r for r in readings if r.t_s < start and r.value_C is not None and not r.meta.get("arc_on")]
        T_before = before[-1].value_C if before else None
        st = evaluate(readings, before[-1].t_s, cfg, settings)["status"] if before else None
        row = {"pass": k, "arc_start_s": start, "arc_end_s": end,
               "temp_before_pass_C": T_before, "status_before_pass": st.label if st else "—"}
        if k > 1 and cfg.limits.max_interpass_C is not None:
            prev_end = arcs[k - 2][1]
            seg = [r for r in readings if prev_end is not None and prev_end <= r.t_s < start and r.value_C is not None]
            if seg and seg[0].value_C > cfg.limits.max_interpass_C:
                at = prev_end + 20.0
                est = evaluate(readings, at, cfg, settings)["forecast"]
                reach = [r.t_s for r in seg if r.value_C <= cfg.limits.max_interpass_C]
                row["predicted_wait_at_arc_off+20s_s"] = est.time_to_target_s
                row["forecast_quality"] = est.quality
                row["actual_time_to_limit_s"] = (reach[0] - at) if reach else None
        rows.append(row)
    return rows
