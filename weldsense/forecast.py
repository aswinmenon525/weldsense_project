"""Cooling forecast and wait-time estimate, fitted to the measured temperature history.

Model (default "newton_radiation"): the monitored body loses heat by convection/conduction and radiation,

    dT/dt = -a (T - Ta) - b [(T + 273.15)^4 - (Ta + 273.15)^4],      a, b >= 0

Ta (ambient) is ENTERED. a and b are FITTED to the recent valid readings of the current cooling segment, so
the forecast does not depend on assumed convection coefficients, emissivity, mass or geometry. It updates
with every new reading. Fallback model "exponential" (b = 0) if the two-parameter fit fails.

Forecast Quality is High / Medium / Low from documented criteria (config/forecast_settings.json): number of
points, time span covered, fit residual (RMSE) and how far ahead we extrapolate relative to the span.
No statistical confidence percentage is shown: the criteria have not yet been checked on independent bench
runs. "Unavailable" when the data cannot support a forecast.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from scipy.integrate import solve_ivp
from scipy.optimize import least_squares

ROOT = Path(__file__).resolve().parent.parent
SETTINGS_PATH = ROOT / "config" / "forecast_settings.json"


def load_settings(path: Path | None = None) -> dict:
    return json.loads(Path(path or SETTINGS_PATH).read_text(encoding="utf-8"))


@dataclass
class Forecast:
    available: bool
    direction: str = "none"                 # "cooling", "heating" or "none"
    reason: str = ""                        # why unavailable / caveat
    quality: str = "unavailable"            # "high" | "medium" | "low" | "unavailable"
    quality_reasons: list[str] = field(default_factory=list)
    model: str = ""
    T_now_fit: float | None = None
    T_plus: dict = field(default_factory=dict)     # {5: T, 10: T}
    time_to_target_s: float | None = None
    target_C: float | None = None
    n_points: int = 0
    span_s: float = 0.0
    rmse_C: float | None = None
    params: dict = field(default_factory=dict)
    settings_version: str = ""
    fit: dict = field(default_factory=dict, repr=False)   # internal: fitted curve for plotting


def _segment(t: np.ndarray, T: np.ndarray, active: np.ndarray, window_s: float,
             from_peak: bool = True) -> tuple[np.ndarray, np.ndarray]:
    """Readings of the current cooling segment: after the last heat-source activity (arc/heater on), within the
    last window_s seconds. Option from_peak (settings "fit_from_peak", OFF in dev-3: tried on the real runs, it
    made run 1 worse) would also drop the readings before the highest temperature since then. The flat top just
    after the peak is handled by the settled check in forecast() instead."""
    start = 0
    if active.any():
        last_active = np.where(active)[0].max()
        start = last_active + 1
    t, T = t[start:], T[start:]
    if len(t) == 0:
        return t, T
    if from_peak and len(T) >= 5:
        sm = np.convolve(T, np.ones(5) / 5, mode="valid")          # sm[i] = mean of T[i..i+4]
        ipk = int(np.argmax(sm)) + 2                              # centre of the highest 5-reading window
        t, T = t[ipk:], T[ipk:]
    keep = t >= t[-1] - window_s
    return t[keep], T[keep]


def _rad(T, Ta):
    return (T + 273.15) ** 4 - (Ta + 273.15) ** 4


def _integrate(T0, Ta, a, b, t_eval):
    sol = solve_ivp(lambda _t, y: [-a * (y[0] - Ta) - b * _rad(y[0], Ta)], (t_eval[0], t_eval[-1]), [T0],
                    t_eval=t_eval, rtol=1e-6, atol=1e-6)
    return sol.y[0] if sol.success and sol.y.shape[1] == len(t_eval) else None


def _fit_cooling(ts: np.ndarray, Ts: np.ndarray, Ta: float, model: str):
    t0 = ts[0]
    tt = ts - t0
    # exponential start values from log-linear regression
    ex = np.clip(Ts - Ta, 1e-3, None)
    k0 = max(-np.polyfit(tt, np.log(ex), 1)[0], 1e-5) if tt[-1] > 0 else 1e-3
    if model == "newton_radiation":
        def res(p):
            T0, a, b = p[0], p[1], p[2] * 1e-12
            y = _integrate(T0, Ta, a, b, tt)
            return (y - Ts) if y is not None else np.full_like(Ts, 1e3)
        try:
            r = least_squares(res, [Ts[0], k0, 0.0], bounds=([Ta, 0.0, 0.0], [Ts[0] + 50, 1.0, 1e3]))
            T0, a, b = r.x[0], r.x[1], r.x[2] * 1e-12
            if r.success and np.all(np.isfinite(r.fun)):
                rmse = float(np.sqrt(np.mean(r.fun ** 2)))
                return {"model": "newton_radiation", "T0": T0, "a": a, "b": b, "t0": t0, "rmse": rmse}
        except Exception:  # noqa: BLE001 - fall back to the exponential model
            pass
    def res_e(p):
        return Ta + (p[0] - Ta) * np.exp(-p[1] * tt) - Ts
    r = least_squares(res_e, [Ts[0], k0], bounds=([Ta, 0.0], [Ts[0] + 50, 1.0]))
    rmse = float(np.sqrt(np.mean(r.fun ** 2)))
    return {"model": "exponential", "T0": r.x[0], "a": r.x[1], "b": 0.0, "t0": t0, "rmse": rmse}


def _temp_at(fit, Ta, t_abs: float) -> float:
    dtau = t_abs - fit["t0"]
    if fit["b"] == 0.0:
        return Ta + (fit["T0"] - Ta) * np.exp(-fit["a"] * dtau)
    y = _integrate(fit["T0"], Ta, fit["a"], fit["b"], np.array([0.0, max(dtau, 1e-6)]))
    return float(y[-1]) if y is not None else float("nan")


def _time_to(fit, Ta, t_now: float, target: float, horizon: float) -> float | None:
    """Seconds from t_now until the fitted curve reaches target (None if not within horizon)."""
    T_now = _temp_at(fit, Ta, t_now)
    if T_now <= target:
        return 0.0
    if fit["b"] == 0.0:
        if fit["a"] <= 0:
            return None
        dt = np.log((T_now - Ta) / (target - Ta)) / fit["a"]
        return float(dt) if dt <= horizon else None
    ev = lambda _t, y: y[0] - target  # noqa: E731
    ev.terminal, ev.direction = True, -1
    sol = solve_ivp(lambda _t, y: [-fit["a"] * (y[0] - Ta) - fit["b"] * _rad(y[0], Ta)], (0.0, horizon), [T_now],
                    events=ev, rtol=1e-6, atol=1e-6)
    return float(sol.t_events[0][0]) if sol.t_events and len(sol.t_events[0]) else None


def _grade(n, span, rmse, extrap, q) -> tuple[str, list[str]]:
    reasons = [f"{n} readings over {span:.0f} s", f"fit RMSE {rmse:.2f} °C"]
    if extrap is not None:
        reasons.append(f"extrapolating {extrap:.1f}× the fitted span")
    for level in ("high", "medium"):
        c = q[level]
        if (n >= c["min_points"] and span >= c["min_span_s"] and rmse <= c["max_rmse_C"]
                and (extrap is None or extrap <= c["max_extrapolation_ratio"])):
            return level, reasons
    return "low", reasons


def forecast(readings_t: np.ndarray, readings_T: np.ndarray, Ta: float, target_C: float | None,
             now_s: float, active: np.ndarray | None = None, settings: dict | None = None,
             horizons=(5.0, 10.0), sensor_valid: bool = True, heating_trend_when_active: bool = False) -> Forecast:
    """readings_t / readings_T: VALID readings only (after quality checks). active: True where the heat source
    (arc or heater) was on. target_C: the temperature to reach (max interpass limit or demo target)."""
    st = settings or load_settings()
    fc = Forecast(available=False, settings_version=st["version"], target_C=target_C)
    if not sensor_valid:
        fc.reason = "sensor invalid or stale — prediction unavailable"
        return fc
    t = np.asarray(readings_t, float)
    T = np.asarray(readings_T, float)
    act = np.zeros(len(t), bool) if active is None else np.asarray(active, bool)
    if len(t) < st["min_points"]:
        fc.reason = "not enough readings yet"
        return fc
    if active is not None and act.any() and act[-1]:
        if not heating_trend_when_active:
            fc.reason = "heat source on — readings during arc/heater are not used for the forecast"
            return fc
        last_off = np.where(~act)[0]
        start = last_off.max() + 1 if len(last_off) else 0
        ts, Ts = t[start:], T[start:]
        keep = ts >= ts[-1] - 60.0
        ts, Ts = ts[keep], Ts[keep]
    else:
        ts, Ts = _segment(t, T, act, st["window_s"], st.get("fit_from_peak", True))
    fc.n_points, fc.span_s = len(ts), float(ts[-1] - ts[0]) if len(ts) else 0.0
    lq = st["quality"]["low"]
    if fc.n_points < lq["min_points"] or fc.span_s < lq["min_span_s"]:
        fc.reason = "not enough readings since the heat source stopped"
        return fc
    slope = np.polyfit(ts - ts[0], Ts, 1)[0]
    if slope < 0:
        fc.direction = "cooling"
        if Ts[-1] - Ta < st["min_excess_over_ambient_C"]:
            fc.reason = "too close to ambient for a cooling-curve fit"
            return fc
        # Newton/radiation cooling always SLOWS DOWN as the body approaches ambient. Just after the peak the
        # reading can instead fall faster and faster for a few minutes (heat still spreading inside the body);
        # a cooling-curve fit to that part is not meaningful, so no time estimate until the curve has settled.
        acc = st.get("settled_check")
        if acc and fc.span_s >= acc["min_span_s"]:
            mid = ts[0] + fc.span_s / 2
            h1, h2 = ts <= mid, ts >= mid
            r1 = -np.polyfit(ts[h1], Ts[h1], 1)[0]
            r2 = -np.polyfit(ts[h2], Ts[h2], 1)[0]
            if r2 > r1 * (1 + acc["max_rate_increase"]):
                fc.reason = (f"the cooling has not settled yet — it is still speeding up (second half of the last "
                             f"{fc.span_s:.0f} s cools {r2 * 60:.2f} °C/min vs {r1 * 60:.2f} °C/min in the first half), "
                             "as it does just after the peak; the estimate starts once the cooling curve settles")
                fc.quality_reasons = [f"{fc.n_points} readings over {fc.span_s:.0f} s"]
                return fc
        fit = _fit_cooling(ts, Ts, Ta, st["model"])
        # change in cooling conditions (e.g. a fan switched on by hand): compare the cooling rate the long fit
        # and a fit of only the most recent readings give at the latest temperature; if they disagree by more
        # than 25 %, the recent fit is used so the forecast adapts
        if fc.span_s > st.get("rate_change_min_span_s", 60.0):
            cut = ts >= ts[-1] - max(30.0, fc.span_s / 3)
            if cut.sum() >= st["quality"]["medium"]["min_points"]:
                short = _fit_cooling(ts[cut], Ts[cut], Ta, st["model"])
                Tl = Ts[-1]
                r_long = fit["a"] * (Tl - Ta) + fit["b"] * _rad(Tl, Ta)
                r_short = short["a"] * (Tl - Ta) + short["b"] * _rad(Tl, Ta)
                if r_long > 0 and abs(r_short / r_long - 1) > 0.25:
                    fit, ts, Ts = short, ts[cut], Ts[cut]
                    fc.n_points, fc.span_s = len(ts), float(ts[-1] - ts[0])
                    fc.quality_reasons.append("cooling rate changed — refitted on recent readings")
        fc.model = fit["model"]
        fc.fit = {**fit, "Ta": Ta, "fit_from_s": float(ts[0])}
        fc.params = {"a_per_s": fit["a"], "b_per_K3s": fit["b"], "ambient_C": Ta}
        fc.rmse_C = fit["rmse"]
        fc.T_now_fit = _temp_at(fit, Ta, now_s)
        fc.T_plus = {h: _temp_at(fit, Ta, now_s + h) for h in horizons}
        extrap = None
        if target_C is not None:
            if target_C <= Ta + 0.5 * st["min_excess_over_ambient_C"]:
                fc.reason = "target is at or below ambient; it may never be reached"
            else:
                fc.time_to_target_s = _time_to(fit, Ta, now_s, target_C, st["max_horizon_s"])
                if fc.time_to_target_s is None:
                    fc.reason = "target not reached within the forecast horizon"
                elif fc.span_s > 0:
                    extrap = (now_s - ts[-1] + fc.time_to_target_s) / fc.span_s
        changed = list(fc.quality_reasons)
        fc.quality, fc.quality_reasons = _grade(fc.n_points, fc.span_s, fc.rmse_C, extrap, st["quality"])
        fc.quality_reasons += changed
        fc.available = True
        return fc
    # heating or flat: linear trend only
    fc.direction = "heating" if slope > 0.02 else "none"
    p = np.polyfit(ts, Ts, 1)
    resid = Ts - np.polyval(p, ts)
    fc.model, fc.rmse_C = "linear trend", float(np.sqrt(np.mean(resid ** 2)))
    fc.fit = {"model": "linear", "p": [float(p[0]), float(p[1])], "fit_from_s": float(ts[0])}
    fc.T_now_fit = float(np.polyval(p, now_s))
    fc.T_plus = {h: float(np.polyval(p, now_s + h)) for h in horizons}
    extrap = None
    if target_C is not None and slope > 0.02 and target_C > fc.T_now_fit:
        fc.time_to_target_s = float((target_C - fc.T_now_fit) / p[0])
        extrap = (now_s - ts[-1] + fc.time_to_target_s) / max(fc.span_s, 1e-6)
    fc.quality, fc.quality_reasons = _grade(fc.n_points, fc.span_s, fc.rmse_C, extrap, st["quality"])
    fc.reason = "linear trend extrapolation (not a physical model)"
    fc.available = True
    return fc


def projection(f: Forecast, t_from: float, t_to: float, n: int = 80) -> tuple[np.ndarray, np.ndarray]:
    """Points of the fitted curve between t_from and t_to (for plotting only)."""
    if not f.available or not f.fit:
        return np.array([]), np.array([])
    tt = np.linspace(t_from, t_to, n)
    if f.fit["model"] == "linear":
        return tt, np.polyval(f.fit["p"], tt)
    fit, Ta = f.fit, f.fit["Ta"]
    if fit["b"] == 0.0:
        return tt, Ta + (fit["T0"] - Ta) * np.exp(-fit["a"] * (tt - fit["t0"]))
    grid = np.concatenate([[fit["t0"]], tt]) - fit["t0"]
    grid = np.maximum.accumulate(grid)
    y = _integrate(fit["T0"], Ta, fit["a"], fit["b"], grid)
    return (tt, y[1:]) if y is not None else (np.array([]), np.array([]))
