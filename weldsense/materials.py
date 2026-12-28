"""Material constants in the form the t8/5 formulas in physics.py expect.

The dashboard reads its material properties from data/materials.json (see matdb.py).
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Material:
    name: str
    lam: float          # thermal conductivity used in t8/5 formulas, W/m.K
    rho_c: float        # volumetric heat capacity, J/m^3.K
    density: float      # kg/m^3 (for lumped plate model)
    c_p: float          # J/kg.K (for lumped plate model)
    t_melt: float       # deg C, fusion-line temperature used for HAZ width
    t_haz_low: float    # deg C, lower HAZ isotherm
    ferritic: bool = True   # EN 1011-2 t8/5 applies (ferritic steels only)

    @property
    def alpha(self) -> float:
        """Thermal diffusivity, m^2/s."""
        return self.lam / self.rho_c


SS304 = Material(
    name="AISI 304 stainless",
    lam=16.0, rho_c=3.95e6,           # Stage 1 slide 10 inputs
    density=7900.0, c_p=500.0,
    t_melt=1500.0, t_haz_low=700.0,   # Stage 1: 700-1500 C isotherms
    ferritic=False,
)
