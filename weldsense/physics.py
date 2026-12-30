"""t8/5 cooling-time formulas: Rosenthal-type analytical models and EN 1011-2 Annex D.

Reference: Santak et al., SBZ 2023 - thin/thick plate t8/5 relations.
Assumptions: point/line source, constant properties, no latent heat, no convection
from the weld surface. Valid for 500 C < T, T0 < 500 C.
"""
from __future__ import annotations

import math

from .materials import Material


def heat_input(eta: float, voltage: float, current: float, speed: float) -> float:
    """Net linear heat input E, J/m."""
    return eta * voltage * current / speed


def _bracket2(T0: float) -> float:
    return 1.0 / (500.0 - T0) ** 2 - 1.0 / (800.0 - T0) ** 2


def _bracket1(T0: float) -> float:
    return 1.0 / (500.0 - T0) - 1.0 / (800.0 - T0)


def critical_thickness(E: float, T0: float, mat: Material) -> float:
    """Plate thickness separating 2-D (thin) and 3-D (thick) heat flow, m."""
    return math.sqrt(E / (2.0 * mat.rho_c) * (1.0 / (500.0 - T0) + 1.0 / (800.0 - T0)))


def is_thin(E: float, d: float, T0: float, mat: Material) -> bool:
    return d < critical_thickness(E, T0, mat)


def t85_thin(E: float, d: float, T0: float, mat: Material) -> float:
    return (E / d) ** 2 / (4.0 * math.pi * mat.lam * mat.rho_c) * _bracket2(T0)


def t85_thick(E: float, T0: float, mat: Material) -> float:
    return E / (2.0 * math.pi * mat.lam) * _bracket1(T0)


def t85(E: float, d: float, T0: float, mat: Material) -> float:
    """Cooling time 800->500 C, s. Chooses thin or thick model by critical thickness."""
    if T0 >= 499.0:
        return float("inf")
    return t85_thin(E, d, T0, mat) if is_thin(E, d, T0, mat) else t85_thick(E, T0, mat)


# --- EN 1011-2 Annex D empirical t8/5 (ferritic steels) --------------------------------------
# Constants as commonly published from EN 1011-2 Annex D; check against your copy of the standard.
# Compared with 17 published MEAN conditions (Brätz 2023) and 3 values derived from published cooling rates (Ren 2026),
# not with welds of our own: see scripts/validate_literature.py. PROVISIONAL.

def en1011_t85_thin(Q_kJ_mm: float, d_mm: float, T0: float, F2: float = 1.0) -> float:
    """EN 1011-2 Annex D, two-dimensional heat flow. Q includes the thermal efficiency."""
    return (4300 - 4.3 * T0) * 1e5 * Q_kJ_mm ** 2 / d_mm ** 2 * _bracket2(T0) * F2


def en1011_t85_thick(Q_kJ_mm: float, T0: float, F3: float = 1.0) -> float:
    """EN 1011-2 Annex D, three-dimensional heat flow."""
    return (6700 - 5 * T0) * Q_kJ_mm * _bracket1(T0) * F3


def en1011_transition_thickness(Q_kJ_mm: float, T0: float) -> float:
    """EN 1011-2 Annex D transition thickness d_t (mm) between 3-D and 2-D heat flow (the relation plotted in
    Figure D.4), as commonly published, without shape factors:
        d_t = sqrt( (4300 - 4.3 T0) / (6700 - 5 T0) * 1e5 * Q * [1/(500 - T0) + 1/(800 - T0)] )
    It is exactly the thickness at which the 2-D and 3-D equations give the same t8/5 when F2 = F3, so for
    F2 = F3 'take the larger of the two' and 'd < d_t -> 2-D' select the same branch (docs/EN1011_heat_flow_selection.md)."""
    return ((4300 - 4.3 * T0) / (6700 - 5 * T0) * 1e5 * Q_kJ_mm * (1 / (500 - T0) + 1 / (800 - T0))) ** 0.5


def en1011_t85(Q_kJ_mm: float, d_mm: float, T0: float, F2: float = 1.0, F3: float = 1.0) -> float:
    """The larger of the 2-D and 3-D values governs. F2/F3: EN 1011-2 Table D.1 shape factors
    (defaults 1.0 = bead on plate; callers must pass the factors of the actual joint configuration)."""
    if T0 >= 499.0:
        return float("inf")
    return max(en1011_t85_thin(Q_kJ_mm, d_mm, T0, F2), en1011_t85_thick(Q_kJ_mm, T0, F3))
