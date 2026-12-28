"""t8/5 estimate for the NEXT welding pass (information only — never part of the thermal status).

S355 (ferritic): EN 1011-2 Annex D (constants as commonly published; check against your copy of the standard).
  This is the ONLY t8/5 result shown as a t8/5 estimate. Conventions (Table D.1 shape factors, MAG thermal
  efficiency) come from config/en1011_conventions.json, each with a verification status.
  thin  (2-D heat flow): t8/5 = (4300 - 4.3 T0) * 1e5 * Q^2/d^2 * [1/(500-T0)^2 - 1/(800-T0)^2] * F2
  thick (3-D heat flow): t8/5 = (6700 - 5 T0) * Q * [1/(500-T0) - 1/(800-T0)] * F3
  The larger of the two governs. Q heat input in kJ/mm (thermal efficiency included), d in mm, T0 in C.
AISI 304: NOT a t8/5 result. Shown only as experimental thermal modelling (Rosenthal thin/thick plate solution
  with properties from the material database), flagged experimental=True.
6061-T6: not applicable (no aluminium model).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from . import physics as ph
from .materials import Material as PhysMaterial
from .matdb import Material

ROOT = Path(__file__).resolve().parent.parent
LIT_RESULTS = ROOT / "results" / "literature_validation.json"
CONVENTIONS = ROOT / "config" / "en1011_conventions.json"


def conventions() -> dict:
    return json.loads(CONVENTIONS.read_text(encoding="utf-8"))


def joint_factors(joint_key: str, F2_user: float | None = None) -> tuple[float, float, str, str]:
    """(F2, F3, label, verification_status) for a Table D.1 joint configuration. A configuration that gives
    F2 as a range (T-joint fillet) needs F2_user inside that range; anything else raises ValueError."""
    jt = conventions()["joint_types"]
    if joint_key not in jt or joint_key.startswith("_"):
        raise ValueError(f"unknown joint type {joint_key!r}")
    j = jt[joint_key]
    if "F2_range" in j:
        lo, hi = j["F2_range"]
        if F2_user is None or not (lo <= F2_user <= hi):
            raise ValueError(f"{j['label']}: enter F2 between {lo} and {hi} (EN 1011-2 Table D.1)")
        F2 = float(F2_user)
    else:
        F2 = float(j["F2"])
    return F2, float(j["F3"]), j["label"], j["verification_status"]


@dataclass
class T85Result:
    applicable: bool
    method: str = ""
    t85_s: float | None = None
    branch: str = ""                       # "2-D (thin)" / "3-D (thick)"
    inputs: dict = field(default_factory=dict)
    assumptions: list[str] = field(default_factory=list)
    benchmark: dict = field(default_factory=dict)   # per-paper error RANGE over the convention sensitivity analysis
    range_note: str = ""                   # only if the user entered a t8/5 range
    reason: str = ""
    experimental: bool = False             # True: experimental thermal modelling, NOT an authoritative t8/5 result


def _benchmark() -> dict:
    """Per paper: the MAPE range over the four efficiency/shape-factor combinations (PROVISIONAL — not a final
    accuracy claim until the standard conventions and dataset configurations are verified)."""
    try:
        lv = json.loads(LIT_RESULTS.read_text(encoding="utf-8"))
        rng = lv.get("sensitivity", {}).get("per_paper_MAPE_range_pct", {})
        prim = lv.get("primary", {})
        return {k: {**v, "primary": (prim.get(k, {}).get("MAPE_pct") if prim.get(k, {}).get("available") else None)}
                for k, v in rng.items()}
    except Exception:  # noqa: BLE001
        return {}


def _en1011(Q, d, T0, F2, F3):
    thin = ph.en1011_t85_thin(Q, d, T0, F2)
    thick = ph.en1011_t85_thick(Q, T0, F3)
    return (thin, "2-D (thin plate)") if thin >= thick else (thick, "3-D (thick plate)")


def _T0_for(t_goal, Q, d, F2, F3, lo=-20.0, hi=480.0):
    """Plate temperature at which the EN 1011-2 t8/5 equals t_goal (t8/5 increases with T0)."""
    f = lambda T0: _en1011(Q, d, T0, F2, F3)[0] - t_goal  # noqa: E731
    if f(lo) > 0 or f(hi) < 0:
        return None
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        if f(mid) > 0:
            hi = mid
        else:
            lo = mid
    return 0.5 * (lo + hi)


def estimate(mat: Material, Q_kJ_mm: float | None, d_mm: float, T0_C: float | None, F2: float = 1.0,
             F3: float = 1.0, t85_range: tuple[float, float] | None = None, joint_label: str = "",
             eta_thermal: float | None = None, T0_note: str = "", unavailable_reason: str = "") -> T85Result:
    """T0_C must be a valid PRE-PASS (interpass) plate temperature at a stated measurement location; the caller
    passes T0_C=None with unavailable_reason when there is none (e.g. the arc is on)."""
    if mat.raw.get("t85_model") is None:
        return T85Result(False, reason=f"t8/5 is not applicable to {mat.name} (no model for this material).")
    if T0_C is None:
        return T85Result(False, reason=unavailable_reason or "no valid pre-pass plate temperature")
    if Q_kJ_mm is None:
        return T85Result(False, reason="needs complete, consistent welding inputs (see the Energy tab)")
    if T0_C >= 480:
        return T85Result(False, reason="plate temperature too high for the t8/5 relations (≥ 480 °C)")
    if mat.raw["t85_model"] == "EN1011-2":
        t, branch = _en1011(Q_kJ_mm, d_mm, T0_C, F2, F3)
        r = T85Result(True, "EN 1011-2 Annex D", t, branch,
                      {"heat input Q (kJ/mm)": Q_kJ_mm, "thickness d (mm)": d_mm,
                       "initial plate temperature T0 (°C)": T0_C, "joint configuration (Table D.1)": joint_label or "—",
                       "F2 (2-D shape factor)": F2, "F3 (3-D shape factor)": F3,
                       "thermal efficiency used in Q": eta_thermal if eta_thermal is not None else "—"},
                      [f"Initial temperature T0 = {T0_C:.0f} °C: {T0_note or 'pre-pass plate temperature'}; assumed "
                       "uniform through the plate (the relations assume this).",
                       "Constants as commonly published from EN 1011-2 Annex D — PROVISIONAL until checked against the standard.",
                       "Shape factors from EN 1011-2 Table D.1 for the selected joint configuration — see the "
                       "verification status of each row (config/en1011_conventions.json).",
                       "MAG thermal efficiency: 0.85 is EN 1011-2 Annex D's own value (MAG, process 135; checked in the "
                       "standard text, p. 44). 0.80 is EN 1011-1's convention, kept as a sensitivity case. Used: "
                       f"{eta_thermal if eta_thermal is not None else '—'}.",
                       "Valid for ferritic steels; one pass.",
                       "Literature figures are a PROVISIONAL sensitivity range of average errors over a dataset, not an "
                       "error band for this estimate and not a final accuracy claim."],
                      _benchmark())
        if abs(F2 - F3) > 1e-9:
            d_t = ph.en1011_transition_thickness(Q_kJ_mm, T0_C)
            r.assumptions.append(
                f"F2 ≠ F3: the larger of the 2-D and 3-D values is used. Near the Annex D transition thickness "
                f"(d_t = {d_t:.1f} mm without shape factors) this can differ from a pure 'd < d_t → 2-D' selection by "
                f"up to F2/F3 or F3/F2 — check against Figure D.4 of the standard for this joint.")
        if t85_range:
            lo, hi = t85_range
            if t > hi:
                T0x = _T0_for(hi, Q_kJ_mm, d_mm, F2, F3)
                r.range_note = (f"Above your entered range ({lo:g}–{hi:g} s). With these settings EN 1011-2 gives "
                                f"≤ {hi:g} s at plate temperatures below about {T0x:.0f} °C." if T0x is not None else
                                f"Above your entered range ({lo:g}–{hi:g} s) at any plate temperature with these settings.")
            elif t < lo:
                T0x = _T0_for(lo, Q_kJ_mm, d_mm, F2, F3)
                r.range_note = (f"Below your entered range ({lo:g}–{hi:g} s). EN 1011-2 gives ≥ {lo:g} s at plate "
                                f"temperatures above about {T0x:.0f} °C (preheat)." if T0x is not None else
                                f"Below your entered range ({lo:g}–{hi:g} s) at any plate temperature with these settings.")
            else:
                r.range_note = f"Within your entered range ({lo:g}–{hi:g} s)."
            r.range_note += " Information only — not part of the thermal status."
        return r
    # Rosenthal (experimental, e.g. AISI 304)
    lam = mat.conductivity(500.0)
    pm = PhysMaterial(mat.name, lam, mat.volumetric_heat_capacity(20.0), mat.density(), mat.specific_heat(20.0),
                      mat.raw.get("liquidus_C") or 1450.0, 700.0, False)
    E = Q_kJ_mm * 1e6
    d = d_mm / 1000.0
    t = ph.t85(E, d, T0_C, pm)
    branch = "2-D (thin plate)" if ph.is_thin(E, d, T0_C, pm) else "3-D (thick plate)"
    return T85Result(True, "Experimental thermal modelling (Rosenthal) — not a t8/5 result", t, branch,
                     {"heat input Q (kJ/mm)": Q_kJ_mm, "thickness d (mm)": d_mm, "plate temperature T0 (°C)": T0_C,
                      "conductivity k (W/m K)": lam, "rho·cp (J/m³K)": pm.rho_c},
                     ["Point/line heat source, constant properties, no latent heat (Rosenthal).",
                      "Conductivity at 500 °C and heat capacity at 20 °C from the material database.",
                      "Not benchmarked: no published 304 thermal-cycle data found. For austenitic steel t8/5 is not "
                      "the same quality indicator as for structural steel.",
                      f"Initial temperature T0 = {T0_C:.0f} °C: {T0_note or 'pre-pass plate temperature'}."],
                     {}, experimental=True)
