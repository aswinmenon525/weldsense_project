"""Energy accounting for one weld pass. No savings are claimed anywhere.

    Arc energy             E_arc  = U * I * t_arc                       (kJ)      CALCULATED from ENTERED/MEASURED
    Arc energy per length  AE     = E_arc / L                           (kJ/mm)   CALCULATED
    Heat input             Q      = eta_thermal * AE                    (kJ/mm)   used for t8/5
    Grid electricity       E_grid = E_arc / eta_power_source            (kWh)     ESTIMATED (or a meter reading)
    CO2 (estimated)        = E_grid * grid emission factor              (kg)

The two efficiencies are separate, even though both default to 0.85. eta_thermal is the share of arc energy that enters
the workpiece (MAG: 0.85 per EN 1011-2 Annex D, the default; 0.80 per EN 1011-1 as a sensitivity case) and is used ONLY
for heat input. eta_power_source is the electrical efficiency of the welding power source (ASSUMED 0.85); it is used ONLY
for grid electricity and is not needed when a meter reading is entered.

Not included: shielding gas, filler metal, and auxiliary equipment such as the wire feeder, cooling or fume extraction.

Consistency check: travel speed v, pass length L and arc-on time t_arc must agree (v = L / t_arc).
Pulsed MAG: U*I from average values is not the true arc power (instantaneous power is needed), so the
result is labelled an estimate.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from .provenance import Kind, Value

ROOT = Path(__file__).resolve().parent.parent
FACTORS_PATH = ROOT / "config" / "emission_factor.json"


def load_factor() -> dict:
    return json.loads(FACTORS_PATH.read_text(encoding="utf-8"))


@dataclass
class EnergyInputs:
    U_V: float
    I_A: float
    arc_time_s: float
    pass_length_mm: float
    travel_speed_mm_s: float
    eta_thermal: float = 0.85               # EN 1011-2 Annex D, MAG (135); 0.80 = EN 1011-1 sensitivity case
    eta_power_source: float = 0.85
    pulsed: bool = False
    meter_kWh: float | None = None          # direct input-energy meter reading for this pass, if available
    params_kind: Kind = Kind.ENTERED        # ENTERED (confirmed by the user) or ASSUMED (PRESET example values)
    factor_kg_per_kWh: float | None = None  # None = use config/emission_factor.json
    tolerance: float = 0.10                 # allowed mismatch for v = L / t_arc


@dataclass
class EnergyResult:
    ok: bool
    values: dict = field(default_factory=dict)          # name -> Value
    warnings: list[str] = field(default_factory=list)
    consistency: dict = field(default_factory=dict)


def compute(inp: EnergyInputs) -> EnergyResult:
    res = EnergyResult(ok=True)
    for name, v in (("voltage", inp.U_V), ("current", inp.I_A), ("arc-on time", inp.arc_time_s),
                    ("pass length", inp.pass_length_mm), ("travel speed", inp.travel_speed_mm_s)):
        if v is None or v <= 0:
            res.ok = False
            res.warnings.append(f"{name} must be a positive number")
    for name, v in (("thermal efficiency", inp.eta_thermal), ("power-source efficiency", inp.eta_power_source)):
        if not 0 < v <= 1:
            res.ok = False
            res.warnings.append(f"{name} must be between 0 and 1")
    if not res.ok:
        return res
    v_implied = inp.pass_length_mm / inp.arc_time_s
    mismatch = abs(v_implied - inp.travel_speed_mm_s) / inp.travel_speed_mm_s
    res.consistency = {"travel_speed_entered_mm_s": inp.travel_speed_mm_s, "L_over_t_mm_s": v_implied,
                       "mismatch": mismatch, "tolerance": inp.tolerance}
    if mismatch > inp.tolerance:
        res.ok = False
        res.warnings.append(f"Inconsistent inputs: pass length ÷ arc-on time = {v_implied:.2f} mm/s, but the "
                            f"entered travel speed is {inp.travel_speed_mm_s:.2f} mm/s ({mismatch:.0%} apart). "
                            "Energy is not calculated until they agree.")
        return res
    # U, I, t, L and v are ENTERED by the user, whether or not a grid meter reading is also given. A meter
    # reading is MEASURED and replaces ONLY the grid-electricity estimate; it never changes the provenance of
    # the welding parameters.
    src = inp.params_kind
    if inp.meter_kWh is not None and inp.meter_kWh <= 0:
        res.ok = False
        res.warnings.append("grid-meter reading must be a positive number of kWh")
        return res
    est = " (estimate: pulsed MAG, average U and I)" if inp.pulsed else ""
    E_arc = inp.U_V * inp.I_A * inp.arc_time_s / 1000.0
    AE = E_arc / inp.pass_length_mm
    Q = inp.eta_thermal * AE
    f = load_factor()
    factor = inp.factor_kg_per_kWh if inp.factor_kg_per_kWh is not None else f["kg_per_kWh"]
    fsrc = f"{f['source']} ({f['financial_year']})" if inp.factor_kg_per_kWh is None else "entered by user"
    if inp.meter_kWh is not None:
        grid = Value(inp.meter_kWh, "kWh", Kind.MEASURED, "input-energy meter reading for this pass (entered from the meter)",
                     "Grid electricity (meter)")
    else:
        grid = Value(E_arc / inp.eta_power_source / 3600.0, "kWh", Kind.CALCULATED,
                     f"arc energy ÷ power-source efficiency {inp.eta_power_source:g} (ASSUMED)",
                     "Grid electricity (ESTIMATED)")
    res.values = {
        "arc_energy": Value(E_arc, "kJ", Kind.CALCULATED, f"U × I × t from {'entered' if src == Kind.ENTERED else 'PRESET (unconfirmed)'} values{est}", "Arc energy"),
        "arc_energy_per_length": Value(AE, "kJ/mm", Kind.CALCULATED, f"arc energy ÷ pass length{est}",
                                       "Arc energy per length"),
        "heat_input": Value(Q, "kJ/mm", Kind.CALCULATED,
                            f"thermal efficiency {inp.eta_thermal:g} × arc energy per length{est}", "Heat input"),
        "grid_electricity": grid,
        "co2": Value(grid.value * factor, "kg CO₂", Kind.CALCULATED, f"grid electricity × {factor:g} kg/kWh, {fsrc}",
                     "CO₂ (ESTIMATED)"),
        "emission_factor": Value(factor, "kg CO₂/kWh", Kind.PUBLISHED if inp.factor_kg_per_kWh is None else Kind.ENTERED,
                                 fsrc, "Grid emission factor"),
    }
    if inp.pulsed:
        res.warnings.append("Pulsed MAG: average voltage × current is not the true arc power; energy values are "
                            "estimates unless instantaneous power is measured.")
    return res
