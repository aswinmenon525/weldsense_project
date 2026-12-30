"""Published t8/5 data (data/literature): Brätz 2023 (17 reported MEAN conditions), Ren 2026 (3 conditions,
t8/5 DERIVED from reported mean pyrometer cooling rates), Rogalski 2023 (12 underwater conditions, out of domain).

Nothing here is tuned: the CSV values are copied from the papers (see data/literature/SOURCES.md)
and every derived number (t8/5 from a cooling rate, the error spread) is computed in this file.
"""
from __future__ import annotations

import math
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

DATA = Path(__file__).resolve().parent.parent / "data" / "literature"
# Thermal efficiency is NOT fixed here: 0.85 (EN 1011-2 Annex D, primary) or 0.80 (EN 1011-1, sensitivity).
# heat_input() applies whichever value the caller passes, so one
# consistent convention is used for every dataset whose energy is given WITHOUT efficiency.
#
# Joint configuration per dataset (EN 1011-2 Table D.1), with verification status:
JOINT = {
    "Brätz 2023": ("butt_between_runs", "provisional",
                   "paper: multi-pass MAG butt welds (single-/double-V), t8/5 by IR camera 'on the solidified weld "
                   "beads'; which beads is not stated (root not distinguished)"),
    "Ren 2026": ("pending", "pending", "joint configuration not yet checked in the paper"),
    "Rogalski 2023": ("bead_on_plate", "provisional", "paper: bead-on-plate welds (underwater local dry cavity)"),
}


@lru_cache(maxsize=1)
def measured_t85() -> pd.DataFrame:
    """All published conditions in one table: thickness, preheat, heat input Q (kJ/mm, incl. efficiency),
    measured t8/5, and whether the condition is inside WeldSense's domain (welding in air)."""
    b = pd.read_csv(DATA / "braetz2023_t85.csv")
    b = pd.DataFrame({
        "source": "Brätz 2023", "group": b.setup_group, "thickness_mm": b.thickness_mm,
        "T0_C": b.preheat_C, "arc_energy_kJ_mm": b.arc_energy_kJ_mm, "Q_given_kJ_mm": np.nan,
        "t85_measured_s": b.t85_measured_s, "in_domain": True,
        "note": b.filler + ", " + b.arc_type,
        "value_type": "PUBLISHED mean (Table 3, IR camera on solidified bead, averaged over multi-pass samples)",
    })
    r = pd.read_csv(DATA / "ren2026_fillpass.csv")
    r = pd.DataFrame({
        "source": "Ren 2026", "group": r.setup_group, "thickness_mm": r.thickness_mm,
        "T0_C": (r.interpass_low_C + r.interpass_high_C) / 2,
        # arc energy per length = P / v; the paper's own efficiency (0.88, its Eq. 6) is NOT applied, so that the
        # same efficiency convention is used for every dataset
        "arc_energy_kJ_mm": r.power_kW / r.travel_speed_mm_s, "Q_given_kJ_mm": np.nan,
        "t85_measured_s": 300.0 / r.cr85_measured_C_s,      # t8/5 = (800-500) / mean cooling rate
        "in_domain": True,
        "note": "label " + r.heat_input_label_kJ_mm.astype(str) + " kJ/mm, pyrometer",
        "value_type": "DERIVED: 300 / published mean cooling rate (Sect. 4.1, two-colour pyrometer, bead surface)",
    })
    u = pd.read_csv(DATA / "rogalski2023_underwater.csv")
    u = pd.DataFrame({
        "source": "Rogalski 2023", "group": u.setup_group, "thickness_mm": u.thickness_mm,
        "T0_C": u.water_C, "arc_energy_kJ_mm": np.nan, "Q_given_kJ_mm": u.heat_input_kJ_mm,
        "t85_measured_s": u.t85_mean_s,
        "in_domain": False, "note": "underwater local dry cavity, thermocouples",
        "value_type": "PUBLISHED mean of 3-7 thermocouple readings (Table 6), underwater",
    })
    d = pd.concat([b, r, u], ignore_index=True)
    d["joint_type"] = d.source.map(lambda x: JOINT[x][0])
    d["joint_status"] = d.source.map(lambda x: JOINT[x][1])
    return d


def heat_input(d: pd.DataFrame, eta: float) -> np.ndarray:
    """Q (kJ/mm): eta x arc energy where the paper gives energy WITHOUT efficiency; Rogalski's heat input is used
    as given (it already includes an efficiency), so eta does not apply to it."""
    return np.where(d.arc_energy_kJ_mm.notna(), eta * d.arc_energy_kJ_mm, d.Q_given_kJ_mm)


@lru_cache(maxsize=1)
def en1011_error_spread(eta: float = 0.8) -> dict:
    """Error of EN 1011-2 against the in-domain measurements, as log(measured / predicted).

    Split into a systematic part shared by conditions of the same setup (between groups) and a random part
    (within groups), using a one-way random-effects estimate. Not used by V1 (kept for reference; bead-on-plate factors).
    """
    from .physics import en1011_t85
    d = measured_t85()
    d = d[d.in_domain].copy()
    d["log_ratio"] = np.log(d.t85_measured_s / [en1011_t85(q, t, T0) for q, t, T0 in
                                               zip(heat_input(d, eta), d.thickness_mm, d.T0_C)])
    g = d.groupby("group").log_ratio
    n_i, means = g.size(), g.mean()
    k, N = len(n_i), len(d)
    ss_w = float(((d.log_ratio - d.group.map(means)) ** 2).sum())
    ms_w = ss_w / (N - k)
    grand = float(d.log_ratio.mean())
    ms_b = float((n_i * (means - grand) ** 2).sum() / (k - 1))
    n0 = (N - (n_i ** 2).sum() / N) / (k - 1)
    var_b = max(0.0, (ms_b - ms_w) / n0)
    return {"n": N, "groups": k, "bias_log": grand, "sd_between": math.sqrt(var_b),
            "sd_within": math.sqrt(ms_w), "sd_total": float(d.log_ratio.std(ddof=1))}
