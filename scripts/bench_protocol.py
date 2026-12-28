"""Bench protocol for the cooling predictor: develop -> freeze -> validate on independent runs.

    python scripts/bench_protocol.py template                       # empty CSV + manifest to fill in
    python scripts/bench_protocol.py develop  data/bench/dev        # try the CURRENT settings on development runs
    python scripts/bench_protocol.py freeze   data/bench/dev        # lock the settings (records the dev files used)
    python scripts/bench_protocol.py validate data/bench/validation # final metrics, independent runs only
    python scripts/bench_protocol.py simulate-example               # SIMULATED example runs to try the pipeline

Each run folder holds CSV logs (columns: time_s, temp_C, heater_on, fan_on) and a manifest runs.json:
    [{"file": "run01.csv", "ambient_C": 27.5, "target_C": 70, "kind": "MEASURED", "notes": "fan off"}]

Evaluation of one run:
  * PRIMARY (run-level, one number per run): a single prediction made at a predefined point — the FIRST prediction
    available at or after settings["evaluation"]["primary_prediction_s_after_peak"] seconds after the PEAK (highest
    5-reading average after the heater-off time; frozen with the settings) — of the time until the block reaches
    target_C, compared with the time the readings actually took (first reading at or below target_C). The peak is
    used, not the heater-off moment: on the real rig the block keeps rising for about 2 minutes after switch-off.
    Across-run statistics use these per-run errors only, so N runs give N independent numbers.
  * SECONDARY: the same comparison every `step` seconds. These repeated checkpoints from one run are NOT
    independent experiments and are reported only as supporting information.
Rules:
  * settings may be changed only while looking at development runs;
  * `freeze` records the settings hash, the SHA-256 CONTENT hash of every development file, and the code version
    (hash of the forecasting/sensing code and this script, plus Python/NumPy/SciPy versions);
  * `validate` is a PHYSICAL bench validation and refuses:
      - unless the settings are frozen and unchanged (settings hash) and the forecasting code is unchanged (code hash);
      - any run whose manifest kind is not MEASURED, or that lacks `recorded_on` (date) and `sensor`;
      - any run without a recorded heater-off time: a VALID heater_on column (every value 1/0 or true/false, with
        an ON-to-OFF transition), or a numeric `heater_off_s` in the manifest that is finite,
        inside the recorded time range and followed by at least MIN_READINGS_AFTER_OFF valid readings. Blank or unrecognised heater_on values
        are UNKNOWN, never OFF. (Development runs without it fall back to the temperature peak; validation never does.)
      - any file inside an example_SIMULATED folder;
      - any file whose CONTENT is identical to a development file (renamed or copied files are caught), to a
        SIMULATED example file, or to another validation file;
      - any file listed for development.
    Limit: the gate relies on the declared provenance plus these checks; it cannot prove that a CSV came from a
    sensor. Keep the raw logs, photos of the rig and the recording notes.
  * `develop` may be run on SIMULATED data to try the pipeline; its output is labelled as a pipeline check, never
    as validation.
  * the reported performance is computed from validation runs only.
Bench runs measure BLOCK temperature: they test the cooling predictor, not welding t8/5, HAZ or interpass.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import platform
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from weldsense import forecast as fc  # noqa: E402
from weldsense.provenance import Kind  # noqa: E402
from weldsense.sensing import CsvReplaySource, QualitySettings, clean, heater_column_status  # noqa: E402

STEP_S = 15.0
FIRST_S = 20.0
CODE_ROOT = Path(__file__).resolve().parents[1]           # the repository whose code is being validated
CODE_FILES = ("weldsense/forecast.py", "weldsense/sensing.py", "scripts/bench_protocol.py")
REQUIRED_MEASURED_FIELDS = ("recorded_on", "sensor")
MIN_READINGS_AFTER_OFF = 10          # a recorded heater_off_s must leave at least this many valid readings after it
_NON_SETTINGS = ("frozen", "frozen_on", "note", "dev_files", "dev_file_sha256", "dev_kinds", "code_version", "hash")


def file_sha256(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def code_version() -> dict:
    h = hashlib.sha256()
    for f in CODE_FILES:
        h.update(f.encode())
        h.update((CODE_ROOT / f).read_bytes())
    import scipy
    return {"code_sha256": h.hexdigest()[:16], "files": list(CODE_FILES), "python": platform.python_version(),
            "numpy": np.__version__, "scipy": scipy.__version__}


def _simulated_example_hashes() -> set[str]:
    base = CODE_ROOT / "data" / "bench" / "example_SIMULATED"
    return {file_sha256(f) for f in base.rglob("*.csv")} if base.exists() else set()


def _rel(p: Path) -> str:
    p = Path(p).resolve()
    try:
        return str(p.relative_to(ROOT))
    except ValueError:
        return str(p)


def _settings_hash(st: dict) -> str:
    core = {k: v for k, v in st.items() if k not in _NON_SETTINGS}
    return hashlib.sha256(json.dumps(core, sort_keys=True).encode()).hexdigest()[:12]


def heater_info(path: Path, item: dict) -> tuple[str, str]:
    """How the heater-off time of a run is known: ('manifest', …) heater_off_s recorded · ('column', …) a VALID
    heater_on column (every value recognised, with an ON-to-OFF transition) · ('none', why). Physical validation
    requires one of the first two; the temperature peak is never used."""
    if item.get("heater_off_s") not in (None, ""):
        if isinstance(item["heater_off_s"], bool):        # JSON true/false would otherwise become 1.0 / 0.0
            return "none", f"heater_off_s {item['heater_off_s']!r} is a boolean, not a timestamp"
        try:
            h = float(item["heater_off_s"])
        except (TypeError, ValueError):
            return "none", f"heater_off_s {item['heater_off_s']!r} is not a number"
        if not np.isfinite(h):
            return "none", f"heater_off_s {item['heater_off_s']!r} is not a finite number"
        good, _ = clean(CsvReplaySource(path).readings(), QualitySettings())   # same quality checks as evaluation
        times = [r.t_s for r in good]
        if not times or not (min(times) < h < max(times)):
            rng = f"{min(times):g}–{max(times):g} s" if times else "no valid readings"
            return "none", f"heater_off_s {h:g} s is outside the recorded time range ({rng})"
        after = sum(t > h for t in times)
        if after < MIN_READINGS_AFTER_OFF:
            return "none", (f"only {after} valid readings after heater_off_s {h:g} s (at least "
                            f"{MIN_READINGS_AFTER_OFF} are needed to evaluate cooling)")
        return "manifest", "heater_off_s recorded in the manifest"
    status, why = heater_column_status(CsvReplaySource(path).readings())
    return ("column", why) if status == "valid" else ("none", why)


def _run_series(path: Path, kind: Kind, heater_off_s: float | None = None):
    rd = CsvReplaySource(path, kind).readings()
    good, _ = clean(rd, QualitySettings())
    t = np.array([r.t_s for r in good])
    T = np.array([r.value_C for r in good])
    if heater_off_s is not None:                                # recorded heater-off timestamp
        act = t < float(heater_off_s)
        return t, T, act, float(heater_off_s)
    act = np.array([r.meta.get("heater_on") is True for r in good])    # blank / unknown is never read as OFF
    if act.any():
        last_on = np.where(act)[0].max()
        t_off = t[last_on + 1] if last_on + 1 < len(t) else None
    else:
        # no heater information: development/pipeline checks only — `validate` refuses such runs
        t_off = t[int(np.argmax(T))]
    return t, T, act, t_off


def _crossing(t, T, t_off, target):
    after = (t >= t_off) & (T <= target)
    return t[np.argmax(after)] if after.any() else None


def evaluate_run(path: Path, ambient: float, target: float, settings: dict, kind: Kind,
                 heater_off_s: float | None = None) -> list[dict]:
    """SECONDARY: repeated checkpoints every STEP_S seconds within one run (not independent)."""
    t, T, act, t_off = _run_series(path, kind, heater_off_s)
    if t_off is None:
        return []
    t_cross = _crossing(t, T, t_off, target)
    if t_cross is None:
        return []
    rows, now = [], t_off + FIRST_S
    while now < t_cross:
        k = t <= now
        f = fc.forecast(t[k], T[k], ambient, target, now, act[k], settings)
        actual = t_cross - now
        if f.available and f.time_to_target_s is not None:
            rows.append({"run": path.name, "elapsed_after_off_s": now - t_off, "predicted_s": f.time_to_target_s,
                         "actual_s": actual, "error_s": f.time_to_target_s - actual,
                         "error_pct": 100 * (f.time_to_target_s - actual) / actual, "quality": f.quality})
        else:
            rows.append({"run": path.name, "elapsed_after_off_s": now - t_off, "predicted_s": None,
                         "actual_s": actual, "quality": "unavailable", "reason": f.reason})
        now += STEP_S
    return rows


def primary_eval_s(settings: dict) -> float:
    return float(settings.get("evaluation", {}).get("primary_prediction_s_after_peak", 300.0))


def _peak_after(t, T, t_off) -> float | None:
    """Time of the highest 5-reading average after the heater-off time (the overshoot peak)."""
    k = np.where(t >= t_off)[0]
    if len(k) < 5:
        return None
    sm = np.convolve(T[k], np.ones(5) / 5, mode="valid")
    return float(t[k[int(np.argmax(sm)) + 2]])


def evaluate_run_primary(path: Path, ambient: float, target: float, settings: dict, kind: Kind,
                         heater_off_s: float | None = None) -> dict:
    """PRIMARY: one prediction per run — the first one available at or after the predefined time after the peak."""
    at = primary_eval_s(settings)
    t, T, act, t_off = _run_series(path, kind, heater_off_s)
    row = {"run": path.name, "prediction_rule": f"first available at or after peak + {at:g} s"}
    if t_off is None:
        return {**row, "outcome": "excluded", "reason": "heater-off point not found"}
    t_pk = _peak_after(t, T, t_off)
    t_cross = _crossing(t, T, t_off, target)
    if t_pk is None or t_cross is None:
        return {**row, "outcome": "excluded", "reason": "target never reached in the log"}
    row.update(heater_off_s=float(t_off), peak_s=t_pk)
    if t_cross <= t_pk + at:
        return {**row, "outcome": "excluded", "reason": "target reached before the evaluation point"}
    last_reason = ""
    for now in t[(t >= t_pk + at) & (t < t_cross)]:          # the readings in time order, as they arrived
        k = t <= now
        f = fc.forecast(t[k], T[k], ambient, target, now, act[k], settings)
        if f.available and f.direction == "cooling" and f.time_to_target_s is not None:
            actual = t_cross - now
            return {**row, "outcome": "predicted", "made_at_s_after_peak": float(now - t_pk),
                    "predicted_s": f.time_to_target_s, "actual_s": actual, "error_s": f.time_to_target_s - actual,
                    "error_pct": 100 * (f.time_to_target_s - actual) / actual, "quality": f.quality}
        last_reason = f.reason
    return {**row, "outcome": "unavailable", "reason": last_reason or "no prediction before the target was reached"}


def summarise_primary(rows: list[dict]) -> dict:
    p = [r for r in rows if r["outcome"] == "predicted"]
    out = {"what": "PRIMARY run-level result: one prediction per run at a predefined point; runs are the independent "
                   "units", "runs_total": len(rows), "runs_predicted": len(p),
           "runs_unavailable": sum(r["outcome"] == "unavailable" for r in rows),
           "runs_excluded": sum(r["outcome"] == "excluded" for r in rows)}
    if p:
        e = np.array([r["error_s"] for r in p])
        pc = np.array([r["error_pct"] for r in p])
        out.update({"MAE_s": float(np.mean(np.abs(e))), "median_abs_error_s": float(np.median(np.abs(e))),
                    "max_abs_error_s": float(np.max(np.abs(e))), "bias_s": float(np.mean(e)),
                    "MAPE_pct": float(np.mean(np.abs(pc))), "max_abs_error_pct": float(np.max(np.abs(pc))),
                    "SD_error_s": float(np.std(e, ddof=1)) if len(e) > 1 else None})
    return out


def summarise(rows: list[dict]) -> dict:
    out = {}
    for level in ("high", "medium", "low", "all"):
        r = [x for x in rows if x.get("predicted_s") is not None and (level == "all" or x["quality"] == level)]
        if not r:
            out[level] = {"n_predictions": 0}
            continue
        e = np.array([x["error_s"] for x in r])
        p = np.array([x["error_pct"] for x in r])
        out[level] = {"n_predictions": len(r), "runs": len({x["run"] for x in r}),
                      "MAE_s": float(np.mean(np.abs(e))), "median_abs_error_s": float(np.median(np.abs(e))),
                      "MAPE_pct": float(np.mean(np.abs(p))), "bias_s": float(np.mean(e)),
                      "share_within_20pct": float(np.mean(np.abs(p) <= 20)),
                      "p90_abs_error_pct": float(np.percentile(np.abs(p), 90))}
    out["unavailable_predictions"] = sum(1 for x in rows if x.get("predicted_s") is None)
    return out


def _manifest(folder: Path) -> list[dict]:
    m = folder / "runs.json"
    if not m.exists():
        raise SystemExit(f"{m} not found — see `python scripts/bench_protocol.py template`")
    return json.loads(m.read_text(encoding="utf-8"))


def _run_folder(folder: Path, settings: dict) -> tuple[list[dict], list[dict]]:
    """(primary run-level rows, secondary checkpoint rows)."""
    prim, rows = [], []
    for item in _manifest(folder):
        hoff = item.get("heater_off_s")
        args = (folder / item["file"], float(item["ambient_C"]), float(item["target_C"]), settings,
                Kind(item.get("kind", "MEASURED")), None if hoff in (None, "") else float(hoff))
        prim.append(evaluate_run_primary(*args))
        rows += evaluate_run(*args)
    return prim, rows


def cmd_develop(folder: Path):
    st = fc.load_settings()
    kinds = sorted({x.get("kind", "MEASURED") for x in _manifest(folder)})
    prim, rows = _run_folder(folder, st)
    label = ("DEVELOPMENT on MEASURED runs (not validation)" if kinds == ["MEASURED"] else
             "PIPELINE CHECK on " + "/".join(kinds) + " data — NOT a validation of any kind")
    print(json.dumps({"label": label, "settings_version": st["version"], "frozen": st["frozen"],
                      "development_runs": str(folder), "data_kinds": kinds,
                      "primary_run_level": summarise_primary(prim),
                      "secondary_checkpoints_not_independent": summarise(rows)}, indent=2))


def cmd_freeze(folder: Path):
    st = fc.load_settings()
    if st.get("frozen"):
        raise SystemExit(f"Settings already frozen on {st['frozen_on']} (version {st['version']}).")
    man = _manifest(folder)
    st["dev_files"] = sorted(_rel(folder / x["file"]) for x in man)
    st["dev_file_sha256"] = sorted(file_sha256(folder / x["file"]) for x in man)
    st["dev_kinds"] = sorted({x.get("kind", "MEASURED") for x in man})
    st["code_version"] = code_version()
    st["frozen"] = True
    st["frozen_on"] = dt.datetime.now().isoformat(timespec="seconds")
    st["hash"] = _settings_hash(st)
    fc.SETTINGS_PATH.write_text(json.dumps(st, indent=2), encoding="utf-8")
    print(f"Frozen: version {st['version']}, settings hash {st['hash']}, code {st['code_version']['code_sha256']}, "
          f"{len(st['dev_files'])} development files recorded by content hash (kinds: {', '.join(st['dev_kinds'])}).")


def cmd_validate(folder: Path):
    st = fc.load_settings()
    if not st.get("frozen"):
        raise SystemExit("Refused: settings are not frozen. Run `freeze` on your development runs first.")
    if _settings_hash(st) != st.get("hash"):
        raise SystemExit("Refused: settings changed after freezing (hash mismatch).")
    if st.get("code_version", {}).get("code_sha256") != code_version()["code_sha256"]:
        raise SystemExit("Refused: forecasting code changed after freezing (code hash mismatch). Re-develop and re-freeze.")
    man = _manifest(folder)
    if not man:
        raise SystemExit("Refused: no validation runs listed.")
    problems = []
    for x in man:
        kind = x.get("kind", "")
        if kind != "MEASURED":
            problems.append(f"{x['file']}: kind is {kind or 'missing'} — physical validation accepts MEASURED runs only")
        missing = [k for k in REQUIRED_MEASURED_FIELDS if not str(x.get(k, "")).strip()]
        if missing:
            problems.append(f"{x['file']}: manifest lacks {', '.join(missing)}")
        hk, hwhy = heater_info(folder / x["file"], x)
        if hk == "none":
            problems.append(f"{x['file']}: {hwhy}, and no valid heater_off_s in the manifest — the heater-off "
                            "time must be recorded, not inferred")
        if "example_SIMULATED" in (folder / x["file"]).resolve().parts:
            problems.append(f"{x['file']}: inside an example_SIMULATED folder")
    if problems:
        raise SystemExit("Refused: not a physical bench-validation set.\n  " + "\n  ".join(problems))
    files = {_rel(folder / x["file"]) for x in man}
    overlap = files & set(st.get("dev_files", []))
    if overlap:
        raise SystemExit(f"Refused: {sorted(overlap)} were used for development.")
    hashes = {x["file"]: file_sha256(folder / x["file"]) for x in man}
    dev_h, sim_h = set(st.get("dev_file_sha256", [])), _simulated_example_hashes()
    same_dev = sorted(f for f, h in hashes.items() if h in dev_h)
    if same_dev:
        raise SystemExit(f"Refused: {same_dev} have the same content as development files (copied or renamed).")
    same_sim = sorted(f for f, h in hashes.items() if h in sim_h)
    if same_sim:
        raise SystemExit(f"Refused: {same_sim} have the same content as SIMULATED example files.")
    if len(set(hashes.values())) < len(hashes):
        raise SystemExit("Refused: two validation files have identical content.")
    prim, rows = _run_folder(folder, st)
    res = {"label": "PHYSICAL bench validation — MEASURED block temperature (cooling predictor only; not t8/5, HAZ "
                    "or weld interpass)",
           "data_kind": "MEASURED", "settings_version": st["version"], "settings_hash": st["hash"],
           "frozen_on": st["frozen_on"], "code_version": st["code_version"], "validated_with": code_version(),
           "development_kinds": st.get("dev_kinds"), "validation_runs": sorted(files),
           "validation_file_sha256": hashes,
           "primary_run_level": summarise_primary(prim), "primary_per_run": prim,
           "secondary_checkpoints_not_independent": summarise(rows), "checkpoint_predictions": rows}
    out = ROOT / "results" / f"bench_validation_{folder.name}.json"
    out.write_text(json.dumps(res, indent=2, default=float), encoding="utf-8")
    _plot(rows, ROOT / "results" / f"fig_bench_validation_{folder.name}.png", folder.name)
    print(json.dumps({k: v for k, v in res.items() if k != "checkpoint_predictions"}, indent=2,
                     default=float))


def _plot(rows, path, title):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    col = {"high": "#1f8a4c", "medium": "#d18b1f", "low": "#b3362a"}
    fig, ax = plt.subplots(figsize=(6.2, 4.6))
    mx = 1.0
    for q, c in col.items():
        r = [x for x in rows if x["quality"] == q]
        if r:
            a, p = [x["actual_s"] for x in r], [x["predicted_s"] for x in r]
            mx = max(mx, max(a), max(p))
            ax.scatter(a, p, s=18, color=c, label=f"{q} ({len(r)})", alpha=0.8)
    ax.plot([0, mx], [0, mx], "k--", lw=0.8)
    ax.set(xlabel="Actual time to target (s)", ylabel="Predicted time to target (s)", title=f"Bench: {title}")
    ax.legend(frameon=False, title="Forecast quality")
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def cmd_template():
    d = ROOT / "data" / "bench"
    d.mkdir(parents=True, exist_ok=True)
    (d / "TEMPLATE_run.csv").write_text("time_s,temp_C,heater_on,fan_on\n", encoding="utf-8")
    (d / "TEMPLATE_runs.json").write_text(json.dumps(
        [{"file": "run01.csv", "ambient_C": 27.5, "target_C": 70, "kind": "MEASURED", "recorded_on": "YYYY-MM-DD",
          "sensor": "K-type thermocouple + MAX6675, ESP32 log",
          "notes": "aluminium block on bricks, heater off at 90 C"}], indent=2), encoding="utf-8")
    print(f"Templates written to {d}. Put development runs in data/bench/dev and validation runs in "
          "data/bench/validation, each with its own runs.json.")


def cmd_simulate_example():
    """SIMULATED runs (not measurements) so the pipeline can be tried without the rig."""
    from weldsense import matdb, sim
    m = matdb.get("S355")
    base = ROOT / "data" / "bench" / "example_SIMULATED"
    for part, seeds in (("dev", range(1, 6)), ("validation", range(101, 111))):
        folder = base / part
        folder.mkdir(parents=True, exist_ok=True)
        man = []
        for s in seeds:
            rng = np.random.default_rng(s)
            amb = float(rng.uniform(24, 33))
            fan = float(rng.uniform(60, 300)) if rng.random() < 0.4 else None
            rd, _ = sim.bench_run(m, block_mm=(100, 60, float(rng.uniform(20, 30))), T_amb=amb,
                                  heat_to_C=float(rng.uniform(230, 280)), record_s=2400,
                                  fan_on_at_s=None, s=sim.SimSettings(seed=s, noise_sd_C=float(rng.uniform(0.2, 0.8))))
            off = next(r.t_s for r in rd if not r.meta["heater_on"])
            if fan is not None:
                rd, _ = sim.bench_run(m, block_mm=(100, 60, 25), T_amb=amb, heat_to_C=250, record_s=2400,
                                      fan_on_at_s=off + fan, s=sim.SimSettings(seed=s))
            f = folder / f"sim_run_{s:03d}.csv"
            with open(f, "w", encoding="utf-8") as fh:
                fh.write("time_s,temp_C,heater_on,fan_on\n")
                for r in rd:
                    fh.write(f"{r.t_s},{'' if r.value_C is None else r.value_C},{int(r.meta['heater_on'])},"
                             f"{int(r.meta['fan_on'])}\n")
            man.append({"file": f.name, "ambient_C": round(amb, 1), "target_C": 150, "kind": "SIMULATED",
                        "notes": "SIMULATED example run — not a measurement" + (f"; fan on {fan:.0f} s after heater off"
                                                                                if fan else "")})
        (folder / "runs.json").write_text(json.dumps(man, indent=2), encoding="utf-8")
    print(f"SIMULATED example runs written to {base} (dev: 5 runs, validation: 10 runs).")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    cmd = sys.argv[1]
    if cmd == "template":
        cmd_template()
    elif cmd == "simulate-example":
        cmd_simulate_example()
    elif cmd in ("develop", "freeze", "validate"):
        if len(sys.argv) < 3:
            raise SystemExit(f"usage: bench_protocol.py {cmd} <run folder>")
        {"develop": cmd_develop, "freeze": cmd_freeze, "validate": cmd_validate}[cmd](Path(sys.argv[2]).resolve())
    else:
        raise SystemExit(__doc__)
