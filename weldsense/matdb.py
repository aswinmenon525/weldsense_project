"""Material Intelligence Layer: property database with sources, temperature dependence and support status.

Values live in data/materials.json; every property names its source. Thermal diffusivity is never typed
in: it is calculated as alpha = k / (rho * cp).
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "materials.json"

STATUS_LABEL = {
    "literature_benchmarked": "Literature-benchmarked (preliminary)",
    "experimental": "Experimental — advisory only",
    "properties_only": "Properties only — no thermal model",
}


# ---- EN 1993-1-2 (Section 3.4.1) temperature-dependent formulas for carbon steel -------------------
def en1993_lambda(T: float) -> float:
    """Thermal conductivity, W/(m K). 54 - 3.33e-2 T for 20 <= T < 800 C; 27.3 for 800-1200 C."""
    T = min(max(T, 20.0), 1200.0)
    return 54.0 - 3.33e-2 * T if T < 800.0 else 27.3


def en1993_cp(T: float) -> float:
    """Specific heat, J/(kg K), piecewise per EN 1993-1-2 (peak near 735 C is the ferrite-austenite change)."""
    T = min(max(T, 20.0), 1200.0)
    if T < 600.0:
        return 425.0 + 7.73e-1 * T - 1.69e-3 * T ** 2 + 2.22e-6 * T ** 3
    if T < 735.0:
        return 666.0 + 13002.0 / (738.0 - T)
    if T < 900.0:
        return 545.0 + 17820.0 / (T - 731.0)
    return 650.0


def en1993_strain(T: float) -> float:
    """Thermal strain dl/l relative to 20 C, for 20 <= T < 750 C."""
    T = min(max(T, 20.0), 750.0)
    return 1.2e-5 * T + 0.4e-8 * T ** 2 - 2.416e-4


_FORMULAS = {"EN1993_lambda": en1993_lambda, "EN1993_cp": en1993_cp}


@dataclass(frozen=True)
class Material:
    key: str
    raw: dict

    @property
    def name(self) -> str:
        return self.raw["grade"]

    @property
    def family(self) -> str:
        return self.raw["family"]

    @property
    def status(self) -> str:
        return self.raw["status"]

    @property
    def status_label(self) -> str:
        return STATUS_LABEL[self.status]

    @property
    def readiness_supported(self) -> bool:
        """Only materials with a thermal model may get a readiness status at all."""
        return self.status in ("literature_benchmarked", "experimental")

    @property
    def authoritative(self) -> bool:
        """Only a literature-benchmarked material may show THERMAL READY (not ADVISORY ONLY)."""
        return self.status == "literature_benchmarked"

    @property
    def ferritic(self) -> bool:
        return bool(self.raw.get("ferritic"))

    def _prop(self, name: str, T: float) -> float:
        p = self.raw[name]
        if "formula" in p:
            return _FORMULAS[p["formula"]](T)
        if "points" in p:
            (T1, v1), (T2, v2) = p["points"]
            if T <= T1:
                return float(v1)
            if T >= T2:
                return float(v2)
            return float(v1 + (v2 - v1) * (T - T1) / (T2 - T1))
        return float(p["value"])

    def conductivity(self, T: float = 20.0) -> float:
        return self._prop("conductivity", T)

    def specific_heat(self, T: float = 20.0) -> float:
        return self._prop("specific_heat", T)

    def density(self) -> float:
        return float(self.raw["density"]["value"])

    def diffusivity(self, T: float = 20.0) -> float:
        """alpha = k / (rho cp), m^2/s."""
        return thermal_diffusivity(self.conductivity(T), self.density(), self.specific_heat(T))

    def volumetric_heat_capacity(self, T: float = 20.0) -> float:
        return self.density() * self.specific_heat(T)

    def source_of(self, name: str) -> dict:
        sid = self.raw[name]["source"]
        return {"id": sid, **load_db()["sources"][sid]}

    def notes(self, name: str) -> str:
        return self.raw[name].get("approximation", "")


def thermal_diffusivity(k: float, rho: float, cp: float) -> float:
    """alpha = k / (rho * cp). Units: W/(m K) / (kg/m3 * J/(kg K)) = m^2/s."""
    if k <= 0 or rho <= 0 or cp <= 0:
        raise ValueError("k, rho and cp must be positive")
    return k / (rho * cp)


@lru_cache(maxsize=1)
def load_db() -> dict:
    return json.loads(DB_PATH.read_text(encoding="utf-8"))


def get(key: str) -> Material:
    return Material(key, load_db()["materials"][key])


def all_materials() -> list[Material]:
    return [Material(k, v) for k, v in load_db()["materials"].items()]
