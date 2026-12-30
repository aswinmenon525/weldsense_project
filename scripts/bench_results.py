"""Recalculate the bench results quoted in the README from the two full recordings in data/bench/live.

    python scripts/bench_results.py          (about a minute)

Writes results/bench_runs_summary.json and results/fig_bench_runs.png. The forecaster and its settings are used exactly
as they are; nothing is tuned here.

  * Checkpoint: ONE prediction per run, 300 s after the temperature peak (the rule in config/forecast_settings.json).
  * Repeated updates: a new prediction every 3 s, from the first one available after heater-off until the block reaches
    the target. These are repeated observations inside two recordings, NOT independent trials.
  * Baseline: a straight line fitted to the same last 180 s of readings and extended to the target, at the same moments.

This is development evidence on a heated aluminium block. It is not a validation (settings are not frozen; see
scripts/bench_protocol.py) and it says nothing about real welds, productivity or energy.
"""
from __future__ import annotations

import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import bench_protocol as bp  # noqa: E402
from weldsense import forecast as fc  # noqa: E402
from weldsense.provenance import Kind  # noqa: E402

LIVE = ROOT / "data" / "bench" / "live"
RUNS = {"run_20261217_111145.csv": "17 Dec 2026", "run_20261218_162238.csv": "18 Dec 2026"}
STEP_S, FIRST_S, PARTS = 3.0, 20.0, 3


def series(name: str):
    item = next(m for m in json.loads((LIVE / "runs.json").read_text(encoding="utf-8")) if m["file"] == name)
    t, T, active, off = bp._run_series(LIVE / name, Kind.MEASURED)
    ambient, target = float(item["ambient_C"]), float(item["target_C"])
    peak = bp._peak_after(t, T, off)
    return t, T, active, off, peak, bp._crossing(t, T, peak, target), ambient, target


def updates(job) -> list[tuple[float, float, float]]:
    """(time, WeldSense error, straight-line error) in seconds; positive = predicted too late."""
    name, part = job
    st = fc.load_settings()
    w = st["window_s"]
    t, T, active, off, _, reached, ambient, target = series(name)
    out = []
    for now in np.arange(off + FIRST_S, reached, STEP_S)[part::PARTS]:
        k = (t <= now) & (t >= now - 2 * w)            # the forecast itself only uses the last window_s seconds
        f = fc.forecast(t[k], T[k], ambient, target, now, active[k], st)
        if not (f.available and f.direction == "cooling" and f.time_to_target_s is not None):
            continue
        k = (t <= now) & (t >= now - w)
        slope, level = np.polyfit(t[k] - now, T[k], 1)
        line = (target - level) / slope if slope < 0 else np.nan
        out.append((float(now), f.time_to_target_s - (reached - now), line - (reached - now)))
    return out


def describe(e: np.ndarray) -> dict:
    e = e[np.isfinite(e)]
    return {"mean_abs_error_s": round(float(np.abs(e).mean()), 1), "worst_abs_error_s": round(float(np.abs(e).max()), 1),
            "share_within_120_s": round(float(np.mean(np.abs(e) <= 120)), 3),
            "mean_offset_s": round(float(e.mean()), 1), "share_too_early": round(float(np.mean(e < 0)), 3),
            "earliest_by_s": round(float(max(0.0, -e.min())), 1)}


def main() -> dict:
    st = fc.load_settings()
    res = {"what": "Development evidence: two recordings of a heated aluminium block. NOT a validation and NOT a weld.",
           "settings_version": st["version"], "settings_frozen": bool(st["frozen"]), "runs": {}}
    curves = {}
    with ProcessPoolExecutor(PARTS) as pool:
        for name, date in RUNS.items():
            t, T, _, off, peak, reached, ambient, target = series(name)
            one = bp.evaluate_run_primary(LIVE / name, ambient, target, st, Kind.MEASURED)
            rows = sorted(sum(pool.map(updates, [(name, p) for p in range(PARTS)]), []))
            now, ws, line = np.array(rows).T
            curves[date] = ((now - off) / 60, ws / 60, line / 60)
            a, b = describe(ws), describe(line)
            res["runs"][date] = {
                "file": name, "valid_readings": len(t), "duration_s": round(float(t[-1] - t[0]), 1),
                "ambient_C": ambient, "target_C": target,
                "temperature_when_heater_off_C": float(T[t <= off][-1]), "peak_C": float(T.max()),
                "checkpoint_300_s_after_peak": {
                    "predicted_s": round(one["predicted_s"], 1), "actual_s": round(float(one["actual_s"]), 1),
                    "error_s": round(float(one["error_s"]), 1), "error_pct": round(float(one["error_pct"]), 1),
                    "forecast_quality": one["quality"].upper()},
                "repeated_updates_not_independent": {
                    "every_s": STEP_S, "n": len(rows), "first_made_s_before_target": round(float(reached - now[0]), 1),
                    "weldsense": a, "straight_line_baseline": b,
                    "error_lower_than_baseline_pct": round(100 * (1 - a["mean_abs_error_s"] / b["mean_abs_error_s"]))}}
    (ROOT / "results" / "bench_runs_summary.json").write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
    figure(curves)
    return res


def figure(curves: dict) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    ink, muted = "#0b0b0b", "#52514e"
    plt.rcParams.update({"font.size": 10, "text.color": ink, "axes.labelcolor": muted, "xtick.color": muted,
                         "ytick.color": muted, "axes.edgecolor": "#c3c2b7"})
    fig, axes = plt.subplots(1, 2, figsize=(11, 4.4), sharey=True, facecolor="#ffffff")
    for ax, (date, (x, ws, line)) in zip(axes, curves.items()):
        ax.set_facecolor("#ffffff")
        ax.axhspan(-2, 2, color="#e1e0d9", alpha=0.55, lw=0)
        ax.axhline(0, color="#898781", lw=1)
        ax.plot(x, ws, color="#257de0", lw=2, label="WeldSense")
        ax.plot(x, line, color="#f47230", lw=2, label="Straight-line baseline")
        ax.set_title(f"{date} (aluminium block, target 70 °C)", loc="left", fontsize=11, color=ink)
        ax.set_xlabel("Minutes after heater-off")
        ax.spines[["top", "right"]].set_visible(False)
        ax.margins(x=0.02)
    axes[0].set_ylabel("Error in predicted wait (minutes)\nbelow 0 = too early, above 0 = too late")
    axes[0].text(0.985, 2.1, "grey band: within 2 minutes", transform=axes[0].get_yaxis_transform(), ha="right",
                 va="bottom", fontsize=9, color=muted)
    axes[1].legend(frameon=False, loc="upper right")
    fig.tight_layout()
    fig.savefig(ROOT / "results" / "fig_bench_runs.png", dpi=160)
    plt.close(fig)


if __name__ == "__main__":
    print(json.dumps(main(), indent=2))
