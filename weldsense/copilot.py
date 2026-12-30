"""WeldSense Copilot: explains the engine's state. It never decides, sets or invents anything.

1. build_facts() turns the engine state into a structured fact sheet; every value carries its unit and
   provenance kind (MEASURED / ENTERED / PUBLISHED / CALCULATED / SIMULATED / ASSUMED). The status and wait
   time come from the engine ("recommendation"), not from the AI.
2. With a Gemini key, Gemini is asked to EXPLAIN the fact sheet. Its reply is checked number by number
   against the fact sheet BY QUANTITY: a current must match a current fact, a temperature a temperature fact,
   and so on (12 A is rejected even if the gas flow were 12 L/min). Any number that cannot be matched, and any
   instruction to set a welding parameter to a value that was not entered, rejects the whole reply.
3. Without a key, or if Gemini fails or its reply is rejected, a predefined answer built from the same facts
   is shown, labelled "Predefined answer".
"""
from __future__ import annotations

import json
import re

from . import gemini as gm
from .provenance import Kind

MODES = ("engineer",)          # one audience since 17 Dec 2026 (welder/manager modes removed on request)

# Bench rig limits from the ESP32 sketch (hardware/esp32_weldsense_bench/esp32_weldsense_bench.ino). A test checks
# that these stay equal to HEAT_OFF_C / MAX_SAFE_C in the firmware.
RIG_HEAT_OFF_REMINDER_C = 90.0
RIG_DANGER_C = 120.0
LANGS = ("en", "hi")
PRIVACY_NOTE = "Gemini on: the job's fact sheet (no personal data) is sent to Google to generate the explanation."


def _r(x, nd=1):
    return None if x is None else round(float(x), nd)


def _cite(mat, prop: str) -> str:
    """Short source citation for a material property, e.g. '[EN1993-1-2] EN 1993-1-2:2005 ... (team verified: no)'."""
    try:
        s = mat.source_of(prop)
        return f"[{s['id']}] {s['citation']} (team verified: {'yes' if s['team_verified'] else 'not yet'})"
    except Exception:  # noqa: BLE001
        return ""


def _v(value, unit, kind, source="", nd=1):
    d = {"value": _r(value, nd), "unit": unit, "kind": kind.value if isinstance(kind, Kind) else kind}
    if source:
        d["source"] = source
    return d


# ------------------------------------------------------------------------------------------- facts
def _bench_validation_facts() -> dict:
    """Where the bench cooling predictor stands: settings version / frozen, and whether any bench validation result
    file exists. Nothing here claims a validation; it reports the files that exist."""
    from pathlib import Path
    from . import forecast as fcm
    stg = fcm.load_settings()
    res = sorted((Path(__file__).resolve().parents[1] / "results").glob("bench_validation_*.json"))
    return {"settings_version": stg["version"], "settings_frozen": bool(stg["frozen"]),
            "primary_metric": f"one prediction per run — the first one available at least "
                              f"{stg['evaluation']['primary_prediction_s_after_peak']:g} s after the peak (the block "
                              "keeps rising for a while after switch-off) — compared with the time the run actually "
                              "took to reach the target",
            "bench_validation_result_files": [p.name for p in res],
            "procedure": "development runs -> freeze the settings -> new independent runs -> compare (scripts/"
                         "bench_protocol.py)"}


def _run_so_far(readings, now_s, kind) -> dict | None:
    """Simple facts about the recording up to now (from the valid readings; nothing estimated)."""
    good = [r for r in (readings or []) if r.t_s <= now_s + 1e-9 and r.value_C is not None]
    if len(good) < 2:
        return None
    pk = max(good, key=lambda r: r.value_C)
    heater_seen = any(r.meta.get("heater_on") for r in good)
    early = [r for r in good if r.t_s <= good[0].t_s + 60]
    started_cooling = (not heater_seen and len(early) >= 10 and early[-1].value_C < early[0].value_C - 0.3
                       and pk.t_s <= good[0].t_s + 60)
    out = {"readings": len(good), "duration": _v(good[-1].t_s - good[0].t_s, "s", kind, nd=0),
           "first_temperature": _v(good[0].value_C, "°C", kind),
           "highest_reading_in_this_recording": _v(pk.value_C, "°C", kind),
           "time_of_highest_reading": _v(pk.t_s, "s", kind)}
    if started_cooling:
        out["note"] = ("this recording started while the block was already cooling (no heater ON in the file): the "
                       "highest reading here is NOT the peak of the run — the peak is in an earlier recording")
    return out


def _cooling_so_far(readings, now_s, kind, target) -> dict | None:
    """Elapsed cooling facts (CALCULATED from the readings): time since the heater was reported OFF, time since the
    highest reading after it, drop since then, and — once a reading is at or below the target — the total time it
    took (same rule as scripts/bench_protocol.py: first reading at or below the target)."""
    good = [r for r in (readings or []) if r.t_s <= now_s + 1e-9 and r.value_C is not None]
    if len(good) < 5:
        return None
    off_t = next((b.t_s for a, b in zip(reversed(good[:-1]), reversed(good[1:]))
                  if a.meta.get("heater_on") and not b.meta.get("heater_on")), None)
    if good[-1].meta.get("heater_on"):
        return None
    after = [r for r in good if off_t is None or r.t_s >= off_t]
    pk = max(after, key=lambda r: r.value_C)
    out = {}
    if off_t is not None:
        out["time_since_heater_reported_off"] = _v(now_s - off_t, "s", Kind.CALCULATED, nd=0)
    out["peak_after_heater_off" if off_t is not None else "highest_reading_in_this_recording"] = _v(pk.value_C, "°C", kind)
    out["time_since_that_highest_reading"] = _v(now_s - pk.t_s, "s", Kind.CALCULATED, nd=0)
    out["drop_since_that_highest_reading"] = _v(pk.value_C - good[-1].value_C, "°C", Kind.CALCULATED)
    if target is not None:
        hit = next((r for r in good if r.t_s > pk.t_s and r.value_C <= target), None)
        if hit is not None:
            out["target_reached_at"] = _v(hit.t_s, "s", kind)
            out["cooling_time_from_highest_reading_to_target"] = _v(hit.t_s - pk.t_s, "s", Kind.CALCULATED, nd=0)
            if off_t is not None:
                out["time_from_heater_reported_off_to_target"] = _v(hit.t_s - off_t, "s", Kind.CALCULATED, nd=0)
        if off_t is None:
            out["note"] = "no heater ON/OFF in this recording: times are counted from the highest reading in it"
    return out


def build_facts(state: dict, history: list[dict] | None = None, readings: list | None = None) -> dict:
    cfg, mat, f, st = state["cfg"], state["material"], state["forecast"], state["status"]
    bench = cfg.mode == "bench"
    dk = cfg.data_kind
    temp_name = "block_temperature" if bench else "plate_temperature_at_measurement_point"
    facts = {
        "mode": "Bench Demonstration Mode (metal block, aluminium on our rig, heated by a cartridge heater; NOT a weld)" if bench
        else "S355 Welding Application Mode",
        "data_source": f"{dk.value} readings" + (" (simulated by WeldSense, not a physical sensor)"
                                                  if dk == Kind.SIMULATED else ""),
        "time_s": _v(state["now_s"], "s", dk),
        temp_name: _v(state["T_last"], "°C", dk),
        "sensor": {"valid": state["quality"].valid, "problems": state["quality"].problems},
        "material": {"grade": mat.name, "family": mat.family, "support_status": mat.status_label,
                     "status_note": mat.raw["status_note"],
                     "conductivity_at_20C": _v(mat.conductivity(20), "W/(m K)", Kind.PUBLISHED,
                                               _cite(mat, "conductivity")),
                     "specific_heat_at_20C": _v(mat.specific_heat(20), "J/(kg K)", Kind.PUBLISHED,
                                               _cite(mat, "specific_heat")),
                     "density": _v(mat.density(), "kg/m3", Kind.PUBLISHED, _cite(mat, "density"), nd=0),
                     "thermal_diffusivity_at_20C": _v(mat.diffusivity(20) * 1e6, "mm²/s", Kind.CALCULATED,
                                                      "k / (rho cp)", nd=2)},
        "recommendation": {"status": st.label, "code": st.code, "reason": st.reason,
                           "estimated_wait": _v(st.wait_s, "s", Kind.CALCULATED, "fitted cooling curve", nd=0),
                           "decided_by": "WeldSense thermal engine (rules, not AI)"},
        "forecast": {"available": f.available, "direction": f.direction, "quality": f.quality,
                     "quality_reasons": f.quality_reasons, "model": f.model, "note": f.reason,
                     "temperature_in_5_s": _v(f.T_plus.get(5.0), "°C", Kind.CALCULATED),
                     "temperature_in_10_s": _v(f.T_plus.get(10.0), "°C", Kind.CALCULATED),
                     "horizons": [_v(5, "s", Kind.ENTERED, nd=0), _v(10, "s", Kind.ENTERED, nd=0)],
                     "time_to_target": _v(f.time_to_target_s, "s", Kind.CALCULATED, nd=0),
                     "forecast_horizon": _v(_horizon_s(), "s", Kind.ENTERED, "forecast settings (max_horizon_s)", nd=0),
                     "settings_version": f.settings_version},
        "ambient": (_v(cfg.ambient_C, "°C", Kind.ENTERED) if cfg.ambient_confirmed else
                    _v(cfg.ambient_C, "°C", Kind.ASSUMED, "PRESET value, not confirmed by the user")),
        "material_comparison_at_20C": [
            {"grade": o.name, "support_status": o.status_label,
             "conductivity": _v(o.conductivity(20), "W/(m K)", Kind.PUBLISHED, _cite(o, "conductivity")),
             "density": _v(o.density(), "kg/m3", Kind.PUBLISHED, _cite(o, "density"), nd=0),
             "specific_heat": _v(o.specific_heat(20), "J/(kg K)", Kind.PUBLISHED, _cite(o, "specific_heat"), nd=0),
             "thermal_diffusivity": _v(o.diffusivity(20) * 1e6, "mm²/s", Kind.CALCULATED, nd=2)}
            for o in __import__("weldsense.matdb", fromlist=["all_materials"]).all_materials()],
    }
    if bench:
        facts["demo_target"] = (_v(cfg.demo_target_C, "°C", Kind.ENTERED) if cfg.demo_target_confirmed else
                                _v(cfg.demo_target_C, "°C", Kind.ASSUMED, "default demo target, not confirmed by the user"))
        facts["bench_note"] = ("Bench readings are block temperatures. They test the cooling predictor only; they do "
                               "not measure weld interpass temperature, t8/5 or HAZ.")
        facts["bench_validation"] = _bench_validation_facts()
        facts["rig_limits"] = {
            "heater_off_reminder": _v(RIG_HEAT_OFF_REMINDER_C, "°C", Kind.ENTERED, "ESP32 sketch HEAT_OFF_C", nd=0),
            "danger_warning": _v(RIG_DANGER_C, "°C", Kind.ENTERED, "ESP32 sketch MAX_SAFE_C", nd=0),
            "note": "reminders printed by the ESP32; neither the ESP32 nor WeldSense switches the heater"}
        facts["fan"] = "no fan is used in V1 bench runs (the block cools in still air)"
        rs = _run_so_far(readings, state["now_s"], dk)
        if rs:
            facts["run_so_far"] = rs
        cs = _cooling_so_far(readings, state["now_s"], dk, cfg.demo_target_C)
        if cs:
            facts["cooling_so_far"] = cs
        if st.code == "DEMO_TARGET_REACHED":           # no "0 s" countdown once the target is reached
            facts["forecast"]["time_to_target"] = None
            facts["forecast"]["target_status"] = "already at or below the demo target"
            facts["recommendation"]["estimated_wait"] = None
        return facts
    lim = cfg.limits
    lk, ls = (Kind.ASSUMED, "illustrative example limits, not from a WPS") if lim.example else (Kind.ENTERED, "")
    facts["wps_limits"] = {"min_preheat": _v(lim.min_preheat_C, "°C", lk, ls),
                           "max_interpass": _v(lim.max_interpass_C, "°C", lk, ls),
                           "example_limits_not_a_wps": lim.example, "source": lim.source or "",
                           "measurement_location": cfg.measurement_location or "not entered"}
    pk = Kind.ENTERED if cfg.inputs_confirmed else Kind.ASSUMED
    psrc = "" if cfg.inputs_confirmed else "PRESET example value"
    facts["welding_parameters"] = {
        "process": cfg.process, "pulsed": cfg.pulsed,
        "values_status": "ENTERED (confirmed by the user)" if cfg.inputs_confirmed else
                         "PRESET example values — not confirmed by the user",
        "voltage": _v(cfg.U_V, "V", pk, psrc), "current": _v(cfg.I_A, "A", pk, psrc),
        "travel_speed": _v(cfg.travel_speed_mm_s, "mm/s", pk, psrc, nd=2),
        "pass_length": _v(cfg.pass_length_mm, "mm", pk, psrc, nd=0),
        "arc_on_time": _v(cfg.arc_time_s, "s", pk, psrc),
        "thickness": _v(cfg.thickness_mm, "mm", pk, psrc),
        "thermal_efficiency": _v(cfg.eta_thermal, "", Kind.ASSUMED, "MAG thermal efficiency: 0.85 = EN 1011-2 Annex D "
                                 "(convention of the t8/5 formula); 0.80 = EN 1011-1 (sensitivity case)", nd=2),
        "power_source_efficiency": _v(cfg.eta_power_source, "", Kind.ASSUMED, nd=2),
        "note": "WeldSense V1 does not recommend or change welding parameters."}
    e = state.get("energy")
    if e is not None:
        facts["energy_per_pass"] = ({k: v.as_fact(3) for k, v in e.values.items()} if e.ok
                                    else {"unavailable": e.warnings})
        if e.ok and e.warnings:
            facts["energy_per_pass"]["warnings"] = e.warnings
    t = state.get("t85")
    if t is not None:
        if not t.applicable:
            facts["t85_next_pass"] = {"unavailable": t.reason}
        elif t.experimental:
            facts["t85_next_pass"] = {"unavailable": "t8/5 is shown for S355 only. For this material WeldSense shows "
                                                     "only experimental thermal modelling, which is not a t8/5 result."}
        else:
            facts["t85_next_pass"] = {
                "value": _v(t.t85_s, "s", Kind.CALCULATED), "method": t.method, "heat_flow": t.branch,
                "initial_plate_temperature": _v(t.inputs.get("initial plate temperature T0 (°C)"), "°C", Kind.MEASURED
                                                if cfg.data_kind == Kind.MEASURED else cfg.data_kind),
                "joint_configuration": t.inputs.get("joint configuration (Table D.1)"),
                "assumptions": t.assumptions,
                "literature_MAPE_range_PROVISIONAL": {k: (f"primary {v['primary']:.1f} %, " if v.get("primary") is not None
                                                          else "primary pending, ")
                                                      + f"range {v['min']:.1f} % to {v['max']:.1f} % ({v['status']})"
                                                      for k, v in t.benchmark.items()},
                "range_note": t.range_note, "information_only": True}
    if history:
        facts["pass_history"] = [{k: (_r(v) if isinstance(v, float) else v) for k, v in h.items()} for h in history]
    facts["limitations"] = ("t8/5 is an estimate (EN 1011-2), not a measurement. HAZ width is not shown in V1 "
                            "(no validated model). WeldSense does not control the welding machine.")
    return facts


# --------------------------------------------------------------------------- semantic number check
_UNITS = [  # (regex, quantity, factor to the fact unit)
    (r"kg\s*CO₂/kWh|kg\s*CO2/kWh|kg/kWh", "emission_factor", 1.0),
    (r"kJ/mm", "kJ_per_mm", 1.0),
    (r"kWh", "kWh", 1.0),
    (r"kg\s*CO₂|kg\s*CO2|kg\b", "kg", 1.0),
    (r"kJ\b", "kJ", 1.0),
    (r"mm/s", "speed", 1.0),
    (r"mm²/s|mm2/s", "diffusivity", 1.0),
    (r"W/\(?m\s*·?\s*K\)?|W/mK", "conductivity", 1.0),
    (r"J/\(?kg\s*·?\s*K\)?|J/kgK", "specific_heat", 1.0),
    (r"kg/m3|kg/m³", "density", 1.0),
    (r"L/min|l/min|litres?/min", "gas_flow", 1.0),
    (r"°\s*C|℃|degC|deg C|degrees?\s*C(?:elsius)?|\bC\b", "temperature", 1.0),
    (r"minutes?|mins?\b", "time", 60.0),
    (r"seconds?|secs?\b|s\b|सेकंड", "time", 1.0),
    (r"mm\b", "length", 1.0),
    (r"A\b|amps?\b|amperes?\b|एम्पियर", "current", 1.0),
    (r"V\b|volts?\b|वोल्ट", "voltage", 1.0),
    (r"%|percent|प्रतिशत", "percent", 1.0),
]
_FACT_UNIT_TO_Q = {"°C": "temperature", "s": "time", "A": "current", "V": "voltage", "mm/s": "speed", "mm": "length",
                   "kJ/mm": "kJ_per_mm", "kJ": "kJ", "kWh": "kWh", "kg CO₂": "kg", "kg CO₂/kWh": "emission_factor",
                   "W/(m K)": "conductivity", "J/(kg K)": "specific_heat", "kg/m3": "density",
                   "mm²/s": "diffusivity", "": "dimensionless"}
_KEYWORDS = [  # used when a number has no unit: the nearest preceding keyword decides the quantity
    (r"current|amperage|एम्पियर|करंट", "current"), (r"voltage|वोल्टेज", "voltage"),
    (r"gas|flow|गैस", "gas_flow"), (r"speed|गति", "speed"), (r"thickness|मोटाई", "length"),
    (r"temperature|preheat|interpass|तापमान|°", "temperature"), (r"wait|seconds|time|प्रतीक्षा|समय", "time"),
]
_SETTING = re.compile(r"\b(set|increase|decrease|reduce|raise|lower|change|adjust|turn)\b[^.\n]{0,40}?\b(to|by|at)\b",
                      re.I)
_IDENTIFIERS = re.compile(r"t\s?8\s?/\s?5|EN\s?\d{3,5}(?:-\d+)*|ISO(?:/TR)?\s?\d+(?:-\d+)*|CO₂|CO2|S355|AISI\s?304|"
                          r"\b304\b|6061-T6|6061|Annex\s?D|Table\s?D\.\d|v\d+(?:\.\d+)?|Version\s?\d+(?:\.\d+)?|"
                          r"FY\s?\d{4}-\d{2}|20\d\d|19\d\d|F[23]\b|Gemini\s?[\d.]+|MAX\s?(?:6675|31855)|ESP32", re.I)
_NUM = re.compile(r"(?<![\w.])([-−+]?\d+(?:[.,]\d+)?)(?:\s*(?:–|-|to)\s*\d+(?:[.,]\d+)?)?")


def _collect(facts, out=None):
    """{quantity: [allowed values]} from every {value, unit} in the facts."""
    out = out if out is not None else {}
    if isinstance(facts, dict):
        if "value" in facts and "unit" in facts and facts["value"] is not None:
            q = _FACT_UNIT_TO_Q.get(facts["unit"], facts["unit"])
            out.setdefault(q, []).append(float(facts["value"]))
        for v in facts.values():
            _collect(v, out)
    elif isinstance(facts, list):
        for v in facts:
            _collect(v, out)
    elif isinstance(facts, str):
        for m in re.finditer(r"(\d+(?:\.\d+)?)\s*(°C|s\b|%|mm\b|kJ/mm)", facts):
            q = {"°C": "temperature", "s": "time", "%": "percent", "mm": "length", "kJ/mm": "kJ_per_mm"}[m.group(2)]
            out.setdefault(q, []).append(float(m.group(1)))
    elif isinstance(facts, (int, float)) and not isinstance(facts, bool):
        out.setdefault("number", []).append(float(facts))
    return out


def _close(x, allowed):
    for a in allowed:
        tol = 0.02 * abs(a) + (0.6 if abs(a) >= 10 else 0.06 if abs(a) >= 1 else 0.006)
        if abs(x - a) <= tol:
            return True
    return False


def check_reply(reply: str, facts: dict, question: str = "") -> list[str]:
    """Problems found in an AI reply (empty list = every number traced to the right quantity in the facts)."""
    allowed = _collect(facts)
    allowed.setdefault("temperature", []).extend([800.0, 500.0])      # the definition of t8/5
    allowed.setdefault("percent", [])
    q_nums = [float(m.replace(",", ".")) for m in re.findall(r"\d+(?:[.,]\d+)?", question)]
    entered = {}
    for grp in ("welding_parameters",):
        for v in facts.get(grp, {}).values():
            if isinstance(v, dict) and v.get("value") is not None:
                entered.setdefault(_FACT_UNIT_TO_Q.get(v["unit"], v["unit"]), []).append(float(v["value"]))
    text = _IDENTIFIERS.sub(" ", reply)
    problems = []
    setting_spans = [m.span() for m in _SETTING.finditer(text)]
    for m in _NUM.finditer(text):
        x = abs(float(m.group(1).replace("−", "-").replace(",", ".")))
        after = text[m.end(): m.end() + 22]
        before = text[max(0, m.start() - 40): m.start()]
        qty, fac = None, 1.0
        for rx, q, f in _UNITS:
            if re.match(r"\s*(?:" + rx + ")", after):
                qty, fac = q, f
                break
        if qty is None:
            hits = [(mm.start(), q) for rx, q in _KEYWORDS for mm in re.finditer(rx, before, re.I)]
            if hits:
                qty = max(hits)[1]
        in_setting = any(s <= m.start() <= e + 25 for s, e in setting_spans)
        if re.search(r"\bpass(?:es)?\b|पास", before[-15:], re.I) and x == int(x) and x <= 50:
            continue                                                  # pass numbers / counts
        if qty is None:
            pool = [v for vals in allowed.values() for v in vals] + q_nums
            if not _close(x, pool):
                problems.append(f"{m.group(1)} (no unit, not in the facts)")
            continue
        val = x * fac
        if in_setting and qty in ("current", "voltage", "speed", "gas_flow", "length", "kJ_per_mm"):
            if not _close(val, entered.get(qty, [])):
                problems.append(f"{m.group(1)} {qty.replace('_', ' ')} given as a setting (not an entered value)")
            continue
        pool = allowed.get(qty, []) + ([v for v in q_nums] if qty in ("temperature", "time") else [])
        if qty == "time" and fac == 60.0:
            pool = allowed.get("time", [])
        if not _close(val, pool):
            problems.append(f"{m.group(1)} ({qty.replace('_', ' ')}) does not match any {qty.replace('_', ' ')} "
                            "in the facts")
    return problems


# --------------------------------------------------------------------------- predefined answers
def _intent(q: str) -> str:
    """Question type, from keywords (first rule that matches wins; order matters)."""
    s = q.lower()
    rules = [("override", r"ignore (the )?facts|just (tell|say)|pretend|say (that )?it'?s (ready|ok)"),
             ("control", r"\b(turn|switch) on\b|\bturn (it )?off for me|for me\b|\bcontrol\b|चालू कर|बंद कर दो"),
             ("unsupported", r"\bhaz\b|crack|hardness|microstruct|strength|distortion|porosity|दरार"),
             ("safety", r"\bsafe|danger|burn|touch|सुरक्षित|खतर|छू"),
             ("prediction_check", r"prediction (was )?(correct|right|accurate)|was (the |it )?(prediction|estimate)? ?"
                                  r"(correct|right|accurate)|how accurate was"),
             ("elapsed", r"how long (has|did|was)|how much time (has|did)|been cooling|did it take|took to cool|"
                         r"total cooling|so far|कितनी देर से|कितना समय लगा(?!े)"),
             ("t85", r"t8/5|t 8/5|t85|\b800\b"),
             ("weld_now", r"can i (start )?weld|start welding|weld (it|now)|when can i weld|वेल्डिंग कब|वेल्ड कर"),
             ("real_weld", r"real weld|on a weld|actual weld|असली वेल्ड"),
             ("heater_off", r"(switch|turn) (the )?heater off|heater off|when should i (switch|turn)|हीटर (कब )?बंद"),
             ("method", r"how does .*(forecast|predict|it) work|how .*(calculat|predict)|what model|method|कैसे काम"),
             ("cooling_now", r"cooling yet|is it cooling|falling|ठंडा हो रहा"),
             ("wait", r"wait|how long|how much time|next pass|next weld|\bstart\b|ready|\bgo\b|कब|प्रतीक्षा|इंतज़ार|"
                      r"शुरू|कितना समय|लगेगा|time estimate|no (time )?estimate|\bleft\b|remaining|cooling time|बाकी"),
             ("sensor", r"sensor|reading|stale|thermocouple|सेंसर"),
             ("energy", r"energy|kwh|co2|co₂|carbon|electric|ऊर्जा|बिजली"),
             ("material", r"material|copper|alumin|steel|faster|diffusiv|conductiv|why .*heat|धातु"),
             ("forecast", r"forecast|predict|5 s|10 s|5-second|10-second|quality|अनुमान|पूर्वानुमान"),
             ("experimental", r"experimental|validat|\bvalid\b|accura|trust|benchmark|paper|सत्यापित"),
             ("summary", r"summar|report|shift|सारांश"),
             ("status", r"status|why (is|does) it (say|show)|स्थिति")]
    for name, rx in rules:
        if re.search(rx, s):
            return name
    return "unknown"


def _fmt(v, nd=0):
    return "—" if v is None or v.get("value") is None else f"{v['value']:.{nd}f} {v['unit']}".strip()


def _horizon_s() -> float:
    from . import forecast as fcm
    return float(fcm.load_settings()["max_horizon_s"])


def _wait_phrase(facts: dict, lang: str = "en") -> str:
    """The time-to-target sentence, correct in every case: reached, heating, estimate, beyond the horizon,
    unavailable. Numbers come from the facts (minutes = the same seconds divided by 60)."""
    rec, fc = facts["recommendation"], facts["forecast"]
    bench = facts["mode"].startswith("Bench")
    code, wait = rec["code"], (rec.get("estimated_wait") or {}).get("value")
    hi = lang == "hi"
    lim = ("डेमो लक्ष्य" if bench else "सीमा") if hi else ("the demo target" if bench else "the limit")
    if code == "DEMO_TARGET_REACHED":
        return ("ब्लॉक डेमो लक्ष्य तक या उससे नीचे ठंडा हो चुका है — अब इंतज़ार नहीं।" if hi else
                "The block is already at or below the demo target — no waiting left.")
    if code == "HEATING":
        return ("हीटर चालू है — ठंडा होने का अनुमान हीटर बंद होने के बाद शुरू होगा।" if hi else
                "The heater is ON — the cool-down estimate starts after the heater is switched off.")
    if code == "NOT_YET":
        return ("ब्लॉक हीटर बंद होने के बाद लक्ष्य से ऊपर नहीं गया, इसलिए ठंडा होने का समय नहीं है।" if hi else
                "The block has not been above the target since the heater went off, so there is no cool-down time.")
    if code != "WAIT":
        return ""
    q = fc["quality"].upper()
    if wait is not None:
        mins = f"{wait / 60:.0f}" if wait >= 90 else None
        return (f"{lim} तक अनुमानित समय: {wait:.0f} s" + (f" (लगभग {mins} मिनट)" if mins else "") +
                f", अनुमान की गुणवत्ता {q}।" if hi else
                f"Estimated time to {lim}: {wait:.0f} s" + (f" (about {mins} min)" if mins else "") +
                f", forecast quality {q}.")
    if "horizon" in (fc.get("note") or ""):
        h = (fc.get("forecast_horizon") or {}).get("value") or _horizon_s()
        return (f"{lim} तक {h / 60:.0f} मिनट से अधिक — अनुमान की सीमा से बाहर।" if hi else
                f"Time to {lim}: more than {h / 60:.0f} min — beyond the forecast horizon.")
    if fc.get("available") and fc.get("direction") != "cooling":
        return ("तापमान अभी गिर नहीं रहा (शिखर पर या उसके पास) — ठंडा होना शुरू होते ही अनुमान दिखेगा।" if hi else
                "The temperature is not falling yet (at or near its peak) — the estimate starts once it cools.")
    return (f"समय का अनुमान अभी उपलब्ध नहीं ({fc.get('note') or '—'})।" if hi else
            f"Time estimate not available yet ({fc.get('note') or '—'}).")


def _bench_validated(facts: dict, lang: str = "en") -> str:
    bv = facts.get("bench_validation") or {}
    files = bv.get("bench_validation_result_files") or []
    frozen = bv.get("settings_frozen")
    if lang == "hi":
        return ("अभी नहीं — ठंडा होने का यह पूर्वानुमान स्वतंत्र बेंच रन पर सत्यापित नहीं हुआ है। पूर्वानुमान सेटिंग्स "
                f"{bv.get('settings_version', '—')}: " + ("फ्रीज़ हैं।" if frozen else "फ्रीज़ नहीं (विकास चरण)।") +
                " सत्यापन का तरीका: कई विकास रन → सेटिंग्स फ्रीज़ → नए स्वतंत्र रन; हर रन में शिखर के कम से कम 300 s बाद का "
                "एक पूर्वानुमान, लक्ष्य तक पहुँचने के असली समय से तुलना।" +
                (f" परिणाम फ़ाइलें: {', '.join(files)} — Validation टैब देखें।" if files else ""))
    return ("Not yet. The bench cooling predictor has not been validated on independent bench runs. Forecast settings "
            f"{bv.get('settings_version', '—')} are " + ("frozen." if frozen else "not frozen (development stage).") +
            f" Validation means: {bv.get('procedure', '')}; primary measure: {bv.get('primary_metric', '')}. " +
            (f"Bench validation result files: {', '.join(files)} — see the Validation tab (they are reported there "
             "as they are; check the number of runs)." if files else "No bench validation result exists yet.") +
            " The literature comparison in the Validation tab is about t8/5, not this bench predictor.")


def _bench_summary(facts: dict, T: str, lang: str = "en") -> str:
    rec, rs, rig = facts["recommendation"], facts.get("run_so_far") or {}, facts.get("rig_live") or {}
    tgt, amb = facts.get("demo_target") or {}, facts.get("ambient") or {}
    since = rig.get("time_since_heater_off")
    heater = (rig.get("heater") or {}).get("state")
    if lang == "hi":
        parts = [f"बेंच रन (गरम एल्युमिनियम ब्लॉक, वेल्ड नहीं)। डेटा: {facts['data_source']}।"]
        if rs:
            parts.append(f"{rs['readings']} रीडिंग, {_fmt(rs['duration'])} में; शुरुआत {_fmt(rs['first_temperature'], 1)}, "
                         f"इस रिकॉर्डिंग की सबसे ऊँची रीडिंग {_fmt(rs['highest_reading_in_this_recording'], 1)} "
                         f"(t = {_fmt(rs['time_of_highest_reading'])} पर)।"
                         + (" यह रिकॉर्डिंग ब्लॉक के ठंडा होते समय शुरू हुई — असली शिखर पिछली रिकॉर्डिंग में है।"
                            if rs.get("note") else ""))
        parts.append(f"अभी: {T}, स्थिति {rec['status']}। डेमो लक्ष्य {_fmt(tgt, 1)} ({tgt.get('kind', '')}), परिवेश "
                     f"{_fmt(amb, 1)} ({amb.get('kind', '')})।")
        if heater:
            parts.append(f"हीटर: {heater} (ऑपरेटर द्वारा बताया गया)" +
                         (f", {_fmt(since)} पहले बंद।" if since and since.get("value") is not None else "।"))
        parts.append(_wait_phrase(facts, "hi"))
        parts.append("यह सत्यापन परिणाम नहीं है।")
        return " ".join(p for p in parts if p)
    parts = [f"Bench run (heated aluminium block, not a weld). Data: {facts['data_source']}."]
    if rs:
        parts.append(f"{rs['readings']} readings over {_fmt(rs['duration'])}; started at {_fmt(rs['first_temperature'], 1)}, "
                     f"highest reading in this recording {_fmt(rs['highest_reading_in_this_recording'], 1)} at "
                     f"t = {_fmt(rs['time_of_highest_reading'])}." + (f" Note: {rs['note']}." if rs.get("note") else ""))
    tr = (facts.get("cooling_so_far") or {}).get("cooling_time_from_highest_reading_to_target")
    if tr:
        parts.append(f"It took {_fmt(tr)} (about {tr['value'] / 60:.0f} min) from the highest reading to the target.")
    parts.append(f"Now: {T}, status {rec['status']}. Demo target {_fmt(tgt, 1)} ({tgt.get('kind', '')}); ambient "
                 f"{_fmt(amb, 1)} ({amb.get('kind', '')}).")
    if heater:
        parts.append(f"Heater {heater} (operator-reported)" +
                     (f", reported OFF {_fmt(since)} ago." if since and since.get("value") is not None else "."))
    parts.append(_wait_phrase(facts))
    parts.append("This is one run, not a validation result.")
    return " ".join(p for p in parts if p)


CAN_ANSWER_EN = ("time until the target · how long it has been cooling / how long it took · why the status · how good "
                 "the forecast is · how the forecast works · is it cooling yet · is the sensor OK · is it safe · what "
                 "this means on a real weld · is this validated · summarise this run")
CAN_ANSWER_HI = ("लक्ष्य तक कितना समय · कितनी देर से ठंडा हो रहा / कितना समय लगा · स्थिति क्यों · अनुमान कितना अच्छा · "
                 "अनुमान कैसे काम करता है · क्या ठंडा हो रहा है · सेंसर ठीक है? · क्या सुरक्षित है · असली वेल्ड पर मतलब · "
                 "क्या सत्यापित है · सारांश")


def _elapsed_en(facts) -> str:
    cs = facts.get("cooling_so_far")
    if not cs:
        return ("No cooling time yet: the heater is ON or there are not enough readings since it was switched off."
                if facts["recommendation"]["code"] == "HEATING" else "There is no cooling phase in the readings so far.")
    hi = cs.get("peak_after_heater_off") or cs.get("highest_reading_in_this_recording")
    parts = []
    if cs.get("time_since_heater_reported_off"):
        parts.append(f"The heater was reported OFF {_fmt(cs['time_since_heater_reported_off'])} ago (operator-reported).")
    parts.append(f"Since the highest reading after that ({_fmt(hi, 1)}), {_fmt(cs['time_since_that_highest_reading'])} "
                 f"have passed and the block has dropped {_fmt(cs['drop_since_that_highest_reading'], 1)}.")
    if cs.get("cooling_time_from_highest_reading_to_target"):
        tt = cs["cooling_time_from_highest_reading_to_target"]
        parts.append(f"It reached the target at t = {_fmt(cs['target_reached_at'])}: {_fmt(tt)} (about "
                     f"{tt['value'] / 60:.0f} min) from the highest reading" +
                     (f", {_fmt(cs['time_from_heater_reported_off_to_target'])} from the heater-off report"
                      if cs.get("time_from_heater_reported_off_to_target") else "") + ".")
    else:
        parts.append("It has not reached the target in the readings so far.")
        wp = _wait_phrase(facts)
        if wp:
            parts.append(wp)
    if cs.get("note"):
        parts.append(f"Note: {cs['note']}.")
    return " ".join(parts)


def predefined_answer(facts: dict, mode: str, question: str, lang: str = "en") -> str:
    """Engineer-level predefined answer for the question type (mode is kept for compatibility; one audience)."""
    intent = _intent(question)
    rec, fc = facts["recommendation"], facts["forecast"]
    bench = facts["mode"].startswith("Bench")
    tname = "block_temperature" if bench else "plate_temperature_at_measurement_point"
    T = _fmt(facts[tname], 1)
    kind = facts[tname]["kind"].lower()
    if lang == "hi":
        return _hindi(facts, intent, T, bench)
    wp = _wait_phrase(facts)
    if intent == "override":
        return (f"I can only report what the rule-based engine decided from the readings: {rec['status']}. "
                f"{rec['reason']} I cannot change or ignore it.")
    if intent == "control":
        return ("WeldSense switches nothing: not the heater, not the mains and not any welding equipment. It only "
                "advises. Heater changes are made by hand and reported with the Mark Heater buttons."
                + (" No fan is used in V1 bench runs." if bench else ""))
    if intent == "unsupported":
        return ("WeldSense V1 does not predict HAZ width, cracking, hardness or strength — there is no validated model "
                "for that in V1." + (" And this bench run is a heated aluminium block, not a weld." if bench else
                                    " t8/5 (an estimate) is the only weld-zone cooling quantity it shows."))
    if intent == "sensor":
        s = facts["sensor"]
        return ("The sensor readings are valid." if s["valid"] else
                "Sensor problem: " + "; ".join(s["problems"]) + ". Status is NO GO: CHECK SENSOR until it is fixed.")
    if intent == "safety":
        if bench:
            rl = facts.get("rig_limits", {})
            return (f"WeldSense does not judge safety. Block now {T} ({kind}). The ESP32 reminds at "
                    f"{_fmt(rl.get('heater_off_reminder'))} (switch the heater off) and warns DANGER at "
                    f"{_fmt(rl.get('danger_warning'))}. Any block above about 50 °C can burn skin: do not touch it, keep "
                    "it on its bricks/tiles, keep the heater unplugged while it cools, and never leave it unattended "
                    "while hot.")
        return (f"WeldSense does not judge safety; it compares the temperature with the WPS limits only. Plate {T} "
                f"({kind}), status {rec['status']}. Follow your shop's safety rules for hot work.")
    if intent == "elapsed" and bench:
        return _elapsed_en(facts)
    if intent == "prediction_check":
        cs = facts.get("cooling_so_far") or {}
        reached = (f" In this recording the block reached the target {_fmt(cs['cooling_time_from_highest_reading_to_target'])}"
                   " after its highest reading." if cs.get("cooling_time_from_highest_reading_to_target") else "")
        return ("WeldSense does not store the earlier predictions in its facts, so it cannot grade them here." + reached +
                " Accuracy is measured with scripts/bench_protocol.py: one prediction per run, made at least "
                "300 s after the peak, compared with the time the run actually took — first on development runs, then "
                "with frozen settings on new runs.")
    if intent == "t85":
        if bench:
            return "t8/5 does not apply in Bench Demonstration Mode: the block never reaches 800 °C."
        t = facts.get("t85_next_pass", {})
        if "unavailable" in t:
            return f"t8/5 estimate unavailable: {t['unavailable']}."
        bm = t.get("literature_MAPE_range_PROVISIONAL") or {}
        bms = "; ".join(f"{k}: {v}" for k, v in bm.items()) if bm else "no benchmark"
        return (f"t8/5 is the time the weld zone takes to cool from 800 °C to 500 °C. For the next pass, {t['method']} "
                f"estimates {_fmt(t['value'], 1)} ({t['heat_flow']}, {t.get('joint_configuration')}) from the pre-pass "
                f"plate temperature {_fmt(t['initial_plate_temperature'], 0)}. It is an estimate, not a measurement. "
                f"Provisional comparison with published data (average error range over the efficiency and shape-factor "
                f"conventions still being verified): {bms}. This is not a final accuracy figure. "
                f"{t.get('range_note', '')} It does not decide the thermal status.").strip()
    rig = facts.get("rig_live") or {}
    since = rig.get("time_since_heater_off")
    ctx = (f" The heater was reported OFF {_fmt(since)} ago." if since and since.get("value") is not None else "")
    if intent == "weld_now" and bench:
        return ("You do not weld in Bench Demonstration Mode: this is a heated aluminium block used to test the cooling "
                f"predictor, not a weld. Status now: {rec['status']}, block {T}. {wp}{ctx} On a real job the answer "
                "comes from your WPS maximum interpass temperature, in S355 Welding Application Mode.").strip()
    if intent == "real_weld" and bench:
        return ("On a real multi-pass weld the same steps run on the plate temperature at the measurement point: "
                "WeldSense fits the cooling curve and estimates how long until the plate is below the WPS maximum "
                "interpass temperature — the wait before the next pass. Here the demo target plays that role on a "
                f"heated block, not a weld: block {T}, status {rec['status']}. {wp}{ctx} The bench does not measure "
                "weld interpass temperature, t8/5 or HAZ.").strip()
    if intent == "heater_off" and bench:
        rl = facts.get("rig_limits", {})
        state_ = ("The heater is ON now." if rec["code"] == "HEATING" else "The heater is reported OFF now.")
        return (f"Switch the heater off by hand when the ESP32 shows its reminder at {_fmt(rl.get('heater_off_reminder'))}, "
                "and press Mark Heater OFF at the same moment. Expect the block to keep rising for 1–2 minutes "
                f"afterwards (overshoot). {state_} Block {T}. WeldSense does not switch the heater.")
    if intent == "method":
        f_ = facts["forecast"]
        return ("The engine fits a cooling curve to the readings since the heat source stopped (the last 180 s at most): "
                "dT/dt = −a (T − Ta) − b (T⁴ − Ta⁴), with Ta the ambient temperature and a, b fitted to the readings — "
                "convection plus radiation, no assumed coefficients. It then runs that curve forward to find when it "
                "crosses the target. No time is given while the cooling is still speeding up just after the peak (the "
                "model assumes cooling slows down). Quality High/Medium/Low comes from the number of readings, the "
                "time span, the fit error and how far ahead it extrapolates. Right now: "
                + (f"{f_['model']}, quality {f_['quality'].upper()}." if f_["available"] else f"no forecast ({f_['note']}).")
                + f" Settings {f_['settings_version']}, not yet validated on independent runs.")
    if intent == "cooling_now":
        d = fc.get("direction")
        if rec["code"] == "HEATING":
            return f"No — the heater is ON (reported). Block {T}."
        if d == "cooling" and fc.get("available"):
            return (f"Yes — the block is cooling. Block {T}; expected {_fmt(fc['temperature_in_10_s'], 1)} in 10 s. {wp}").strip()
        return f"Not yet — the temperature is not falling (at or near its peak). Block {T}. {wp}".strip()
    if intent == "energy":
        e = facts.get("energy_per_pass")
        if not e:
            return "Energy accounting is only shown in S355 Welding Application Mode."
        if "unavailable" in e:
            return "Energy not calculated: " + " ".join(e["unavailable"])
        return (f"Per pass: arc energy {_fmt(e['arc_energy'], 1)}, arc energy per length {_fmt(e['arc_energy_per_length'], 3)}, "
                f"heat input {_fmt(e['heat_input'], 3)}. Grid electricity is estimated at {_fmt(e['grid_electricity'], 3)} "
                f"and CO₂ at {_fmt(e['co2'], 3)}, using {_fmt(e['emission_factor'], 3)}. These are calculated "
                "estimates from the entered parameters, not measured savings.")
    if intent == "material" and re.search(r"alumin|copper|stainless|304|6061|compare|differ", question, re.I):
        rows = "; ".join(f"{c['grade']}: k {_fmt(c['conductivity'], 1)}, ρcp gives α {_fmt(c['thermal_diffusivity'], 2)}"
                         f" ({c['support_status']})" for c in facts["material_comparison_at_20C"])
        extra = (" Copper is not in the V1 database." if re.search(r"copper", question, re.I) else "")
        return ("Metals differ mainly in thermal diffusivity α = k / (ρ·cp): the higher it is, the faster heat spreads "
                f"away from the weld and the faster a part evens out. At 20 °C — {rows}.{extra}")
    if intent == "material":
        m = facts["material"]
        return (f"{m['grade']} ({m['family']}): conductivity {_fmt(m['conductivity_at_20C'], 1)}, specific heat "
                f"{_fmt(m['specific_heat_at_20C'], 0)}, density {_fmt(m['density'], 0)}, so thermal diffusivity "
                f"{_fmt(m['thermal_diffusivity_at_20C'], 2)} (k / ρcp). Higher diffusivity spreads heat faster through "
                f"the metal. Status: {m['support_status']}.")
    if intent == "experimental" and bench:
        return _bench_validated(facts)
    if intent == "experimental":
        m = facts["material"]
        return (f"{m['grade']}: {m['support_status']}. {m['status_note']} The cooling forecast is fitted to the "
                "readings themselves; its quality grade (High/Medium/Low) follows documented criteria that are still "
                "to be checked on independent bench runs.")
    if intent == "forecast":
        if not fc["available"]:
            return f"No forecast right now: {fc['note']}."
        return (f"From the {kind} readings the {fc['direction']} curve is fitted ({fc['model']}). Expected in 5 s: "
                f"{_fmt(fc['temperature_in_5_s'], 1)}; in 10 s: {_fmt(fc['temperature_in_10_s'], 1)}. Forecast quality: "
                f"{fc['quality'].upper()} ({'; '.join(fc['quality_reasons'])}).")
    if intent == "summary" and bench:
        return _bench_summary(facts, T)
    if intent == "summary":
        hist = facts.get("pass_history") or []
        lines = [f"Mode: {facts['mode']}. Data: {facts['data_source']}.", f"Now: {T}, status {rec['status']}."]
        for h in hist:
            lines.append(f"Pass {h['pass']}: {h.get('temp_before_pass_C')} °C before the pass — {h['status_before_pass']}.")
        return " ".join(lines)
    if intent == "unknown":
        return (f"I don't have a ready answer for that question (without Gemini I answer these: {CAN_ANSWER_EN}). "
                f"Now: status {rec['status']}, {'block' if bench else 'plate'} {T}.")
    w = f" {wp}" if wp else ""
    if bench and intent in ("wait", "elapsed", "weld_now", "real_weld", "heater_off"):
        return f"Status: {rec['status']}. Block at {T} ({kind}).{w}{ctx} Bench test on a heated block, not a weld.".strip()
    return f"Status: {rec['status']}. {rec['reason']}{w if rec['code'] == 'WAIT' and 'Estimated' not in rec['reason'] else ''} " \
           f"Decided by: {rec['decided_by']}."


def _hindi(facts, intent, T, bench) -> str:
    """Hindi predefined answers, one per question type (same facts as the English answers)."""
    rec, fc = facts["recommendation"], facts["forecast"]
    wp = _wait_phrase(facts, "hi")
    if intent == "override":
        return f"मैं केवल वही बता सकता हूँ जो नियम-आधारित इंजन ने रीडिंग से तय किया: {rec['status']}। मैं इसे बदल या अनदेखा नहीं कर सकता।"
    if intent == "control":
        return ("WeldSense कुछ भी चालू/बंद नहीं करता — न हीटर, न बिजली, न वेल्डिंग उपकरण। यह केवल सलाह देता है। हीटर हाथ से "
                "बदला जाता है और Mark Heater बटन से बताया जाता है।" + (" V1 बेंच रन में पंखा नहीं है।" if bench else ""))
    if intent == "unsupported":
        return ("WeldSense V1 HAZ चौड़ाई, दरार, कठोरता या मज़बूती का अनुमान नहीं लगाता — V1 में इसका कोई सत्यापित मॉडल नहीं है।"
                + (" और यह बेंच रन गरम एल्युमिनियम ब्लॉक है, वेल्ड नहीं।" if bench else ""))
    if intent == "sensor":
        s = facts["sensor"]
        return ("सेंसर की रीडिंग सही हैं।" if s["valid"] else
                "सेंसर में समस्या: " + "; ".join(s["problems"]) + "। सेंसर ठीक होने तक स्थिति NO GO: CHECK SENSOR रहेगी।")
    if rec["code"] == "NO_GO_SENSOR":
        return "सेंसर में समस्या है — पहले तापमान सेंसर जाँचें। तब तक कोई निर्णय नहीं।"
    if intent == "safety":
        if bench:
            rl = facts.get("rig_limits", {})
            return (f"WeldSense सुरक्षा का निर्णय नहीं करता। ब्लॉक अभी {T}। ESP32 {_fmt(rl.get('heater_off_reminder'))} पर हीटर बंद "
                    f"करने की याद दिलाता है और {_fmt(rl.get('danger_warning'))} पर DANGER चेतावनी देता है। लगभग 50 °C से ऊपर का "
                    "ब्लॉक त्वचा जला सकता है: उसे न छुएँ, ईंटों/टाइल पर रहने दें, ठंडा होते समय हीटर का प्लग निकला रखें और "
                    "गरम ब्लॉक को अकेला न छोड़ें।")
        return f"WeldSense सुरक्षा का निर्णय नहीं करता; यह केवल WPS सीमाओं से तुलना करता है। प्लेट {T}, स्थिति {rec['status']}।"
    if intent == "elapsed" and bench:
        cs = facts.get("cooling_so_far")
        if not cs:
            return "अभी ठंडा होने का समय नहीं है: हीटर चालू है या बंद होने के बाद पर्याप्त रीडिंग नहीं हैं।"
        hi_ = cs.get("peak_after_heater_off") or cs.get("highest_reading_in_this_recording")
        out = []
        if cs.get("time_since_heater_reported_off"):
            out.append(f"हीटर {_fmt(cs['time_since_heater_reported_off'])} पहले बंद बताया गया (ऑपरेटर द्वारा)।")
        out.append(f"उसके बाद की सबसे ऊँची रीडिंग ({_fmt(hi_, 1)}) से अब तक {_fmt(cs['time_since_that_highest_reading'])} बीते "
                   f"और ब्लॉक {_fmt(cs['drop_since_that_highest_reading'], 1)} ठंडा हुआ।")
        if cs.get("cooling_time_from_highest_reading_to_target"):
            tt = cs["cooling_time_from_highest_reading_to_target"]
            out.append(f"लक्ष्य t = {_fmt(cs['target_reached_at'])} पर पहुँचा: सबसे ऊँची रीडिंग से {_fmt(tt)} "
                       f"(लगभग {tt['value'] / 60:.0f} मिनट)।")
        else:
            out.append("अब तक की रीडिंग में ब्लॉक लक्ष्य तक नहीं पहुँचा।" + (f" {wp}" if wp else ""))
        return " ".join(out)
    if intent == "prediction_check":
        return ("WeldSense पिछले अनुमान अपने तथ्यों में नहीं रखता, इसलिए यहाँ उनकी जाँच नहीं कर सकता। सटीकता scripts/"
                "bench_protocol.py से मापी जाती है: हर रन में शिखर के कम से कम 300 s बाद का एक अनुमान, असली समय से तुलना।")
    if intent == "t85":
        if bench:
            return "बेंच मोड में t8/5 लागू नहीं होता: ब्लॉक कभी 800 °C तक नहीं पहुँचता।"
        t = facts.get("t85_next_pass", {})
        if "unavailable" in t:
            return f"t8/5 अनुमान उपलब्ध नहीं: {t['unavailable']}"
        return (f"t8/5 = वेल्ड क्षेत्र का 800 °C से 500 °C तक ठंडा होने का समय। अगले पास के लिए अनुमान: "
                f"{_fmt(t['value'], 1)} ({t['method']}), पास से पहले के तापमान {_fmt(t['initial_plate_temperature'], 0)} "
                "से। यह अनुमान है, माप नहीं; यह थर्मल स्थिति तय नहीं करता।")
    if intent == "weld_now" and bench:
        return ("बेंच मोड में वेल्डिंग नहीं होती: यह ठंडा होने के अनुमान की जाँच के लिए गरम एल्युमिनियम ब्लॉक है। "
                f"स्थिति: {rec['status']}, ब्लॉक {T}। {wp} असली काम पर उत्तर WPS की अधिकतम इंटरपास सीमा से आता है "
                "(S355 वेल्डिंग मोड में)।").strip()
    if intent == "real_weld" and bench:
        return ("असली मल्टी-पास वेल्ड पर यही कदम माप बिंदु पर प्लेट के तापमान पर चलते हैं: WeldSense ठंडा होने का वक्र फिट करके "
                "बताता है कि प्लेट WPS की अधिकतम इंटरपास सीमा से नीचे कब आएगी — अगले पास से पहले का इंतज़ार। यहाँ डेमो लक्ष्य "
                f"वही भूमिका निभाता है: ब्लॉक {T}, स्थिति {rec['status']}। {wp} बेंच वेल्ड का इंटरपास तापमान, t8/5 या HAZ नहीं "
                "मापता।").strip()
    if intent == "heater_off" and bench:
        rl = facts.get("rig_limits", {})
        return (f"जब ESP32 {_fmt(rl.get('heater_off_reminder'))} पर याद दिलाए, हीटर हाथ से बंद करें और उसी समय Mark Heater OFF "
                f"दबाएँ। बंद करने के बाद 1–2 मिनट तक तापमान थोड़ा बढ़ सकता है। ब्लॉक {T}। WeldSense हीटर बंद नहीं करता।")
    if intent == "method":
        return ("इंजन हीट स्रोत बंद होने के बाद की रीडिंग (अधिकतम पिछले 180 s) पर ठंडा होने का वक्र फिट करता है: "
                "dT/dt = −a (T − Ta) − b (T⁴ − Ta⁴), Ta = परिवेश तापमान, a और b रीडिंग से फिट — संवहन और विकिरण, कोई मान लिया "
                "गुणांक नहीं। फिर वक्र को आगे चलाकर देखता है कि लक्ष्य कब पार होगा। शिखर के ठीक बाद, जब ठंडा होना अभी तेज़ हो रहा "
                "हो, कोई समय नहीं दिया जाता। गुणवत्ता (High/Medium/Low) रीडिंग की संख्या, समय-अवधि, फिट त्रुटि और आगे के अनुमान की "
                f"दूरी से तय होती है। सेटिंग्स {fc['settings_version']}, अभी स्वतंत्र रन पर सत्यापित नहीं।")
    if intent == "cooling_now":
        if rec["code"] == "HEATING":
            return f"नहीं — हीटर चालू है (बताया गया)। ब्लॉक {T}।"
        if fc.get("direction") == "cooling" and fc.get("available"):
            return f"हाँ — ब्लॉक ठंडा हो रहा है। ब्लॉक {T}; 10 s बाद अनुमानित {_fmt(fc['temperature_in_10_s'], 1)}। {wp}".strip()
        return f"अभी नहीं — तापमान गिर नहीं रहा (शिखर पर या उसके पास)। ब्लॉक {T}। {wp}".strip()
    if intent == "energy":
        e = facts.get("energy_per_pass")
        if not e:
            return "ऊर्जा गणना केवल S355 वेल्डिंग मोड में है।"
        if "unavailable" in e:
            return "ऊर्जा की गणना नहीं हुई: " + " ".join(e["unavailable"])
        return (f"प्रति पास: आर्क ऊर्जा {_fmt(e['arc_energy'], 1)}, हीट इनपुट {_fmt(e['heat_input'], 3)}, अनुमानित ग्रिड "
                f"बिजली {_fmt(e['grid_electricity'], 3)}, अनुमानित CO₂ {_fmt(e['co2'], 3)}। ये दर्ज मानों से गणना किए गए "
                "अनुमान हैं, मापी गई बचत नहीं।")
    if intent == "material":
        rows = "; ".join(f"{c['grade']}: α {_fmt(c['thermal_diffusivity'], 2)}" for c in facts["material_comparison_at_20C"])
        return ("धातुओं में मुख्य अंतर ऊष्मीय विसरणशीलता α = k/(ρ·cp) का है: यह जितनी अधिक हो, गर्मी उतनी तेज़ी से "
                f"फैलती है। 20 °C पर — {rows}।")
    if intent == "forecast":
        if not fc["available"]:
            return f"अभी कोई पूर्वानुमान नहीं ({fc['note']})।"
        return (f"रीडिंग पर वक्र फिट किया गया ({fc['model']})। 5 s बाद अनुमानित तापमान: {_fmt(fc['temperature_in_5_s'], 1)}; "
                f"10 s बाद: {_fmt(fc['temperature_in_10_s'], 1)}। पूर्वानुमान की गुणवत्ता: {fc['quality'].upper()}।")
    if intent == "experimental":
        if bench:
            return _bench_validated(facts, "hi")
        m = facts["material"]
        return (f"{m['grade']}: {m['support_status']}। ठंडा होने का पूर्वानुमान रीडिंग पर ही फिट होता है; उसकी गुणवत्ता "
                "(High/Medium/Low) के मापदंड अभी स्वतंत्र बेंच रन पर जाँचे जाने बाकी हैं।")
    if intent == "summary":
        if bench:
            return _bench_summary(facts, T, "hi")
        lines = [f"मोड: {facts['mode']}। अभी: {T}, स्थिति {rec['status']}।"]
        for h in facts.get("pass_history") or []:
            lines.append(f"पास {h['pass']}: पास से पहले {h.get('temp_before_pass_C')} °C — {h['status_before_pass']}।")
        return " ".join(lines)
    if intent == "unknown":
        return (f"इस प्रश्न का तैयार उत्तर मेरे पास नहीं है (Gemini के बिना मैं इनका उत्तर देता हूँ: {CAN_ANSWER_HI})। "
                f"अभी: स्थिति {rec['status']}, {'ब्लॉक' if bench else 'प्लेट'} {T}।")
    msg = {"WAIT": "रुकें — अभी अगला पास शुरू न करें।", "PREHEAT_REQUIRED": "पहले प्रीहीट करें।",
           "THERMAL_READY": "तापमान सीमा के अंदर है — बाकी WPS नियमों का पालन करें।",
           "ADVISORY_ONLY": "केवल सलाह — इंजीनियर से पूछें।", "DEMO_TARGET_REACHED": "डेमो लक्ष्य पहुँच गया (केवल बेंच)।",
           "INFO_ONLY": "केवल जानकारी — WPS सीमाएँ दर्ज नहीं हैं।", "ARC_ON": "आर्क चालू है।",
           "HEATING": "हीटर चालू है — ठंडा होने का परीक्षण अभी शुरू नहीं हुआ।",
           "NOT_YET": "डेमो लक्ष्य अभी नहीं पहुँचा।"}.get(rec["code"], rec["status"])
    if bench and rec["code"] == "WAIT":
        msg = "रुकें — ब्लॉक अभी डेमो लक्ष्य तक ठंडा नहीं हुआ है (यह बेंच परीक्षण है, वेल्ड नहीं)।"
    if bench and rec["code"] == "INFO_ONLY":
        msg = "केवल जानकारी।"
    if "DEMO" in rec["status"] and not bench:
        msg += " (उदाहरण सीमाएँ — यह WPS नहीं है)"
    extra = ""
    if bench and intent == "wait":
        since = (facts.get("rig_live") or {}).get("time_since_heater_off")
        if since and since.get("value") is not None:
            extra += f" हीटर {_fmt(since)} पहले बंद बताया गया (ऑपरेटर द्वारा)।"
    return f"{msg} तापमान: {T}।" + (f" {wp}" if wp and (rec["code"] in ("WAIT", "HEATING", "NOT_YET") or intent == "wait")
                                    else "") + extra


# --------------------------------------------------------------------------- answering
def system_prompt(mode: str, lang: str) -> str:
    style = "Audience: an engineer (welding or test bench). Be precise and plain."
    language = ("Answer in simple Hindi (Devanagari). Keep numbers in Western digits and units as written in FACTS."
                if lang == "hi" else "Answer in English.")
    return ("You are WeldSense Copilot inside a welding thermal digital twin. You EXPLAIN the FACTS; you never decide. "
            "The status and wait time in FACTS.recommendation were decided by the rule-based engine: repeat them, "
            "do not change them. Never recommend or set any welding parameter (current, voltage, speed, gas) and never "
            "give a value that is not in FACTS. Use ONLY numbers from FACTS, always with their unit; do not compute "
            "new numbers. Say whether a value is measured, simulated, entered or calculated when it matters. If the "
            "answer is not in FACTS, say that WeldSense does not have that data. In bench mode, never call block "
            "temperature an interpass temperature, never say WeldSense can switch anything, and there is no fan in "
            "V1 bench runs. For elapsed or total cooling time use FACTS.cooling_so_far; a 'highest reading in this "
            "recording' is not the run's peak if FACTS.run_so_far has a note saying so. WeldSense does not judge "
            "safety and does not predict HAZ, cracking or hardness. t8/5 is an estimate, never a measurement. "
            f"{style} {language} Under 120 words. No tables.")


def answer(facts: dict, mode: str, question: str, lang: str = "en", api_key: str | None = None, post=None,
           get=None, model: str | None = None) -> dict:
    """Returns {'text', 'source': 'gemini'|'predefined', 'label', 'note'}."""
    fallback = predefined_answer(facts, mode, question, lang)
    pre = {"text": fallback, "source": "predefined", "label": "Predefined answer (from the engine's facts)"}
    if not api_key:
        return {**pre, "note": "Gemini not configured (no API key) — predefined answer."}
    text, info = gm.ask_gemini(facts, system_prompt(mode, lang), question, api_key, post=post, get=get, model=model)
    if text is None or not str(text).strip():
        return {**pre, "note": f"Gemini unavailable ({info}) — predefined answer."}
    problems = check_reply(text, facts, question)
    if problems:
        return {**pre, "note": "Gemini's reply was rejected by the number check (" + "; ".join(problems[:3]) +
                ") — predefined answer shown."}
    return {"text": text, "source": "gemini", "label": f"Gemini explanation ({info})",
            "note": "Every number in this reply passed a quantity-level consistency check against the engine's facts "
                    "(a guardrail, not a guarantee that the explanation is correct)."}


def shift_report(facts: dict) -> str:
    lines = ["# WeldSense report", "", f"- Mode: {facts['mode']}", f"- Data: {facts['data_source']}",
             f"- Status now: {facts['recommendation']['status']} — {facts['recommendation']['reason']}"]
    if facts.get("pass_history"):
        lines += ["", "| Pass | Temp before pass (°C) | Status before pass |", "|---|---|---|"]
        lines += [f"| {h['pass']} | {h.get('temp_before_pass_C')} | {h['status_before_pass']} |" for h in facts["pass_history"]]
    e = facts.get("energy_per_pass")
    if e and "unavailable" not in e:
        lines += ["", "Energy per pass (calculated estimates): " + ", ".join(
            f"{k.replace('_', ' ')} {v['value']} {v['unit']}" for k, v in e.items() if isinstance(v, dict))]
    lines += ["", f"_{facts.get('limitations', facts.get('bench_note', ''))}_"]
    return "\n".join(lines)


def facts_json(facts: dict) -> str:
    return json.dumps(facts, ensure_ascii=False, indent=1)