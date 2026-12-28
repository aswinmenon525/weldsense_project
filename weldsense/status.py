"""Thermal status: ordered rules, first match wins.

WeldSense checks thermal conditions only. It does not certify the whole welding operation, and it never
authorises welding on example limits.

Welding Application Mode (S355):
  1. Sensor invalid or stale             -> NO GO: CHECK SENSOR
  2. No WPS limits entered               -> INFORMATION ONLY
  3. Material without a thermal model    -> INFORMATION ONLY (properties only)
  4. Below minimum preheat               -> PREHEAT REQUIRED
  5. Above maximum interpass             -> WAIT (+ estimated time, if the forecast is available)
  6. In range, experimental material     -> ADVISORY ONLY
  7. In range, supported material        -> THERMAL READY
  Example limits: the status is shown with the prefix "DEMO" and the note "example limits, not a WPS".

Bench Demonstration Mode: block temperature vs a demo target.
  1. Sensor invalid or stale             -> NO GO: CHECK SENSOR
  2. No demo target entered              -> INFORMATION ONLY
  3. Above the demo target               -> WAIT (+ estimated time)
  4. At or below the demo target         -> DEMO TARGET REACHED
"""
from __future__ import annotations

from dataclasses import dataclass

WELDING, BENCH = "welding", "bench"


@dataclass
class Limits:
    min_preheat_C: float | None = None
    max_interpass_C: float | None = None
    example: bool = False            # True = illustrative values, not from a WPS
    source: str = ""                 # e.g. "WPS-017 rev B" when entered by the user

    def problem(self) -> str:
        """Empty if the limits are usable; otherwise why not (e.g. minimum preheat above maximum interpass)."""
        if (self.min_preheat_C is not None and self.max_interpass_C is not None
                and self.min_preheat_C > self.max_interpass_C):
            return (f"Invalid WPS range: minimum preheat {self.min_preheat_C:g} °C is above maximum interpass "
                    f"{self.max_interpass_C:g} °C.")
        return ""


@dataclass
class Status:
    code: str          # machine code
    label: str         # what the dashboard shows
    level: str         # "ok" | "wait" | "stop" | "info"
    reason: str
    wait_s: float | None = None
    demo: bool = False


def welding_status(T_C: float | None, sensor_valid: bool, sensor_problems: list[str], limits: Limits,
                   material_readiness_supported: bool, material_authoritative: bool,
                   wait_s: float | None = None, forecast_reason: str = "") -> Status:
    s = _welding(T_C, sensor_valid, sensor_problems, limits, material_readiness_supported,
                 material_authoritative, wait_s, forecast_reason)
    if limits.example and s.code not in ("NO_GO_SENSOR", "INFO_ONLY"):
        s.demo = True
        s.label = "DEMO · " + s.label
        s.reason += " — example limits, not a WPS: this is not a welding authorisation."
    return s


def _welding(T, valid, problems, lim, supported, authoritative, wait_s, freason) -> Status:
    if not valid or T is None:
        return Status("NO_GO_SENSOR", "NO GO: CHECK SENSOR", "stop",
                      "Sensor problem: " + ("; ".join(problems) if problems else "no valid reading"))
    if lim.problem():
        return Status("INFO_ONLY", "INFORMATION ONLY", "info", lim.problem() + " Limits not applied — correct them.")
    if lim.min_preheat_C is None and lim.max_interpass_C is None:
        return Status("INFO_ONLY", "INFORMATION ONLY", "info",
                      "No WPS limits entered — temperatures are shown for information only.")
    if not supported:
        return Status("INFO_ONLY", "INFORMATION ONLY", "info",
                      "This material has properties only — no thermal model, so no readiness status.")
    if lim.min_preheat_C is not None and T < lim.min_preheat_C:
        return Status("PREHEAT_REQUIRED", "PREHEAT REQUIRED", "stop",
                      f"{T:.1f} °C is below the minimum preheat of {lim.min_preheat_C:g} °C. Waiting will not help.")
    if lim.max_interpass_C is not None and T > lim.max_interpass_C:
        why = (f"{T:.1f} °C is above the maximum interpass temperature of {lim.max_interpass_C:g} °C.")
        if wait_s is not None:
            why += f" Estimated cooling time to the limit: {wait_s:.0f} s."
        elif freason:
            why += f" Wait time unavailable: {freason}."
        return Status("WAIT", "WAIT", "wait", why, wait_s)
    if not authoritative:
        return Status("ADVISORY_ONLY", "ADVISORY ONLY", "info",
                      "Temperature is within the entered limits, but this material's model is experimental — "
                      "advisory only.")
    rng = []
    if lim.min_preheat_C is not None:
        rng.append(f"≥ {lim.min_preheat_C:g} °C")
    if lim.max_interpass_C is not None:
        rng.append(f"≤ {lim.max_interpass_C:g} °C")
    return Status("THERMAL_READY", "THERMAL READY", "ok",
                  f"{T:.1f} °C is within the entered limits ({', '.join(rng)}). Thermal check only — "
                  "all other WPS requirements still apply.")


def bench_status(T_C: float | None, sensor_valid: bool, sensor_problems: list[str], demo_target_C: float | None,
                 wait_s: float | None = None, forecast_reason: str = "", heater_on: bool = False,
                 cooled_from_above: bool = True) -> Status:
    """Bench rules, first match wins: sensor invalid -> NO GO · no target -> INFO ONLY · heater ON -> HEATING ·
    above target -> WAIT · at/below target but never above it since the heater went off -> TARGET NOT YET REACHED ·
    otherwise (heater OFF and the block has cooled down to the target) -> DEMO TARGET REACHED."""
    if not sensor_valid or T_C is None:
        return Status("NO_GO_SENSOR", "NO GO: CHECK SENSOR", "stop",
                      "Sensor problem: " + ("; ".join(sensor_problems) if sensor_problems else "no valid reading"))
    if demo_target_C is None:
        return Status("INFO_ONLY", "INFORMATION ONLY", "info", "No demo target entered.")
    if heater_on:
        return Status("HEATING", "HEATING — TARGET NOT YET REACHED", "info",
                      f"Heater is ON (block {T_C:.1f} °C, demo target {demo_target_C:g} °C). The cooling test starts "
                      "when the heater is switched off.", demo=True)
    if T_C > demo_target_C:
        why = f"Block temperature {T_C:.1f} °C is above the demo target of {demo_target_C:g} °C."
        if wait_s is not None:
            why += f" Estimated time to target: {wait_s:.0f} s."
        elif forecast_reason:
            why += f" Time estimate unavailable: {forecast_reason}."
        return Status("WAIT", "WAIT", "wait", why, wait_s, demo=True)
    if not cooled_from_above:
        return Status("NOT_YET", "TARGET NOT YET REACHED", "info",
                      f"Block {T_C:.1f} °C has not been above the demo target of {demo_target_C:g} °C since the heater "
                      "was switched off, so there is no cool-down to the target yet.", demo=True)
    return Status("DEMO_TARGET_REACHED", "DEMO TARGET REACHED", "ok",
                  f"Block temperature {T_C:.1f} °C is at or below the demo target of {demo_target_C:g} °C. "
                  "Bench demonstration only — not a welding interpass check.", demo=True)
