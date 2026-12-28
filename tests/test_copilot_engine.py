"""Copilot (number check, fallbacks, Gemini mocked), engine end-to-end, literature data, bench protocol."""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from weldsense import copilot as cp  # noqa: E402
from weldsense import engine, matdb, sim  # noqa: E402
from weldsense import gemini as gm  # noqa: E402
from weldsense import status as stt  # noqa: E402
from weldsense.provenance import Kind  # noqa: E402
from weldsense.literature import measured_t85  # noqa: E402

FAKE_KEY = "AIzaFAKE-test-key-0000"


@pytest.fixture(scope="module")
def weld():
    m = matdb.get("S355")
    rd, truth, plan = sim.weld_job(m, passes=6)
    cfg = engine.JobConfig(limits=stt.Limits(20, 200, example=True),
                           measurement_location="SIMULATED lumped plate (no physical location)")
    state = engine.evaluate(rd, plan[4].arc_end_s + 25, cfg)
    return rd, plan, cfg, state, cp.build_facts(state, engine.pass_history(rd, cfg))


@pytest.fixture(scope="module")
def bench():
    m = matdb.get("S355")
    rd, _ = sim.bench_run(m, record_s=2000)
    off = next(r.t_s for r in rd if not r.meta["heater_on"])
    cfg = engine.JobConfig(mode=stt.BENCH, demo_target_C=150.0)
    state = engine.evaluate(rd, off + 120, cfg)
    return state, cp.build_facts(state)


class Resp:
    def __init__(self, code, payload):
        self.status_code, self._p = code, payload

    def json(self):
        if isinstance(self._p, Exception):
            raise self._p
        return self._p


def gemini_reply(text):
    return lambda *a, **k: Resp(200, {"candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}]})


NO_LIST = lambda *a, **k: Resp(200, {"models": []})  # noqa: E731


# ------------------------------------------------------------------ semantic number check
@pytest.mark.parametrize("reply", ["Set current to 12 A.", "Set gas flow to 100 L/min.", "Set current to 3.",
                                   "Reduce current to 180 A to cool faster.", "Increase the voltage to 30 V.",
                                   "The plate is at 999 °C.", "Wait 7 minutes."])
def test_number_check_rejects_cross_parameter_and_invented_values(weld, reply):
    assert cp.check_reply(reply, weld[4])


def test_number_check_accepts_correct_facts(weld):
    _, _, _, state, facts = weld
    T, w = state["T_last"], state["status"].wait_s
    ok = [f"The plate is at {T:.0f} °C; wait about {w:.0f} s before the next pass.",
          "Keep the current at 200 A as entered.", "t8/5 is the cooling time from 800 °C to 500 °C.",
          "The heat input is 0.816 kJ/mm.", "Pass 3 started below the limit."]
    for r in ok:
        assert cp.check_reply(r, facts) == [], r


def test_temperature_cannot_be_borrowed_from_time(weld):
    facts = weld[4]
    w = facts["recommendation"]["estimated_wait"]["value"]
    assert cp.check_reply(f"The plate is at {w:.0f} °C.", facts)   # a wait time used as a temperature


# ------------------------------------------------------------------ answering paths
def test_no_key_gives_labelled_predefined_answer(weld):
    a = cp.answer(weld[4], "engineer", "How long until the next pass?", api_key=None)
    assert a["source"] == "predefined" and a["label"].startswith("Predefined") and "WAIT" in a["text"]


def test_gemini_success_is_labelled(weld):
    _, _, _, state, facts = weld
    text = f"The plate is at {state['T_last']:.0f} °C, above the example limit of 200 °C, so wait."
    a = cp.answer(facts, "welder", "Can I start?", api_key=FAKE_KEY, post=gemini_reply(text), get=NO_LIST,
                  model="gemini-test")
    assert a["source"] == "gemini" and a["label"].startswith("Gemini") and a["text"] == text


def test_gemini_invented_setting_is_rejected(weld):
    a = cp.answer(weld[4], "welder", "What should I do?", api_key=FAKE_KEY,
                  post=gemini_reply("Set current to 12 A and gas to 12 L/min."), get=NO_LIST, model="gemini-test")
    assert a["source"] == "predefined" and "rejected" in a["note"]


def test_invalid_key_network_error_malformed_and_empty(weld):
    facts = weld[4]
    bad_key = lambda *a, **k: Resp(400, {"error": {"message": "API key not valid. Please pass a valid API key."}})  # noqa
    a = cp.answer(facts, "engineer", "status?", api_key=FAKE_KEY, post=bad_key, get=NO_LIST, model="gemini-test")
    assert a["source"] == "predefined" and FAKE_KEY not in a["note"] and "400" in a["note"]

    def offline(*a, **k):
        raise type("ConnectionError", (Exception,), {})("no route")
    b = cp.answer(facts, "engineer", "status?", api_key=FAKE_KEY, post=offline, get=NO_LIST, model="gemini-test")
    assert b["source"] == "predefined" and FAKE_KEY not in b["note"]
    c = cp.answer(facts, "engineer", "status?", api_key=FAKE_KEY, post=lambda *a, **k: Resp(200, ValueError("bad json")),
                  get=NO_LIST, model="gemini-test")
    assert c["source"] == "predefined"
    d = cp.answer(facts, "engineer", "status?", api_key=FAKE_KEY, post=gemini_reply("   "), get=NO_LIST,
                  model="gemini-test")
    assert d["source"] == "predefined"


def test_key_is_sent_in_header_not_url(weld):
    seen = {}

    def post(url, json=None, timeout=None, headers=None):
        seen["url"], seen["headers"] = url, headers
        return gemini_reply("Status is shown on the dashboard.")()
    cp.answer(weld[4], "engineer", "status?", api_key=FAKE_KEY, post=post, get=NO_LIST, model="gemini-test")
    assert FAKE_KEY not in seen["url"] and seen["headers"]["x-goog-api-key"] == FAKE_KEY


def test_key_from_env_and_dotenv(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMINI_API_KEY", "from-env")
    assert gm.get_api_key({}) == "from-env"
    monkeypatch.delenv("GEMINI_API_KEY")
    pytest.importorskip("dotenv", reason="python-dotenv not installed (optional: only needed for .env files)")
    env = tmp_path / ".env"
    env.write_text("GEMINI_API_KEY=from-dotenv\n", encoding="utf-8")
    monkeypatch.setattr(gm, "ROOT", tmp_path)
    assert gm.get_api_key({}) == "from-dotenv"
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)


def test_secrets_not_in_repo_files():
    gi = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".env" in gi and ".streamlit/secrets.toml" in gi
    assert "GEMINI_API_KEY=" in (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "AIza" not in (ROOT / ".env.example").read_text(encoding="utf-8")


# ------------------------------------------------------------------ context-aware facts
def test_facts_carry_provenance_and_engine_decision(weld):
    facts = weld[4]
    assert facts["plate_temperature_at_measurement_point"]["kind"] == "SIMULATED"
    assert facts["recommendation"]["decided_by"].startswith("WeldSense thermal engine")
    assert facts["wps_limits"]["example_limits_not_a_wps"] is True
    assert facts["welding_parameters"]["thermal_efficiency"]["kind"] == "ASSUMED"
    assert facts["t85_next_pass"]["information_only"] is True
    assert "HAZ" in facts["limitations"]


def test_bench_facts_never_mention_interpass_or_t85(bench):
    state, facts = bench
    assert "block_temperature" in facts and "wps_limits" not in facts and "t85_next_pass" not in facts
    a = cp.predefined_answer(facts, "engineer", "What is t8/5 here?")
    assert "does not apply" in a
    assert "THERMAL READY" not in state["status"].label


def test_hindi_and_material_answers(weld):
    facts = weld[4]
    hi = cp.predefined_answer(facts, "welder", "कब शुरू करें", "hi")
    assert "रुकें" in hi and "WPS" in hi
    al = cp.predefined_answer(facts, "engineer", "Why does aluminium behave differently from S355?")
    assert "6061-T6" in al and "diffusivity" in al


# ------------------------------------------------------------------ engine
def test_engine_arc_on_and_sensor_fault(weld):
    rd, plan, cfg, _, _ = weld
    during = engine.evaluate(rd, plan[1].arc_start_s + 10, cfg)
    assert during["status"].code == "ARC_ON"
    m = matdb.get("S355")
    rd2, _, plan2 = sim.weld_job(m, passes=4, fault_from_s=400)
    s = engine.evaluate(rd2, 420, cfg)
    assert s["status"].code == "NO_GO_SENSOR" and not s["forecast"].available


def test_pass_history_compares_prediction_with_data(weld):
    rd, plan, cfg, _, _ = weld
    hist = engine.pass_history(rd, cfg)
    assert len(hist) == 6 and hist[0]["status_before_pass"].startswith("SIMULATED · DEMO")
    compared = [h for h in hist if h.get("actual_time_to_limit_s") is not None and
                h.get("predicted_wait_at_arc_off+20s_s") is not None and h["actual_time_to_limit_s"] > 0]
    assert compared
    for h in compared:
        assert abs(h["predicted_wait_at_arc_off+20s_s"] - h["actual_time_to_limit_s"]) < \
            0.3 * h["actual_time_to_limit_s"] + 5


# ------------------------------------------------------------------ literature data integrity
def test_literature_values_match_the_papers():
    b = pd.read_csv(ROOT / "data/literature/braetz2023_t85.csv")
    assert len(b) == 17
    assert b.t85_measured_s.tolist() == [5.7, 5.2, 7.7, 11.7, 13.0, 4.3, 5.2, 7.3, 8.6, 6.6, 5.4, 8.3, 9.9, 5.4, 5.1,
                                         7.8, 8.7]                                   # Brätz 2023 Table 3
    r = pd.read_csv(ROOT / "data/literature/ren2026_fillpass.csv")
    assert r.cr85_measured_C_s.tolist() == [68, 99, 160] and r.cr85_sd_C_s.tolist() == [6, 10, 24]   # Sect. 4.1
    u = pd.read_csv(ROOT / "data/literature/rogalski2023_underwater.csv")
    for indiv, mean in zip(u.t85_individual_s, u.t85_mean_s):                       # Table 6 means
        assert abs(np.mean([float(x) for x in indiv.split(";")]) - mean) < 0.011
    d = measured_t85()
    assert not d[d.source == "Rogalski 2023"].in_domain.any()
    assert d[d.source == "Ren 2026"].value_type.str.startswith("DERIVED").all()


def test_literature_sensitivity_reports_all_four_combinations_and_stays_provisional():
    import validate_literature as vl
    res = vl.run()
    combos = res["sensitivity"]["combinations"]
    assert len(combos) == 4
    assert {(c["eta"], c["F2_F3"]) for c in combos.values()} == {(0.8, 1.0), (0.8, 0.9), (0.85, 1.0), (0.85, 0.9)}
    for c in combos.values():
        assert set(c["per_paper"]) == {"Brätz 2023", "Ren 2026"}          # underwater never pooled
        assert c["per_paper"]["Ren 2026"]["is_applicable_configuration"] == "pending verification"
    # previously reported figure is reproduced by the eta 0.80 / bead-on-plate combination
    assert abs(combos["eta=0.80, F=1.0 (bead on plate)"]["per_paper"]["Brätz 2023"]["MAPE_pct"] - 12.35) < 0.05
    assert res["conventions"]["thermal_efficiency_MAG"]["primary"] == 0.85         # EN 1011-2 Annex D (MAG 135)
    assert res["primary"]["Brätz 2023"]["eta"] == 0.85 and res["primary"]["Brätz 2023"]["F2_F3"] == 0.9
    assert res["primary"]["Ren 2026"]["available"] is False                        # configuration pending
    assert "PROVISIONAL" in res["primary"]["Brätz 2023"]["status"]
    rng = res["sensitivity"]["per_paper_MAPE_range_pct"]["Brätz 2023"]
    assert rng["min"] < rng["max"] and "PROVISIONAL" in rng["status"]
    assert res["rogalski_underwater_separate"]["configuration"].startswith("bead on plate")


# ------------------------------------------------------------------ bench protocol
def _bench_setup(tmp_path, monkeypatch):
    import bench_protocol as bp
    from weldsense import forecast as fc
    settings = tmp_path / "forecast_settings.json"
    settings.write_text((ROOT / "config" / "forecast_settings.json").read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(fc, "SETTINGS_PATH", settings)
    m = matdb.get("S355")

    def make(folder, seeds, kind, extra=None):
        folder.mkdir(parents=True)
        man = []
        for s in seeds:
            rd, _ = sim.bench_run(m, record_s=2000, s=sim.SimSettings(seed=s))
            f = folder / f"r{s}.csv"
            f.write_text("time_s,temp_C,heater_on,fan_on\n" + "".join(
                f"{r.t_s},{r.value_C},{int(r.meta['heater_on'])},0\n" for r in rd), encoding="utf-8")
            man.append({"file": f.name, "ambient_C": 28.0, "target_C": 150, "kind": kind, **(extra or {})})
        (folder / "runs.json").write_text(json.dumps(man), encoding="utf-8")
    return bp, settings, make


def test_bench_validation_refuses_simulated_runs(tmp_path, monkeypatch):
    bp, settings, make = _bench_setup(tmp_path, monkeypatch)
    dev, val = tmp_path / "dev", tmp_path / "val"
    make(dev, [1, 2], "SIMULATED")
    make(val, [7], "SIMULATED", {"recorded_on": "2026-12-10", "sensor": "x"})
    with pytest.raises(SystemExit, match="not frozen"):
        bp.cmd_validate(val)
    bp.cmd_freeze(dev)
    st = json.loads(settings.read_text())
    assert st["frozen"] is True and len(st["dev_file_sha256"]) == 2 and st["code_version"]["code_sha256"]
    with pytest.raises(SystemExit, match="MEASURED runs only"):
        bp.cmd_validate(val)
    monkeypatch.setattr(bp, "ROOT", tmp_path)
    (tmp_path / "results").mkdir()
    with pytest.raises(SystemExit):
        bp.cmd_validate(val)
    assert not (tmp_path / "results" / "bench_validation_val.json").exists()   # no report from simulated data
    # the shipped SIMULATED example validation set is refused too
    with pytest.raises(SystemExit, match="MEASURED runs only|example_SIMULATED"):
        bp.cmd_validate(ROOT / "data" / "bench" / "example_SIMULATED" / "validation")


def test_bench_validation_gate_rules(tmp_path, monkeypatch):
    """Gate mechanics. The CSVs are generated by the simulator but DECLARED as measured, only to exercise the gate:
    this test checks refusals and bookkeeping, it is NOT a physical validation."""
    import shutil
    bp, settings, make = _bench_setup(tmp_path, monkeypatch)
    meas = {"recorded_on": "2026-12-10", "sensor": "test fixture"}
    dev, val = tmp_path / "dev", tmp_path / "val"
    make(dev, [1, 2], "MEASURED", meas)
    make(val, [7], "MEASURED", meas)
    bp.cmd_freeze(dev)
    with pytest.raises(SystemExit, match="used for development"):
        bp.cmd_validate(dev)
    # a renamed copy of a development file is caught by its content hash
    cp_ = tmp_path / "copied"
    cp_.mkdir()
    shutil.copy(dev / "r1.csv", cp_ / "fresh_run.csv")
    (cp_ / "runs.json").write_text(json.dumps([{"file": "fresh_run.csv", "ambient_C": 28.0, "target_C": 150,
                                                "kind": "MEASURED", **meas}]))
    with pytest.raises(SystemExit, match="same content as development"):
        bp.cmd_validate(cp_)
    # missing recording metadata
    nometa = tmp_path / "nometa"
    make(nometa, [9], "MEASURED")
    with pytest.raises(SystemExit, match="lacks recorded_on"):
        bp.cmd_validate(nometa)
    monkeypatch.setattr(bp, "ROOT", tmp_path)
    (tmp_path / "results").mkdir()
    bp.cmd_validate(val)
    out = json.loads((tmp_path / "results" / "bench_validation_val.json").read_text())
    assert out["data_kind"] == "MEASURED"
    pr = out["primary_run_level"]
    assert pr["runs_total"] == 1 and pr["runs_predicted"] + pr["runs_unavailable"] + pr["runs_excluded"] == 1
    assert len(out["primary_per_run"]) == 1                       # one primary number per run
    assert out["primary_per_run"][0]["prediction_rule"] == "first available at or after peak + 300 s"
    assert out["secondary_checkpoints_not_independent"]["all"]["n_predictions"] > 0
    assert out["code_version"]["code_sha256"] and out["validation_file_sha256"]
    st = json.loads(settings.read_text())
    st["window_s"] = 999
    settings.write_text(json.dumps(st))
    with pytest.raises(SystemExit, match="changed after freezing"):
        bp.cmd_validate(val)


# ------------------------------------------------------------------ audit fixes (t8/5 conventions & timing, WPS, energy)
def test_joint_factors_follow_table_d1_and_default_is_butt_between_runs():
    from weldsense import t85 as t85m
    conv = t85m.conventions()
    assert conv["default_joint_type"] == "butt_between_runs"
    assert t85m.joint_factors("butt_between_runs")[:2] == (0.9, 0.9)
    assert t85m.joint_factors("bead_on_plate")[:2] == (1.0, 1.0)
    with pytest.raises(ValueError):
        t85m.joint_factors("fillet_corner_single")          # Table D.1: F2 0.9 to 0.67 — must be entered
    assert t85m.joint_factors("fillet_corner_single", 0.8)[:2] == (0.8, 0.67)
    with pytest.raises(ValueError):
        t85m.joint_factors("fillet_T_single")              # Table D.1 gives a range: F2 must be entered
    with pytest.raises(ValueError):
        t85m.joint_factors("fillet_T_single", 0.8)         # outside 0.45–0.67
    assert t85m.joint_factors("fillet_T_single", 0.5)[:2] == (0.5, 0.67)
    assert engine.JobConfig().joint_type == "butt_between_runs"
    assert conv["thermal_efficiency_MAG"]["default"] == 0.85 and engine.JobConfig().eta_thermal == 0.85


def test_t85_uses_prepass_reading_and_is_unavailable_during_arc_or_without_location(weld):
    rd, plan, cfg, _, _ = weld
    during = engine.evaluate(rd, (plan[4].arc_start_s + plan[4].arc_end_s) / 2, cfg)
    assert during["active_now"] and not during["t85"].applicable and "arc is ON" in during["t85"].reason
    now = plan[4].arc_end_s + 25
    after = engine.evaluate(rd, now, cfg)
    t = after["t85"]
    assert t.applicable and not t.experimental
    off = [r for r in rd if r.t_s <= now and r.value_C is not None and not r.meta.get("arc_on")]
    assert t.inputs["initial plate temperature T0 (°C)"] == off[-1].value_C
    assert t.inputs["F2 (2-D shape factor)"] == 0.9 and "Initial temperature" in t.assumptions[0]
    from dataclasses import replace
    noloc = engine.evaluate(rd, now, replace(cfg, measurement_location="  "))
    assert not noloc["t85"].applicable and "measurement location" in noloc["t85"].reason


def test_t85_is_s355_only_and_304_is_experimental_modelling(weld):
    rd, plan, cfg, _, _ = weld
    from dataclasses import replace
    st = engine.evaluate(rd, plan[4].arc_end_s + 25, replace(cfg, material_key="AISI304"))
    assert st["t85"].experimental and "not a t8/5 result" in st["t85"].method
    facts = cp.build_facts(st)
    assert "unavailable" in facts["t85_next_pass"] and "S355 only" in facts["t85_next_pass"]["unavailable"]


def test_invalid_wps_range_is_rejected():
    lim = stt.Limits(min_preheat_C=150, max_interpass_C=100)
    assert "Invalid WPS range" in lim.problem()
    s = stt.welding_status(120.0, True, [], lim, True, True)
    assert s.code == "INFO_ONLY" and "Invalid WPS range" in s.reason
    assert stt.Limits(100, 150).problem() == ""


def test_meter_reading_does_not_change_welding_parameter_provenance():
    from weldsense import energy as en
    base = dict(U_V=24, I_A=200, arc_time_s=60, pass_length_mm=300, travel_speed_mm_s=5)
    r = en.compute(en.EnergyInputs(**base, meter_kWh=0.5))
    assert r.ok and r.values["grid_electricity"].kind == Kind.MEASURED
    assert "entered" in r.values["arc_energy"].source.lower() and "measured" not in r.values["arc_energy"].source.lower()
    assert abs(r.values["co2"].value - 0.5 * r.values["emission_factor"].value) < 1e-9
    assert not en.compute(en.EnergyInputs(**base, meter_kWh=-1)).ok


def test_preset_inputs_are_not_labelled_entered(weld):
    rd, plan, cfg, state, facts = weld
    assert cfg.inputs_confirmed is False
    assert facts["welding_parameters"]["current"]["kind"] == "ASSUMED"
    assert facts["ambient"]["kind"] == "ASSUMED"
    assert "PRESET" in state["energy"].values["arc_energy"].source
    from dataclasses import replace
    st2 = engine.evaluate(rd, plan[4].arc_end_s + 25, replace(cfg, inputs_confirmed=True, ambient_confirmed=True))
    f2 = cp.build_facts(st2)
    assert f2["welding_parameters"]["current"]["kind"] == "ENTERED"
    assert "entered" in st2["energy"].values["arc_energy"].source


def test_larger_of_two_equals_transition_thickness_rule():
    """Annex D selection check (docs/EN1011_heat_flow_selection.md): with F2 = F3 the 'larger of the two equations'
    rule and the 'd < d_t -> 2-D' rule pick the same branch; with F2 != F3 they can differ near d_t."""
    from weldsense import physics as ph
    def disagreements(F2, F3):
        n = 0
        for Q in np.linspace(0.3, 3.0, 10):
            for T0 in np.linspace(0, 300, 7):
                d_t = ph.en1011_transition_thickness(Q, T0)
                assert abs(ph.en1011_t85_thin(Q, d_t, T0, 1.0) - ph.en1011_t85_thick(Q, T0, 1.0)) < 1e-9 * \
                    ph.en1011_t85_thick(Q, T0, 1.0)                     # d_t is where the two equations meet
                for d in np.linspace(2, 80, 79):
                    by_max = ph.en1011_t85_thin(Q, d, T0, F2) >= ph.en1011_t85_thick(Q, T0, F3)
                    n += by_max != (d <= d_t)
        return n
    assert disagreements(0.9, 0.9) == 0          # default S355 butt weld, runs between runs
    assert disagreements(1.0, 1.0) == 0          # bead on plate
    assert disagreements(0.9, 0.67) > 0          # corner fillet with F2 != F3: documented difference


def test_bench_heating_is_never_target_reached():
    m = matdb.get("S355")
    rd, _ = sim.bench_run(m, record_s=2000)
    cfg = engine.JobConfig(mode=stt.BENCH, demo_target_C=150.0)
    on = [r for r in rd if r.meta["heater_on"]]
    early = engine.evaluate(rd, on[5].t_s, cfg)                    # heater ON, block still cold
    assert early["T_last"] < 150 and early["status"].code == "HEATING"
    mid = engine.evaluate(rd, on[-1].t_s, cfg)                     # heater ON, above target
    assert mid["status"].code == "HEATING"
    cold = [r for r in rd if not r.meta["heater_on"] and r.value_C is not None and r.value_C <= 150]
    late = engine.evaluate(rd, cold[0].t_s, cfg)                   # heater OFF, cooled to target
    assert late["status"].code == "DEMO_TARGET_REACHED"
    # a log that never went above the target after the heater was switched off
    st_ = stt.bench_status(100.0, True, [], 150.0, heater_on=False, cooled_from_above=False)
    assert st_.code == "NOT_YET"


def test_bad_sensor_outranks_arc_on(weld):
    rd, plan, cfg, _, _ = weld
    from weldsense.sensing import Reading
    t_mid = (plan[4].arc_start_s + plan[4].arc_end_s) / 2
    broken = [r for r in rd if r.t_s < t_mid - 30] + [
        Reading(t, None, "TC1", "C", r0.kind, {"arc_on": True}) for t, r0 in
        zip(np.arange(t_mid - 30, t_mid, 0.5), [rd[0]] * 60)]
    st_ = engine.evaluate(broken, t_mid, cfg)["status"]
    assert st_.code == "NO_GO_SENSOR"
    ok = engine.evaluate(rd, t_mid, cfg)["status"]
    assert ok.code == "ARC_ON"


def test_csv_without_arc_on_gives_no_t85_unless_prepass_confirmed(tmp_path, weld):
    rd, plan, cfg, _, _ = weld
    from dataclasses import replace
    from weldsense.sensing import CsvReplaySource
    f = tmp_path / "log.csv"
    f.write_text("time_s,temp_C\n" + "".join(f"{r.t_s},{r.value_C}\n" for r in rd if r.value_C is not None),
                 encoding="utf-8")
    src = CsvReplaySource(f, Kind.MEASURED)
    assert "arc_on" not in src.columns()
    now = (plan[4].arc_start_s + plan[4].arc_end_s) / 2              # actually mid-arc, but the log cannot tell
    unknown = engine.evaluate(src.readings(), now, replace(cfg, arc_state="unknown"))
    assert not unknown["t85"].applicable and "arc_on" in unknown["t85"].reason
    confirmed = engine.evaluate(src.readings(), now, replace(cfg, arc_state="prepass_only"))
    assert confirmed["t85"].applicable


def test_copilot_labels_example_limits_and_default_target_assumed_and_cites_materials(weld, bench):
    facts = weld[4]
    assert facts["wps_limits"]["max_interpass"]["kind"] == "ASSUMED"           # example limits
    assert facts["material"]["density"]["source"].startswith("[EN1993-1-2]")
    assert facts["material"]["specific_heat_at_20C"]["source"].startswith("[EN1993-1-2]")
    for m in facts["material_comparison_at_20C"]:
        assert m["density"]["source"] and m["specific_heat"]["source"]
    bfacts = bench[1]
    assert bfacts["demo_target"]["kind"] == "ASSUMED"
    rd, plan, cfg, state, _ = weld
    from dataclasses import replace
    wps = cp.build_facts(engine.evaluate(rd, plan[4].arc_end_s + 25,
                                         replace(cfg, limits=stt.Limits(20, 200, example=False, source="WPS-1"))))
    assert wps["wps_limits"]["max_interpass"]["kind"] == "ENTERED"


def test_simulated_welding_status_is_labelled_simulated_even_with_real_wps(weld):
    rd, plan, cfg, _, _ = weld
    from dataclasses import replace
    real = replace(cfg, limits=stt.Limits(20, 400, example=False, source="WPS-017"))
    s = engine.evaluate(rd, plan[4].arc_end_s + 25, real)["status"]
    assert s.code == "THERMAL_READY" and s.label == "SIMULATED · THERMAL READY" and "SIMULATED" in s.reason
    measured = engine.evaluate(rd, plan[4].arc_end_s + 25, replace(real, data_kind=Kind.MEASURED))["status"]
    assert measured.label == "THERMAL READY"


def test_bench_log_without_heater_state_gives_no_wait_or_reached():
    from dataclasses import replace
    from weldsense.sensing import Reading
    m = matdb.get("S355")
    rd, _ = sim.bench_run(m, record_s=2000)
    nometa = [Reading(r.t_s, r.value_C, r.sensor_id, r.unit, r.kind, {}) for r in rd]
    cfg = engine.JobConfig(mode=stt.BENCH, demo_target_C=150.0, heater_state="unknown")
    on = [r for r in rd if r.meta["heater_on"]]
    for t in (on[5].t_s, on[-1].t_s, rd[-1].t_s):
        assert engine.evaluate(nometa, t, cfg)["status"].code == "INFO_ONLY"
    off = [Reading(r.t_s, r.value_C, r.sensor_id, r.unit, r.kind, {}) for r in rd if not r.meta["heater_on"]]
    cold = [r for r in off if r.value_C is not None and r.value_C <= 150]
    ok = engine.evaluate(off, cold[0].t_s, replace(cfg, heater_state="cooling_only"))["status"]
    assert ok.code == "DEMO_TARGET_REACHED"


def test_bench_validation_requires_recorded_heater_off(tmp_path, monkeypatch):
    bp, settings, make = _bench_setup(tmp_path, monkeypatch)
    meas = {"recorded_on": "2026-12-10", "sensor": "test fixture"}
    dev = tmp_path / "dev"
    make(dev, [1, 2], "MEASURED", meas)
    bp.cmd_freeze(dev)
    m = matdb.get("S355")
    rd, _ = sim.bench_run(m, record_s=2000, s=sim.SimSettings(seed=11))
    off_t = next(r.t_s for r in rd if not r.meta["heater_on"])
    nh = tmp_path / "noheater"
    nh.mkdir()
    (nh / "r.csv").write_text("time_s,temp_C\n" + "".join(f"{r.t_s},{r.value_C}\n" for r in rd), encoding="utf-8")
    (nh / "runs.json").write_text(json.dumps([{"file": "r.csv", "ambient_C": 28.0, "target_C": 150,
                                               "kind": "MEASURED", **meas}]))
    with pytest.raises(SystemExit, match="heater-off time must be recorded"):
        bp.cmd_validate(nh)
    (nh / "runs.json").write_text(json.dumps([{"file": "r.csv", "ambient_C": 28.0, "target_C": 150,
                                               "kind": "MEASURED", "heater_off_s": off_t, **meas}]))
    monkeypatch.setattr(bp, "ROOT", tmp_path)
    (tmp_path / "results").mkdir()
    bp.cmd_validate(nh)                                         # recorded heater-off timestamp is accepted
    assert (tmp_path / "results" / "bench_validation_noheater.json").exists()


# ------------------------------------------------------------------ strict heater_on parsing (final round)
def _bench_csv(path, rows, header="time_s,temp_C,heater_on"):
    path.write_text(header + "\n" + "".join(",".join(str(x) for x in r) + "\n" for r in rows), encoding="utf-8")
    return path


def test_heater_on_is_parsed_strictly(tmp_path):
    from weldsense.sensing import CsvReplaySource, heater_column_status, parse_state
    assert [parse_state(x) for x in ("1", "0", "TRUE", "false", " on ", "No")] == [True, False, True, False, True, False]
    assert [parse_state(x) for x in ("", "  ", "2", "maybe", "-", None)] == [None] * 6     # unknown, never False
    rd = sim.bench_run(matdb.get("S355"), record_s=1500)[0]
    good = [(r.t_s, r.value_C, int(r.meta["heater_on"])) for r in rd if r.value_C is not None]
    cases = {
        "valid": good,
        "blank": [(t, T, "") for t, T, _ in good],
        "malformed": [(t, T, "yes?" if i % 7 == 0 else h) for i, (t, T, h) in enumerate(good)],
        "incomplete": [(t, T, "" if i > len(good) // 2 else h) for i, (t, T, h) in enumerate(good)],
        "never_off": [(t, T, 1) for t, T, _ in good],
    }
    expect = {"valid": "valid", "blank": "invalid", "malformed": "invalid", "incomplete": "invalid",
              "never_off": "no_transition"}
    for name, rows in cases.items():
        src = CsvReplaySource(_bench_csv(tmp_path / f"{name}.csv", rows))
        assert heater_column_status(src.readings())[0] == expect[name], name
    assert heater_column_status(CsvReplaySource(_bench_csv(tmp_path / "none.csv", [(t, T) for t, T, _ in good],
                                                           "time_s,temp_C")).readings())[0] == "missing"
    blank = CsvReplaySource(tmp_path / "blank.csv").readings()
    assert all(r.meta["heater_on"] is None for r in blank)                                # not False


def test_validation_refuses_blank_malformed_incomplete_heater_data(tmp_path, monkeypatch):
    bp, settings, make = _bench_setup(tmp_path, monkeypatch)
    meas = {"recorded_on": "2026-12-10", "sensor": "test fixture"}
    make(tmp_path / "dev", [1, 2], "MEASURED", meas)
    bp.cmd_freeze(tmp_path / "dev")
    rd = sim.bench_run(matdb.get("S355"), record_s=2000, s=sim.SimSettings(seed=21))[0]
    good = [(r.t_s, r.value_C, int(r.meta["heater_on"])) for r in rd if r.value_C is not None]
    off_t = next(t for t, _, h in good if h == 0 and t > good[0][0] + 5)
    variants = {
        "blank": [(t, T, "") for t, T, _ in good],
        "malformed": [(t, T, "x" if i % 5 == 0 else h) for i, (t, T, h) in enumerate(good)],
        "incomplete": [(t, T, "" if i > len(good) // 2 else h) for i, (t, T, h) in enumerate(good)],
    }
    for name, rows in variants.items():
        folder = tmp_path / name
        folder.mkdir()
        _bench_csv(folder / "r.csv", rows)
        (folder / "runs.json").write_text(json.dumps([{"file": "r.csv", "ambient_C": 28.0, "target_C": 150,
                                                       "kind": "MEASURED", **meas}]))
        with pytest.raises(SystemExit, match="heater-off time must be recorded"):
            bp.cmd_validate(folder)
        # an explicitly recorded heater_off_s is accepted instead
        (folder / "runs.json").write_text(json.dumps([{"file": "r.csv", "ambient_C": 28.0, "target_C": 150,
                                                       "kind": "MEASURED", "heater_off_s": off_t, **meas}]))
        assert bp.heater_info(folder / "r.csv", {"heater_off_s": off_t})[0] == "manifest"
    bad = tmp_path / "badnum"
    bad.mkdir()
    _bench_csv(bad / "r.csv", variants["blank"])
    (bad / "runs.json").write_text(json.dumps([{"file": "r.csv", "ambient_C": 28.0, "target_C": 150,
                                                "kind": "MEASURED", "heater_off_s": "soon", **meas}]))
    with pytest.raises(SystemExit, match="not a number"):
        bp.cmd_validate(bad)
    ok = tmp_path / "validrun"
    ok.mkdir()
    _bench_csv(ok / "r.csv", good)
    (ok / "runs.json").write_text(json.dumps([{"file": "r.csv", "ambient_C": 28.0, "target_C": 150,
                                               "kind": "MEASURED", **meas}]))
    assert bp.heater_info(ok / "r.csv", {})[0] == "column"
    monkeypatch.setattr(bp, "ROOT", tmp_path)
    (tmp_path / "results").mkdir()
    bp.cmd_validate(ok)                                        # valid ON-to-OFF transition is accepted
    assert (tmp_path / "results" / "bench_validation_validrun.json").exists()


def test_is_it_real_efficiency_wording_matches_config():
    src = (ROOT / "app" / "dashboard.py").read_text(encoding="utf-8")
    conv = json.loads((ROOT / "config" / "en1011_conventions.json").read_text(encoding="utf-8"))
    assert conv["thermal_efficiency_MAG"]["default"] == 0.85
    assert "awaiting verification" not in src.lower() and "as reported" not in src
    assert "EN 1011-2:2001+A1:2003 Annex D, p. 44" in src


def test_heater_off_s_must_be_finite_in_range_and_leave_cooling_data(tmp_path, monkeypatch):
    import bench_protocol as bp
    rd = sim.bench_run(matdb.get("S355"), record_s=2000, s=sim.SimSettings(seed=31))[0]
    rows = [(r.t_s, r.value_C) for r in rd if r.value_C is not None]
    f = _bench_csv(tmp_path / "r.csv", rows, "time_s,temp_C")
    t0, t1 = rows[0][0], rows[-1][0]
    off_t = next(r.t_s for r in rd if not r.meta["heater_on"])
    for bad, why in (("nan", "not a finite"), ("NaN", "not a finite"), ("inf", "not a finite"),
                     ("-inf", "not a finite"), (float("inf"), "not a finite"), (-100, "outside the recorded"),
                     (t0, "outside the recorded"), (t1 + 50, "outside the recorded"),
                     (t1 - 1.0, "valid readings after"), ("soon", "not a number")):
        kind, msg = bp.heater_info(f, {"heater_off_s": bad})
        assert kind == "none" and why in msg, (bad, msg)
    assert bp.heater_info(f, {"heater_off_s": off_t})[0] == "manifest"
    # and the validation gate refuses such a run
    _, settings, make = _bench_setup(tmp_path, monkeypatch)
    meas = {"recorded_on": "2026-12-10", "sensor": "test fixture"}
    make(tmp_path / "dev", [1, 2], "MEASURED", meas)
    bp.cmd_freeze(tmp_path / "dev")
    v = tmp_path / "val"
    v.mkdir()
    _bench_csv(v / "r.csv", rows, "time_s,temp_C")
    (v / "runs.json").write_text(json.dumps([{"file": "r.csv", "ambient_C": 28.0, "target_C": 150,
                                              "kind": "MEASURED", "heater_off_s": "nan", **meas}]))
    with pytest.raises(SystemExit, match="not a finite"):
        bp.cmd_validate(v)


def test_heater_off_s_rejects_booleans_and_counts_only_clean_readings(tmp_path):
    import bench_protocol as bp
    rows = [(t, 250.0 - 0.5 * t) for t in np.arange(0.0, 60.0, 0.5)]           # 120 plausible readings
    f = _bench_csv(tmp_path / "r.csv", rows, "time_s,temp_C")
    for b in (True, False):
        kind, msg = bp.heater_info(f, {"heater_off_s": b})
        assert kind == "none" and "boolean" in msg
    assert bp.heater_info(f, {"heater_off_s": 1.0})[0] == "manifest"           # a genuine number is fine
    # after heater-off: 5 good readings + 10 that fail the sensor checks (out of range) -> must be refused
    rows2 = [(t, 200.0 - 0.2 * t) for t in np.arange(0.0, 30.0, 0.5)] + \
            [(30.0 + 0.5 * i, 194.0 - 0.1 * i) for i in range(5)] + \
            [(32.5 + 0.5 * i, 5000.0) for i in range(10)]
    f2 = _bench_csv(tmp_path / "r2.csv", rows2, "time_s,temp_C")
    kind, msg = bp.heater_info(f2, {"heater_off_s": 29.9})
    assert kind == "none" and "valid readings after" in msg


# ------------------------------------------------------------------ live ESP32 serial (fake port, no hardware)
class _FakeEsp32:
    """Behaves like the firmware: readable lines until it receives 'c', then CSV rows every call; h/o/f keys change
    the reported states; optional clock reset or unplug."""
    def __init__(self, temps, restart_at=None, die_at=None):
        self.temps, self.i, self.csv, self.h, self.f = list(temps), 0, False, 0, 0
        self.restart_at, self.die_at, self.closed, self.keys = restart_at, die_at, False, b""

    def reset_input_buffer(self):
        pass

    def write(self, b):
        self.keys += b
        for c in b.decode():
            if c == "c":
                self.csv = True
            elif c == "h":
                self.h = 1
            elif c == "o":
                self.h = 0
            elif c == "f":
                self.f = 1 - self.f

    def readline(self):
        import time as _t
        _t.sleep(0.002)
        msg = getattr(self, "messages", {}).pop(self.i, None)
        if msg is not None and self.csv:
            return (msg + "\n").encode()
        if self.die_at is not None and self.i >= self.die_at:
            raise OSError("device disconnected")
        if self.i >= len(self.temps):
            return b""
        t = self.i * 0.5 if (self.restart_at is None or self.i < self.restart_at) else (self.i - self.restart_at) * 0.5
        T = self.temps[self.i]
        self.i += 1
        if not self.csv:
            return f"> Time {t:7.1f} s | Temp {T:8.2f} C | Heater OFF | Fan OFF\n".encode()
        return f"{t:.1f},{'' if T is None else f'{T:.2f}'},{self.h},{self.f}\n".encode()

    def close(self):
        self.closed = True


def _wait(cond, timeout=10.0):
    import time as _t
    end = _t.time() + timeout
    while _t.time() < end:
        if cond():
            return True
        _t.sleep(0.02)
    return False


def test_live_session_records_rows_events_and_manifest(tmp_path, monkeypatch):
    from weldsense import serial_live as sl
    from weldsense.sensing import CsvReplaySource, heater_column_status
    monkeypatch.setattr(sl, "STARTUP_WAIT_S", 0.01)
    temps = [26.0 + 0.1 * i for i in range(400)]
    dev = _FakeEsp32(temps)
    out = tmp_path / "live" / "run_a.csv"
    s = sl.connect("FAKE1", 115200, out, {"ambient_C": 26.0, "target_C": 50.0, "sensor": "test", "notes": "fake"},
                   opener=lambda p, b: dev)
    assert sl.connect("FAKE1", 115200, tmp_path / "other.csv", {}, opener=lambda p, b: dev) is s   # one owner per port
    assert _wait(lambda: s.snapshot()[1].rows >= 20)
    s.report("heater_on")
    assert _wait(lambda: s.snapshot()[1].heater_on)
    s.report("fan_on")
    assert _wait(lambda: s.snapshot()[1].fan_on)
    s.report("fan_on")                                   # already ON: must not toggle it off
    s.report("heater_off")
    assert _wait(lambda: not s.snapshot()[1].heater_on and s.snapshot()[1].rows >= 120)
    rd, stt_ = s.snapshot()
    assert stt_.fan_on and all(r.kind == Kind.MEASURED for r in rd)
    assert s.now_s() is not None and s.now_s() >= rd[-1].t_s
    sl.disconnect("FAKE1")
    assert not s.running and dev.closed and dev.keys.count(b"f") == 1
    # the recorded file is the same data, and passes the heater-state check used by validation
    rec = CsvReplaySource(out, Kind.MEASURED).readings()
    assert len(rec) == s.snapshot()[1].rows and heater_column_status(rec)[0] == "valid"
    man = json.loads((out.parent / "runs.json").read_text())
    assert man[0]["file"] == "run_a.csv" and man[0]["kind"] == "MEASURED" and man[0]["recording_complete"]
    assert "operator-reported" in man[0]["heater_state_source"]
    ev = (out.parent / "run_a.csv.events.txt").read_text(encoding="utf-8")
    assert "OPERATOR-REPORTED" in ev and "no change" in ev
    with pytest.raises(FileExistsError):                 # never overwrite a recording
        sl.LiveSession("FAKE2", 115200, out, {}, opener=lambda p, b: dev).start()


def test_live_session_errors_on_unplug_and_clock_reset(tmp_path, monkeypatch):
    from weldsense import serial_live as sl
    monkeypatch.setattr(sl, "STARTUP_WAIT_S", 0.01)
    s = sl.connect("FAKE3", 115200, tmp_path / "u.csv", {}, opener=lambda p, b: _FakeEsp32([30.0] * 100, die_at=40))
    assert _wait(lambda: not s.running)
    assert s.snapshot()[1].state == "error" and "disconnected" in s.snapshot()[1].message
    r = sl.connect("FAKE4", 115200, tmp_path / "r.csv", {}, opener=lambda p, b: _FakeEsp32([30.0] * 100, restart_at=60))
    assert _wait(lambda: not r.running)
    assert r.snapshot()[1].state == "error" and "restarted" in r.snapshot()[1].message


def test_live_stale_sensor_disables_forecast(tmp_path, monkeypatch):
    """When rows stop arriving, the live clock keeps running, so the engine reports STALE and gives no forecast."""
    from weldsense import serial_live as sl
    monkeypatch.setattr(sl, "STARTUP_WAIT_S", 0.01)
    rd_sim, _ = sim.bench_run(matdb.get("S355"), record_s=1500)
    temps = [r.value_C for r in rd_sim][:600]
    s = sl.connect("FAKE5", 115200, tmp_path / "s.csv", {}, opener=lambda p, b: _FakeEsp32(temps))
    assert _wait(lambda: s.snapshot()[1].rows >= len(temps) - 5)
    rd, _ = s.snapshot()
    cfg = engine.JobConfig(mode=stt.BENCH, demo_target_C=150.0, data_kind=Kind.MEASURED)
    fresh = engine.evaluate(rd, rd[-1].t_s, cfg)
    assert fresh["quality"].valid
    stale = engine.evaluate(rd, rd[-1].t_s + 30.0, cfg)          # 30 s without data
    assert not stale["quality"].valid and not stale["forecast"].available
    assert stale["status"].code == "NO_GO_SENSOR"
    sl.disconnect("FAKE5")



def test_live_dashboard_shows_esp32_heater_off_and_danger_warnings(tmp_path, monkeypatch):
    from weldsense import serial_live as sl
    monkeypatch.setattr(sl, "STARTUP_WAIT_S", 0.01)
    dev = _FakeEsp32([60.0 + 0.1 * i for i in range(300)])
    dev.messages = {100: "# >>> Heater-off temperature reached — switch the heater OFF now, then press o <<<",
                    200: "# !!! DANGER: block above MAX_SAFE_C — SWITCH THE HEATER OFF AND UNPLUG IT NOW !!!"}
    s = sl.connect("FAKE6", 115200, tmp_path / "w.csv", {}, opener=lambda p, b: dev)
    assert _wait(lambda: any("Heater-off" in m[1] for m in s.snapshot()[1].messages))
    _, st1 = s.snapshot()
    t_msg = [m[0] for m in st1.messages if "Heater-off" in m[1]][0]
    assert sl.active_alert(st1.messages, t_msg + 1.0)[0] == "action"            # shown while recent
    assert sl.active_alert(st1.messages, t_msg + 20.0) is None                   # cleared once it stops repeating
    assert _wait(lambda: any("DANGER" in m[1] for m in s.snapshot()[1].messages))
    _, st2 = s.snapshot()
    t_d = [m[0] for m in st2.messages if "DANGER" in m[1]][0]
    kind, text = sl.active_alert(st2.messages, t_d + 0.5)
    assert kind == "danger" and "UNPLUG" in text
    sl.disconnect("FAKE6")
    assert "Heater-off temperature reached" in (tmp_path / "w.csv.events.txt").read_text(encoding="utf-8")


def test_bench_copilot_answers_time_to_target_from_live_style_facts(bench):
    state, facts = bench[0], dict(bench[1])
    facts["rig_live"] = {"heater": {"state": "OFF", "kind": "OPERATOR-REPORTED"},
                         "time_since_heater_off": {"value": 129, "unit": "s", "kind": "CALCULATED"}}
    for q in ("How long until the block reaches the target?", "How much cooling time is left?",
              "When can the next weld happen?", "What would this mean on a real weld?"):
        a = cp.predefined_answer(facts, "engineer", q)
        assert "t8/5 does not apply" not in a and "demo target" in a.lower() or "status" in a.lower(), (q, a)
        assert "not a weld" in a and "129 s" in a, (q, a)
    assert "t8/5 does not apply" in cp.predefined_answer(facts, "engineer", "What is t8/5 here?")
