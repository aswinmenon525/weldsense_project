"""Benchmark the t8/5 estimate (EN 1011-2) against published data — reported PER PAPER.

    python scripts/validate_literature.py

What this is: a comparison of a calculated estimate with published mean values. It is NOT a validation of
WeldSense on our own welds, and the mean absolute percentage error (MAPE) of a dataset is NOT an error band
for an individual estimate.

Data (data/literature/, values copied unchanged; sources in SOURCES.md):
  * Brätz 2023 — 17 reported MEAN conditions (Table 3), not 17 individual welds.
  * Ren 2026  — 3 conditions; t8/5 DERIVED as 300 / reported mean cooling rate (bead-surface pyrometer).
  * Rogalski 2023 — 12 underwater conditions: a different environment, reported separately, never pooled.

CONVENTIONS (config/en1011_conventions.json) — NOT chosen by comparing errors:
  * MAG thermal efficiency: 0.85 = EN 1011-2:2001+A1:2003 Annex D p. 44 (MAG, process 135) — the convention of the
    formula, checked in the standard text by a team reviewer; PRIMARY. 0.80 = EN 1011-1:2009 Table 1 — a different
    standard's convention, kept as a SENSITIVITY case. Applied to every dataset that gives energy WITHOUT efficiency
    (Brätz, Ren); Rogalski's heat input is used as given.
  * Shape factors F2 = F3: 1.0 (bead on plate) and 0.9 (EN 1011-2 Table D.1, runs between runs in butt welds) —
    PROVISIONAL. Applicable configuration per dataset: Brätz butt_between_runs (provisional), Ren PENDING,
    Rogalski bead_on_plate (provisional).
  All four efficiency x factor combinations are computed and reported as a sensitivity analysis.
  PRIMARY result = eta 0.85 with each dataset's applicable Table D.1 configuration. It is still PROVISIONAL because
  the butt-weld factor and Brätz's configuration are not yet confirmed; Ren has no primary result (pending).

Also reported: the 'self-calibration' idea (scale EN 1011-2 by the median measured/predicted ratio of OTHER
conditions) under four cross-validation schemes. It does not improve the estimate under the stricter schemes,
so WeldSense V1 does not use it.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from weldsense import physics as ph  # noqa: E402
from weldsense.literature import JOINT, heat_input, measured_t85  # noqa: E402

OUT = ROOT / "results"
OUT.mkdir(exist_ok=True)


def stats(pred, meas) -> dict:
    pred, meas = np.asarray(pred, float), np.asarray(meas, float)
    e = pred - meas
    pe = 100 * e / meas
    return {"n": int(len(meas)), "MAPE_pct": float(np.mean(np.abs(pe))), "median_APE_pct": float(np.median(np.abs(pe))),
            "max_APE_pct": float(np.max(np.abs(pe))), "bias_pct": float(np.mean(pe)),
            "MAE_s": float(np.mean(np.abs(e))), "share_within_20pct": float(np.mean(np.abs(pe) <= 20))}


def calibrated(d: pd.DataFrame, scheme: str) -> np.ndarray:
    """EN 1011-2 x median(measured/predicted) of the training rows chosen by the scheme."""
    out = []
    for i in d.index:
        if scheme == "within_setup_group":
            tr = d[(d.group == d.group[i]) & (d.index != i)]
        elif scheme == "any_other_condition":
            tr = d[d.index != i]
        elif scheme == "leave_setup_group_out":
            tr = d[d.group != d.group[i]]
        elif scheme == "leave_paper_out":
            tr = d[d.source != d.source[i]]
        else:
            raise ValueError(scheme)
        out.append(d.en1011_s[i] * float(np.median(tr.t85_measured_s / tr.en1011_s)) if len(tr) else np.nan)
    return np.array(out)


ETAS = (0.80, 0.85)
PRIMARY_ETA = 0.85          # EN 1011-2 Annex D (MAG 135): the formula's own convention — chosen from the text, not by error
FACTORS = {"F=1.0 (bead on plate)": 1.0, "F=0.9 (butt, between runs)": 0.9}
APPLICABLE_F = {"Brätz 2023": 0.9, "Rogalski 2023": 1.0, "Ren 2026": None}   # None = pending verification
SCHEMES = ("within_setup_group", "any_other_condition", "leave_setup_group_out", "leave_paper_out")


def combo_name(eta, fname):
    return f"eta={eta:.2f}, {fname}"


def run() -> dict:
    base = measured_t85().copy()
    ind0 = base[base.in_domain].reset_index(drop=True)
    ood0 = base[~base.in_domain].reset_index(drop=True)
    res = {"what_this_is": "SENSITIVITY ANALYSIS of the EN 1011-2 t8/5 estimate against PUBLISHED mean values (and 3 "
                           "DERIVED values), for every combination of the MAG thermal-efficiency convention and the "
                           "Table D.1 shape factor. MAPE is an average over a dataset, not an error band for one "
                           "estimate. PROVISIONAL: no final accuracy claim until the conventions are verified.",
           "conventions": {
               "thermal_efficiency_MAG": {"values": list(ETAS), "primary": PRIMARY_ETA,
                                          "status": "0.85 checked in EN 1011-2:2001+A1:2003 Annex D p. 44 (MAG 135) "
                                                    "by a team reviewer; 0.80 = EN 1011-1:2009 Table 1, sensitivity case",
                                          "selection_rule": "primary = the convention of the EN 1011-2 formula; not "
                                                            "selected by MAPE; configurable"},
               "shape_factors": {"values": FACTORS, "status": "provisional (Table D.1 values as commonly published)"},
               "dataset_joint_configuration": {k: {"joint_type": v[0], "status": v[1], "basis": v[2],
                                                   "applicable_F": APPLICABLE_F[k]} for k, v in JOINT.items()},
               "efficiency_application": "eta applied to Brätz arc energy (given without efficiency, ISO/TR 18491) "
                                         "and to Ren arc energy P/v (the paper's own eta 0.88 is not used, for one "
                                         "consistent convention); Rogalski heat input used as given."},
           "primary": {}, "sensitivity": {"combinations": {}, "per_paper_MAPE_range_pct": {}},
           "rogalski_underwater_separate": {}, "preheat_observation": {}}
    rows = []
    for eta in ETAS:
        for fname, F in FACTORS.items():
            d = ind0.copy()
            d["Q_kJ_mm"] = heat_input(d, eta)
            d["en1011_s"] = [ph.en1011_t85(q, t, T0, F, F) for q, t, T0 in zip(d.Q_kJ_mm, d.thickness_mm, d.T0_C)]
            c = {"eta": eta, "F2_F3": F, "per_paper": {}, "by_thickness_brätz": {}, "self_calibration": {}}
            for src, g in d.groupby("source"):
                c["per_paper"][src] = stats(g.en1011_s, g.t85_measured_s)
                c["per_paper"][src]["is_applicable_configuration"] = (
                    "pending verification" if APPLICABLE_F[src] is None else bool(APPLICABLE_F[src] == F))
                rows.append({"eta": eta, "F": F, "paper": src, **{k: v for k, v in c["per_paper"][src].items()}})
            for t, g in d[d.source == "Brätz 2023"].groupby("thickness_mm"):
                c["by_thickness_brätz"][f"{t:g} mm"] = stats(g.en1011_s, g.t85_measured_s)
            raw = stats(d.en1011_s, d.t85_measured_s)
            c["self_calibration"]["raw_EN1011_all_in_air"] = raw
            better = []
            for scheme in SCHEMES:
                p_ = calibrated(d, scheme)
                c["self_calibration"][scheme] = stats(p_, d.t85_measured_s)
                if c["self_calibration"][scheme]["MAPE_pct"] < raw["MAPE_pct"]:
                    better.append(scheme)
            c["self_calibration"]["schemes_better_than_raw"] = better
            res["sensitivity"]["combinations"][combo_name(eta, fname)] = c
            if eta == ETAS[0] and F == 1.0:
                keep_ind = d
    for src in ind0.source.unique():
        m = [c["per_paper"][src]["MAPE_pct"] for c in res["sensitivity"]["combinations"].values()]
        status = ("PROVISIONAL — joint factor / configuration not yet confirmed" if src == "Brätz 2023"
                  else "PROVISIONAL — joint configuration pending; t8/5 derived from mean cooling rates")
        res["sensitivity"]["per_paper_MAPE_range_pct"][src] = {"min": float(min(m)), "max": float(max(m)),
                                                                "n": int((ind0.source == src).sum()), "status": status}
    for src in ind0.source.unique():
        F = APPLICABLE_F[src]
        if F is None:
            res["primary"][src] = {"available": False, "reason": "joint configuration pending verification"}
            continue
        fname = next(k for k, v in FACTORS.items() if v == F)
        x = res["sensitivity"]["combinations"][combo_name(PRIMARY_ETA, fname)]["per_paper"][src]
        res["primary"][src] = {"available": True, "eta": PRIMARY_ETA, "F2_F3": F, **x,
                               "status": "PROVISIONAL — eta checked (Annex D); Table D.1 butt factor and this "
                                         "dataset's configuration not yet confirmed"}
    sc_all = {k: c["self_calibration"]["schemes_better_than_raw"] for k, c in res["sensitivity"]["combinations"].items()}
    res["self_calibration_conclusion"] = {
        "schemes_better_than_raw_per_combination": sc_all,
        "statement": ("Self-calibration improves on raw EN 1011-2 only under: "
                      + "; ".join(f"{k}: {', '.join(v) or 'none'}" for k, v in sc_all.items())
                      + ". It is not used in WeldSense V1.")}
    o = ood0.copy()
    o["en1011_s"] = [ph.en1011_t85(q, t, T0, 1.0, 1.0) for q, t, T0 in zip(heat_input(o, ETAS[0]), o.thickness_mm, o.T0_C)]
    res["rogalski_underwater_separate"] = {
        "value_type": o.value_type.iloc[0], "configuration": "bead on plate, F = 1.0 (provisional)",
        "efficiency": "heat input used as given — the efficiency convention does not apply",
        "EN 1011-2": stats(o.en1011_s, o.t85_measured_s),
        "note": "Underwater local-dry-cavity welding cools far faster than welding in air; EN 1011-2 is not "
                "intended for it. Shown only to illustrate the limits of the formula."}
    bz = pd.read_csv(ROOT / "data/literature/braetz2023_t85.csv")
    i, j = 3, 4
    res["preheat_observation"] = {
        "rows": [int(i), int(j)],
        "row_a": f"{bz.hss_joined[i]}, solid wire, 10 mm, target 12 s, preheat {bz.preheat_C[i]} °C, "
                 f"E {bz.arc_energy_kJ_mm[i]} kJ/mm -> {bz.t85_measured_s[i]} s",
        "row_b": f"{bz.hss_joined[j]}, solid wire, 10 mm, target 12 s, preheat {bz.preheat_C[j]} °C, "
                 f"E {bz.arc_energy_kJ_mm[j]} kJ/mm -> {bz.t85_measured_s[j]} s",
        "statement": "Observed trend only: the higher-preheat condition reached a longer mean t8/5 despite lower arc "
                     "energy. The two conditions also differ in steel grade and arc energy, so this does not isolate "
                     "the effect of preheat. The preheat effect itself is built into EN 1011-2 (T0 term).",
        "excluded_pairs": "Other preheat pairs in Table 3 differ in target t8/5 (5 s vs 8 s), arc type and grade; "
                          "they are not used."}
    (OUT / "literature_validation.json").write_text(json.dumps(res, indent=2, default=float, ensure_ascii=False),
                                                    encoding="utf-8")
    pd.DataFrame(rows).to_csv(OUT / "literature_sensitivity.csv", index=False)
    pd.concat([keep_ind, ood0]).drop(columns=["en1011_s", "Q_kJ_mm"], errors="ignore").to_csv(
        OUT / "literature_validation.csv", index=False)
    figure(res)
    return res


def figure(res):
    plt.rcParams.update({"font.size": 10, "axes.spines.top": False, "axes.spines.right": False})
    fig, ax = plt.subplots(1, 2, figsize=(12.5, 4.8))
    combos = list(res["sensitivity"]["combinations"])
    short = [c.replace("eta=", "η ").replace(" (bead on plate)", "\nbead on plate").replace(" (butt, between runs)",
             "\nbutt between runs") for c in combos]
    x = np.arange(len(combos))
    for k, (src, col) in enumerate((("Brätz 2023", "#1f6f8b"), ("Ren 2026", "#c4622d"))):
        vals = [res["sensitivity"]["combinations"][c]["per_paper"][src]["MAPE_pct"] for c in combos]
        bars = ax[0].bar(x + (k - 0.5) * 0.38, vals, 0.38, color=col,
                         label=src + (" (17 reported means)" if k == 0 else " (3 derived values; joint config pending)"))
        for bb, v in zip(bars, vals):
            ax[0].text(bb.get_x() + bb.get_width() / 2, v + 0.4, f"{v:.1f}", ha="center", fontsize=8)
    ax[0].set_xticks(x, short, fontsize=8)
    ax[0].set(ylabel="MAPE (%)", title="EN 1011-2 vs published data: sensitivity to conventions\n(primary: η 0.85, "
              "Annex D; PROVISIONAL — joint factors not yet confirmed)")
    ax[0].legend(frameon=False, fontsize=8, loc="upper left")
    names = ["raw"] + [s_.replace("_", " ") for s_ in SCHEMES]
    for k, c in enumerate(combos):
        sc = res["sensitivity"]["combinations"][c]["self_calibration"]
        vals = [sc["raw_EN1011_all_in_air"]["MAPE_pct"]] + [sc[s_]["MAPE_pct"] for s_ in SCHEMES]
        ax[1].plot(names, vals, marker="o", label=short[k].replace("\n", ", "))
    ax[1].set(ylabel="MAPE, 20 in-air conditions (%)", title="'Self-calibration' (not used in V1), per convention")
    ax[1].tick_params(axis="x", labelsize=8, rotation=15)
    ax[1].legend(frameon=False, fontsize=7)
    fig.tight_layout()
    fig.savefig(OUT / "fig_literature_per_paper.png", dpi=160)
    plt.close(fig)


if __name__ == "__main__":
    r = run()
    out = {"conventions_status": "eta 0.85 (EN 1011-2 Annex D) primary; 0.80 (EN 1011-1) sensitivity; Table D.1 "
                                 "butt factor and Brätz configuration provisional; Ren configuration pending",
           "PRIMARY_provisional": {p: (round(v["MAPE_pct"], 1) if v["available"] else v["reason"])
                                   for p, v in r["primary"].items()},
           "MAPE_pct_per_combination": {c: {p: round(v["MAPE_pct"], 1) for p, v in d["per_paper"].items()}
                                        for c, d in r["sensitivity"]["combinations"].items()},
           "bias_pct_per_combination": {c: {p: round(v["bias_pct"], 1) for p, v in d["per_paper"].items()}
                                        for c, d in r["sensitivity"]["combinations"].items()},
           "self_calibration": r["self_calibration_conclusion"]["statement"],
           "rogalski_EN1011_MAPE_pct": round(r["rogalski_underwater_separate"]["EN 1011-2"]["MAPE_pct"], 1)}
    print(json.dumps(out, indent=2, ensure_ascii=False))
