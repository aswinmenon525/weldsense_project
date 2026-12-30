"""The numbers quoted in the README must come out of the code and the recorded data."""
import json
import math
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import bench_protocol as bp  # noqa: E402
from weldsense import copilot as cp  # noqa: E402
from weldsense import energy as en  # noqa: E402
from weldsense import forecast as fc  # noqa: E402
from weldsense import matdb, t85 as t85m  # noqa: E402
from weldsense.provenance import Kind  # noqa: E402

LIVE = ROOT / "data" / "bench" / "live"


@pytest.fixture(scope="module")
def example_pass():
    return en.compute(en.EnergyInputs(U_V=24, I_A=200, arc_time_s=60, pass_length_mm=300, travel_speed_mm_s=5.0,
                                      eta_thermal=0.85, eta_power_source=0.85)).values


@pytest.mark.parametrize("plate_C, expected_s", [(20, 18.92), (150, 35.27), (250, 68.15)])
def test_t85_examples(plate_C, expected_s):
    r = t85m.estimate(matdb.get("S355"), 0.816, 6.0, plate_C, F2=0.9, F3=0.9)
    assert r.applicable and abs(r.t85_s - expected_s) < 0.005


def test_energy_example(example_pass):
    v = example_pass
    assert math.isclose(v["arc_energy_per_length"].value, 0.96)
    assert math.isclose(v["heat_input"].value, 0.816)
    assert math.isclose(v["arc_energy"].value / 3600, 0.080)
    assert abs(v["grid_electricity"].value - 0.0941) < 5e-5
    assert abs(v["co2"].value - 0.0635) < 5e-5


@pytest.mark.parametrize("name, predicted_s, actual_s, error_pct", [
    ("run_20261217_111145.csv", 2068.0, 1897.0, 9.0),
    ("run_20261218_162238.csv", 2419.3, 2439.5, -0.8)])
def test_bench_checkpoints(name, predicted_s, actual_s, error_pct):
    st = fc.load_settings()
    r = bp.evaluate_run_primary(LIVE / name, 26.0, 70.0, st, Kind.MEASURED)
    assert abs(r["predicted_s"] - predicted_s) < 1 and abs(r["actual_s"] - actual_s) < 1
    assert abs(r["error_pct"] - error_pct) < 0.1
    assert r["quality"].lower() == "low"                          # the README must keep saying LOW
    assert not st["frozen"] and st["version"] == "dev-3"          # and "not frozen"


def test_saved_bench_summary_matches_the_readme():
    s = json.loads((ROOT / "results" / "bench_runs_summary.json").read_text(encoding="utf-8"))
    got = [(round(r["repeated_updates_not_independent"]["weldsense"]["mean_abs_error_s"]),
            round(r["repeated_updates_not_independent"]["straight_line_baseline"]["mean_abs_error_s"]))
           for r in s["runs"].values()]
    assert got == [(66, 189), (87, 309)]


def test_sensor_chip_name_is_not_read_as_a_number():
    facts = {"note": "no quantities"}
    assert cp.check_reply("The MAX 6675 module reads the thermocouple.", facts) == []
    assert cp.check_reply("The MAX6675 reads the thermocouple.", facts) == []
