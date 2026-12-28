"""Materials, sensors, forecast, status, t8/5 and energy."""
import json
import math
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from weldsense import energy as en  # noqa: E402
from weldsense import forecast as fc  # noqa: E402
from weldsense import matdb, physics as ph, sim  # noqa: E402
from weldsense import status as stt  # noqa: E402
from weldsense import t85 as t85m  # noqa: E402
from weldsense.materials import SS304 as SS304_STAGE1  # noqa: E402
from weldsense.provenance import Kind  # noqa: E402
from weldsense.sensing import (CsvReplaySource, Esp32SerialSource, QualitySettings, Reading,  # noqa: E402
                               TemperatureFilter, assess, check_reading)


# ------------------------------------------------------------------ materials
def test_database_loads_with_sources_and_status():
    mats = {m.key: m for m in matdb.all_materials()}
    assert set(mats) == {"S355", "AISI304", "AL6061T6"}
    assert mats["S355"].status == "literature_benchmarked" and mats["S355"].authoritative
    assert mats["AISI304"].readiness_supported and not mats["AISI304"].authoritative
    assert not mats["AL6061T6"].readiness_supported
    db = matdb.load_db()
    for m in mats.values():
        for prop in ("density", "conductivity", "specific_heat"):
            assert m.raw[prop]["source"] in db["sources"]


def test_diffusivity_formula_and_units():
    assert math.isclose(matdb.thermal_diffusivity(50.0, 8000.0, 500.0), 1.25e-5)
    al = matdb.get("AL6061T6")
    assert math.isclose(al.diffusivity(20), 167 / (2700 * 896), rel_tol=1e-12)
    with pytest.raises(ValueError):
        matdb.thermal_diffusivity(0, 1, 1)


def test_en1993_formulas_values_and_continuity():
    assert math.isclose(matdb.en1993_lambda(20), 54 - 0.666, rel_tol=1e-12)
    assert matdb.en1993_lambda(900) == 27.3
    assert abs(matdb.en1993_cp(20) - 439.8) < 0.1
    for T in (600.0, 735.0, 900.0):   # piecewise branches meet
        assert abs(matdb.en1993_cp(T - 1e-6) - matdb.en1993_cp(T + 1e-6)) / matdb.en1993_cp(T) < 0.01


def test_temperature_dependent_304_conductivity():
    m = matdb.get("AISI304")
    assert m.conductivity(100) == 16.2 and m.conductivity(500) == 21.5
    assert math.isclose(m.conductivity(300), (16.2 + 21.5) / 2)
    assert m.conductivity(50) == 16.2 and m.conductivity(900) == 21.5


# ------------------------------------------------------------------ sensors
def test_reading_checks():
    q = QualitySettings(min_C=-20, max_C=600, max_rate_C_per_s=50)
    prev = Reading(0.0, 100.0)
    assert check_reading(Reading(1.0, None), prev, q) == ["dropout"]
    assert "out_of_range" in check_reading(Reading(1.0, 900.0), prev, q)
    assert "impossible_jump" in check_reading(Reading(1.0, 200.0), prev, q)
    assert check_reading(Reading(1.0, 120.0), prev, q) == []


def test_stale_and_dropout_detection():
    q = QualitySettings(stale_after_s=5.0)
    rd = [Reading(float(i), 100.0 - i * 0.1) for i in range(10)]
    assert assess(rd, 9.5, q).valid
    stale = assess(rd, 20.0, q)
    assert not stale.valid and any("stale" in p for p in stale.problems)
    rd2 = rd + [Reading(10.0 + i, None) for i in range(8)]
    a = assess(rd2, 17.5, q)
    assert not a.valid


def test_filter_lag_on_ramp_and_step():
    f = TemperatureFilter(meas_sd=0.5, accel_sd=0.5)
    out = [f.update(t * 0.5, 300 - 2.0 * t * 0.5) for t in range(200)]          # -2 C/s ramp
    assert abs(out[-1] - (300 - 2.0 * 199 * 0.5)) < 0.5                         # no persistent lag
    g = TemperatureFilter(meas_sd=0.5, accel_sd=0.5)
    for t in range(20):
        g.update(t * 0.5, 100.0)
    vals = [g.update(10 + t * 0.5, 150.0) for t in range(40)]
    settle = next(i for i, v in enumerate(vals) if abs(v - 150) < 2.5) * 0.5
    assert settle <= 3.0                                                        # step followed within 3 s


def test_csv_replay_and_esp32_placeholder(tmp_path):
    p = tmp_path / "run.csv"
    p.write_text("time_s,temp_C,heater_on,fan_on\n0,30,1,0\n0.5,,1,0\n1.0,31.5,0,1\n", encoding="utf-8")
    rd = CsvReplaySource(p, Kind.MEASURED).readings()
    assert len(rd) == 3 and rd[1].value_C is None and rd[2].meta == {"heater_on": False, "fan_on": True}
    assert rd[0].kind == Kind.MEASURED
    assert "live" in Esp32SerialSource.name                     # live input lives in weldsense/serial_live.py


# ------------------------------------------------------------------ forecast
def _exp_data(T0=250.0, Ta=25.0, k=0.004, n=200, dt=0.5, noise=0.0, seed=0):
    rng = np.random.default_rng(seed)
    t = np.arange(n) * dt
    return t, Ta + (T0 - Ta) * np.exp(-k * t) + rng.normal(0, noise, n)


def test_forecast_recovers_exponential_cooling_time():
    t, T = _exp_data()
    f = fc.forecast(t, T, 25.0, 150.0, t[-1])
    exact = math.log((T[-1] - 25) / (150 - 25)) / 0.004
    assert f.available and f.direction == "cooling"
    assert abs(f.time_to_target_s - exact) / exact < 0.02
    assert abs(f.T_plus[10.0] - (25 + (T[-1] - 25) * math.exp(-0.04))) < 0.2


def test_forecast_on_simulated_bench_cooling():
    m = matdb.get("S355")
    rd, truth = sim.bench_run(m, record_s=2500, s=sim.SimSettings(seed=3))
    t = np.array([r.t_s for r in rd]); T = np.array([r.value_C for r in rd])
    act = np.array([r.meta["heater_on"] for r in rd])
    off = t[np.where(~act)[0][0]]
    now = off + 400
    k = t <= now
    f = fc.forecast(t[k], T[k], 28.0, 120.0, now, act[k])
    tr = truth[truth[:, 0] > now]
    actual = tr[tr[:, 1] <= 120.0][0, 0] - now
    assert f.quality in ("high", "medium")
    assert abs(f.time_to_target_s - actual) / actual < 0.10


def test_forecast_after_sudden_faster_cooling_waits_then_adapts():
    """A sudden change that makes cooling faster (here: a fan switched on by hand in the simulation). dev-3: while
    the fit window still shows the cooling speeding up, no time estimate is given (a quick refit on that part gave a
    wrong 15-min estimate on the real run of 16 Dec); once settled, the estimate is back within 10 %."""
    m = matdb.get("S355")
    rd0, _ = sim.bench_run(m, record_s=2500)
    off = next(r.t_s for r in rd0 if not r.meta["heater_on"])
    rd, truth = sim.bench_run(m, record_s=2500, fan_on_at_s=off + 90)
    t = np.array([r.t_s for r in rd]); T = np.array([r.value_C for r in rd])
    act = np.array([r.meta["heater_on"] for r in rd])
    k = t <= off + 150
    f = fc.forecast(t[k], T[k], 28.0, 120.0, off + 150, act[k])
    assert f.time_to_target_s is None and "not settled" in f.reason
    for d in (240, 300, 420):
        now = off + d
        k = t <= now
        f = fc.forecast(t[k], T[k], 28.0, 120.0, now, act[k])
        tr = truth[truth[:, 0] > now]
        actual = tr[tr[:, 1] <= 120.0][0, 0] - now
        assert abs(f.time_to_target_s - actual) / actual < 0.10


def test_forecast_unavailable_cases():
    t, T = _exp_data(n=3)
    assert not fc.forecast(t, T, 25.0, 150.0, t[-1]).available                    # too few readings
    t, T = _exp_data()
    assert not fc.forecast(t, T, 25.0, 150.0, t[-1], sensor_valid=False).available
    act = np.ones(len(t), bool)
    f = fc.forecast(t, T, 25.0, 150.0, t[-1], act)                                # heat source on
    assert not f.available and "heat source" in f.reason
    t2, T2 = _exp_data(T0=30.0)
    assert not fc.forecast(t2, T2, 25.0, 28.0, t2[-1]).available                  # too close to ambient


def test_forecast_target_below_ambient_has_no_time():
    t, T = _exp_data()
    f = fc.forecast(t, T, 25.0, 20.0, t[-1])
    assert f.available and f.time_to_target_s is None and "ambient" in f.reason


def test_heating_trend_is_labelled():
    t = np.arange(60) * 0.5
    T = 100 + 1.5 * t
    f = fc.forecast(t, T, 25.0, 200.0, t[-1])
    assert f.direction == "heating" and f.model == "linear trend"
    assert abs(f.time_to_target_s - (200 - T[-1]) / 1.5) < 0.5


def test_quality_grading_order():
    t, T = _exp_data(n=200, noise=0.3)
    hi = fc.forecast(t, T, 25.0, 200.0, t[-1])
    t2, T2 = _exp_data(n=14, noise=0.3)
    lo = fc.forecast(t2, T2, 25.0, 60.0, t2[-1])
    order = {"high": 3, "medium": 2, "low": 1}
    assert order[hi.quality] > order[lo.quality]


def test_settings_file_documents_criteria():
    s = fc.load_settings()
    assert s["frozen"] in (True, False) and "version" in s
    for lvl in ("high", "medium", "low"):
        assert "min_points" in s["quality"][lvl]


# ------------------------------------------------------------------ status rules
LIM = stt.Limits(50.0, 200.0)


@pytest.mark.parametrize("T,valid,lim,sup,auth,code", [
    (150, False, LIM, True, True, "NO_GO_SENSOR"),
    (150, True, stt.Limits(), True, True, "INFO_ONLY"),
    (150, True, LIM, False, False, "INFO_ONLY"),
    (30, True, LIM, True, True, "PREHEAT_REQUIRED"),
    (250, True, LIM, True, True, "WAIT"),
    (150, True, LIM, True, False, "ADVISORY_ONLY"),
    (150, True, LIM, True, True, "THERMAL_READY"),
    (250, False, LIM, True, True, "NO_GO_SENSOR"),          # sensor problem wins over everything
    (30, True, LIM, True, False, "PREHEAT_REQUIRED"),       # below preheat even for experimental material
])
def test_welding_status_rules(T, valid, lim, sup, auth, code):
    assert stt.welding_status(T, valid, [], lim, sup, auth).code == code


def test_example_limits_never_authorise():
    s = stt.welding_status(150, True, [], stt.Limits(20, 200, example=True), True, True)
    assert s.code == "THERMAL_READY" and s.label.startswith("DEMO") and s.demo and "not a welding" in s.reason


def test_wait_carries_time_and_preheat_says_waiting_does_not_help():
    w = stt.welding_status(260, True, [], LIM, True, True, wait_s=42.0)
    assert w.wait_s == 42.0 and "42 s" in w.reason
    p = stt.welding_status(10, True, [], LIM, True, True)
    assert "Waiting will not help" in p.reason


def test_bench_status_uses_demo_words_only():
    a = stt.bench_status(200, True, [], 150, 30.0)
    b = stt.bench_status(140, True, [], 150)
    assert a.code == "WAIT" and b.code == "DEMO_TARGET_REACHED"
    for s in (a, b):
        assert "THERMAL READY" not in s.label and "interpass" not in s.reason.lower().replace("not a welding interpass", "")


# ------------------------------------------------------------------ t8/5
def test_stage1_hand_calculation_still_reproduced():
    E = ph.heat_input(0.7, 12, 100, 0.0025)
    assert math.isclose(E, 336e3, rel_tol=1e-9)
    assert abs(ph.t85(E, 0.003, 20, SS304_STAGE1) - 42.6) < 0.1
    assert abs(ph.t85(E, 0.003, 150, SS304_STAGE1) - 91.6) < 0.1


def test_en1011_panel_matches_hand_formula():
    Q, d, T0 = 0.768, 6.0, 100.0
    thin = (4300 - 4.3 * T0) * 1e5 * Q ** 2 / d ** 2 * (1 / (500 - T0) ** 2 - 1 / (800 - T0) ** 2)
    thick = (6700 - 5 * T0) * Q * (1 / (500 - T0) - 1 / (800 - T0))
    r = t85m.estimate(matdb.get("S355"), Q, d, T0)
    assert r.applicable and math.isclose(r.t85_s, max(thin, thick), rel_tol=1e-12)
    assert r.branch.startswith("2-D") == (thin >= thick)


def test_t85_range_note_is_information_only_and_consistent():
    m = matdb.get("S355")
    r = t85m.estimate(m, 0.768, 6.0, 200.0, t85_range=(10, 25))
    assert "Above your entered range" in r.range_note and "Information only" in r.range_note
    T0x = t85m._T0_for(25.0, 0.768, 6.0, 1.0, 1.0)
    assert abs(ph.en1011_t85(0.768, 6.0, T0x) - 25.0) < 0.01


def test_t85_not_applicable_or_experimental():
    assert not t85m.estimate(matdb.get("AL6061T6"), 0.5, 6, 20).applicable
    r = t85m.estimate(matdb.get("AISI304"), 0.336, 3, 20)
    assert r.applicable and "experimental" in r.method.lower() and r.benchmark == {}
    assert not t85m.estimate(matdb.get("S355"), None, 6, 20).applicable


# ------------------------------------------------------------------ energy
def _ein(**kw):
    base = dict(U_V=24, I_A=200, arc_time_s=60, pass_length_mm=300, travel_speed_mm_s=5.0)
    base.update(kw)
    return en.EnergyInputs(**base)


def test_energy_chain_and_separate_efficiencies():
    r = en.compute(_ein(eta_thermal=0.8, eta_power_source=0.85))
    v = r.values
    assert r.ok and math.isclose(v["arc_energy"].value, 288.0)
    assert math.isclose(v["arc_energy_per_length"].value, 0.96)
    assert math.isclose(v["heat_input"].value, 0.768)
    assert math.isclose(v["grid_electricity"].value, 288.0 / 0.85 / 3600)
    r2 = en.compute(_ein(eta_thermal=0.6, eta_power_source=0.85))
    assert math.isclose(r2.values["grid_electricity"].value, v["grid_electricity"].value)   # thermal η not used
    r3 = en.compute(_ein(eta_thermal=0.8, eta_power_source=0.7))
    assert math.isclose(r3.values["heat_input"].value, v["heat_input"].value)               # PSU η not used


def test_energy_uses_configured_cea_factor():
    f = json.loads((ROOT / "config" / "emission_factor.json").read_text(encoding="utf-8"))
    r = en.compute(_ein())
    assert math.isclose(r.values["co2"].value, r.values["grid_electricity"].value * f["kg_per_kWh"])
    assert r.values["emission_factor"].kind == Kind.PUBLISHED
    r2 = en.compute(_ein(factor_kg_per_kWh=0.5))
    assert r2.values["emission_factor"].kind == Kind.ENTERED


def test_energy_consistency_check_blocks_inconsistent_inputs():
    r = en.compute(_ein(arc_time_s=90))       # 300 mm / 90 s = 3.3 mm/s vs 5.0 entered
    assert not r.ok and r.values == {} and "Inconsistent" in r.warnings[0]


def test_pulsed_and_meter_labels():
    r = en.compute(_ein(pulsed=True))
    assert any("Pulsed" in w for w in r.warnings) and "estimate" in r.values["arc_energy"].source
    m = en.compute(_ein(meter_kWh=0.11))
    assert m.values["grid_electricity"].kind == Kind.MEASURED and m.values["grid_electricity"].value == 0.11
