"""WeldSense V1 dashboard — thermal decision support for multi-pass MAG welding of S355.

    streamlit run app/dashboard.py

Two modes that are never mixed:
  * S355 Welding Application Mode — plate temperature at the measurement point, WPS limits, THERMAL READY / WAIT /
    PREHEAT REQUIRED, t8/5 estimate (information only), energy accounting.
  * Bench Demonstration Mode — BLOCK temperature from the bench rig (or its simulation), demo target, DEMO TARGET
    REACHED. Tests the cooling predictor only.
WeldSense advises; it does not control any welding machine, gas or fan.
"""
from __future__ import annotations

import io
import os
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from weldsense import copilot as cp  # noqa: E402
from weldsense import engine, matdb, sim  # noqa: E402
from weldsense import forecast as fcm  # noqa: E402
from weldsense import gemini as gm  # noqa: E402
from weldsense import status as stt  # noqa: E402
from weldsense import t85 as t85m  # noqa: E402
from weldsense.provenance import DESCRIPTION, Kind  # noqa: E402
from weldsense import serial_live  # noqa: E402
from weldsense.sensing import CsvReplaySource, Esp32SerialSource, heater_column_status  # noqa: E402

st.set_page_config(page_title="WeldSense V1", page_icon="🔥", layout="wide")
st.markdown("""<style>
.ws-card{border-radius:14px;padding:16px 20px;margin-bottom:10px;border:1px solid #2b3545}
.ws-ok{background:#0f3d24;border-color:#22c55e}.ws-wait{background:#4a3410;border-color:#f59e0b}
.ws-stop{background:#4c1414;border-color:#ef4444}.ws-info{background:#1b2a3f;border-color:#60a5fa}
.ws-big{font-size:2.0rem;font-weight:800;letter-spacing:.02em}.ws-kind{font-size:.72rem;padding:1px 7px;
border-radius:8px;background:#263244;color:#cbd5e1;margin-left:6px}.ws-banner{border-radius:10px;padding:8px 14px;
margin-bottom:8px;background:#3b2a52;border:1px solid #a78bfa}
</style>""", unsafe_allow_html=True)

KIND_COLOR = {"MEASURED": "#22c55e", "ENTERED": "#60a5fa", "PUBLISHED": "#a78bfa", "CALCULATED": "#f59e0b",
              "SIMULATED": "#f472b6", "ASSUMED": "#94a3b8"}


def badge(kind) -> str:
    k = kind.value if isinstance(kind, Kind) else str(kind)
    return f"<span class='ws-kind' style='background:{KIND_COLOR.get(k, '#263244')}33;color:{KIND_COLOR.get(k, '#ccc')}'>{k}</span>"


# ------------------------------------------------------------------------------------------- sidebar
with st.sidebar:
    st.title("WeldSense V1")
    mode_label = st.radio("Mode", ["S355 Welding Application", "Bench Demonstration"],
                          help="Bench mode uses a heated metal block (aluminium on our rig): block temperature, demo target, no welding claims.")
    mode = stt.BENCH if mode_label.startswith("Bench") else stt.WELDING
    source = st.radio("Temperature data", ["Simulated (built-in)", "CSV replay (logged data)", "ESP32 serial"])
    live = None                                    # the running LiveSession, if any
    last_live = None                               # the most recent finished session on the chosen port, if any
    if source == "ESP32 serial" and mode != stt.BENCH:
        st.warning("Live ESP32 input is available in Bench Demonstration mode only.")
    csv_kind = Kind.SIMULATED
    up = None
    if source.startswith("CSV"):
        up = st.file_uploader("CSV with columns time_s, temp_C (optional heater_on, arc_on)", type="csv")
        csv_kind = Kind.MEASURED if st.radio(
            "This file was recorded by", ["a physical sensor (MEASURED)", "a simulation (SIMULATED)"]
        ).startswith("a physical") else Kind.SIMULATED
    st.divider()
    # A tab that opens (or reloads) while a live recording is running takes the recording's settings instead of the
    # defaults, so it cannot overwrite them (16 Dec: a reloaded tab sent 28 °C / 150 °C back into the run).
    _running_now = serial_live.active() if (source == "ESP32 serial" and mode == stt.BENCH) else None
    if _running_now is not None and st.session_state.get("_synced_seq") != getattr(_running_now, "seq", None):
        _cur = _running_now.settings()
        for _w, _k in (("amb_in", "ambient_C"), ("amb_ok_in", "ambient_confirmed"), ("tgt_in", "target_C"),
                       ("tgt_ok_in", "target_confirmed")):
            if _k in _cur and _cur[_k] is not None:
                st.session_state[_w] = float(_cur[_k]) if _w in ("amb_in", "tgt_in") else bool(_cur[_k])
        st.session_state["_synced_seq"] = getattr(_running_now, "seq", None)
        st.session_state["_pushed"] = {k: _cur.get(k) for k in serial_live.SETTING_KEYS}
    st.session_state.setdefault("amb_in", 28.0)
    st.session_state.setdefault("amb_ok_in", False)
    ambient = st.number_input("Ambient temperature (°C) — PRESET 28 °C until you confirm", 0.0, 50.0, step=0.5,
                              key="amb_in")
    amb_ok = st.checkbox("I measured / confirm this ambient temperature", key="amb_ok_in",
                         help="Until confirmed it is shown as a PRESET (ASSUMED), not as an entered value.")
    fault_at = None
    if mode == stt.BENCH:
        st.subheader("Bench setup")
        st.caption("Aluminium block + cartridge heater + K-type thermocouple; the block cools in still air (no fan in "
                   "V1). The heater is switched by hand — WeldSense never controls it.")
        st.session_state.setdefault("tgt_in", 150.0)
        st.session_state.setdefault("tgt_ok_in", False)
        demo_target = st.number_input("Demo target (°C) — default 150 °C until you confirm", 40.0, 400.0, step=5.0,
                                      key="tgt_in")
        tgt_ok = st.checkbox("I set / confirm this demo target", key="tgt_ok_in",
                             help="Until confirmed the target is labelled ASSUMED.")
        bmat = st.selectbox("Block material", ["Aluminium"], help="Our bench block is aluminium. This is a label only: the bench forecast is fitted to the measured readings and uses no material properties.")
        if source == "ESP32 serial":
            st.subheader("ESP32 live connection")
            running = serial_live.active()
            ports = serial_live.list_ports()
            if running is not None:
                live = running
                st.success(f"Connected: {live.port} · {live.baud} baud")
                st.caption(f"Recording to {live.out_csv}")
                if st.button("Disconnect and finish the run", type="primary"):
                    serial_live.disconnect(live.port)
                    st.rerun()
            else:
                port = st.selectbox("COM port", ports + ["(type it below)"]) if ports else "(type it below)"
                if port == "(type it below)":
                    port = st.text_input("COM port name", "COM4")
                baud = st.number_input("Baud rate", 9600, 921600, 115200, 100)
                folder = st.selectbox("Save the run in", ["data/bench/live", "data/bench/dev", "data/bench/validation"],
                                      help="dev = development runs, validation = new runs after freezing; live = "
                                           "demonstrations")
                if "live_name" not in st.session_state:
                    st.session_state.live_name = f"run_{time.strftime('%Y%m%d_%H%M%S')}.csv"
                run_name = st.text_input("Run file name (new name every run)", st.session_state.live_name)
                live_notes = st.text_input("Notes for this run", "", placeholder="e.g. aluminium block, on bricks")
                st.caption("Set the ambient and the demo target above BEFORE connecting. If you change them during "
                           "the run, runs.json keeps the values at connect AND the final values, and the change is "
                           "logged in the events file. Close the Arduino Serial Monitor and bench_logger.py first — "
                           "only one program can open the port. The ESP32 restarts on connect, so connect BEFORE "
                           "switching the heater on.")
                if st.button("Connect", type="primary"):
                    out = ROOT / folder / run_name
                    if out.exists():
                        st.error(f"{out.name} already exists — choose a new file name.")
                    else:
                        serial_live.connect(port, int(baud), out, {
                            "ambient_C": ambient, "ambient_confirmed": amb_ok, "target_C": demo_target,
                            "target_confirmed": tgt_ok, "sensor": "K-type thermocouple + MAX6675, ESP32, 0.5 s",
                            "notes": live_notes})
                        st.session_state.pop("live_name", None)
                        st.rerun()
                last_live = (serial_live.get(port) if port else None) or serial_live.latest()
                if last_live is not None:
                    _, lst = last_live.snapshot()
                    if lst.state == "error":
                        st.error("Last connection ended with an error — see the main page.")
                    elif lst.rows:
                        st.caption(f"Last run: {lst.rows} rows saved to {lst.csv_path}")
            refresh_s = st.select_slider("Refresh every", [1, 2, 3, 5], 2, format_func=lambda x: f"{x} s")
        if source.startswith("Simulated"):
            st.caption("SIMULATED steel block (S355 properties, assumed heat losses), heated further than our rig. It is not "
                       "a model of our aluminium block; for real readings use CSV replay or ESP32 serial.")
            bl = st.slider("Block thickness (mm)", 10, 40, 25)
            heat_to = st.slider("Heater switched off at (°C)", 150, 320, 260, 5)
            fan_after = "never"                    # no fan in V1 bench runs (the simulator keeps the option for tests)
            if st.checkbox("Disconnect the thermocouple (sensor fault demo)"):
                fault_at = st.slider("…at time (s)", 100, 2000, 1100, 50)
    else:
        st.subheader("Job setup — S355 MAG")
        mat_key = st.selectbox("Material", [m.key for m in matdb.all_materials()],
                               format_func=lambda k: f"{matdb.get(k).name} — {matdb.get(k).status_label}")
        thick = st.number_input("Plate thickness (mm)", 2.0, 60.0, 6.0, 0.5)
        process = st.selectbox("Process", ["MAG (GMAW)", "MAG pulsed (GMAW-P)"])
        pulsed = process.endswith("(GMAW-P)")
        c1, c2 = st.columns(2)
        U = c1.number_input("Voltage U (V)", 10.0, 45.0, 24.0, 0.5)
        I = c2.number_input("Current I (A)", 50.0, 450.0, 200.0, 5.0)
        v = c1.number_input("Travel speed (mm/s)", 0.5, 20.0, 5.0, 0.1)
        L = c2.number_input("Pass length (mm)", 10.0, 3000.0, 300.0, 10.0)
        t_arc = st.number_input("Arc-on time per pass (s)", 1.0, 3600.0, 60.0, 1.0,
                                help="Must agree with pass length ÷ travel speed (checked).")
        job_ok = st.checkbox("These are my job's actual values (confirm)",
                             help="The fields start with PRESET example values. Until you confirm, they are labelled "
                                  "PRESET (ASSUMED), not ENTERED.")
        if not job_ok:
            st.caption("Welding parameters: PRESET example values (not confirmed).")
        conv = t85m.conventions()
        eta_opts = list(conv["thermal_efficiency_MAG"]["candidates"].items())
        eta_choice = st.selectbox("Thermal efficiency η for MAG (t8/5 uses the EN 1011-2 Annex D convention)",
                                  [f"{k} — {v}" for k, v in eta_opts] + ["Other (enter)"],
                                  help=conv["thermal_efficiency_MAG"]["default_reason"] + " 0.80 (EN 1011-1) is kept "
                                       "as a sensitivity case; both are reported in the Validation tab.")
        eta_t = (st.number_input("Thermal efficiency η (ASSUMED)", 0.5, 1.0, 0.8, 0.01)
                 if eta_choice.startswith("Other") else float(eta_choice.split(" ")[0]))
        eta_ps = st.number_input("Power-source efficiency (ASSUMED)", 0.5, 1.0, 0.85, 0.01)
        meter_on = st.checkbox("I have a grid-energy meter reading for one pass",
                               help="Replaces ONLY the grid-electricity estimate. Welding parameters stay ENTERED.")
        meter_kwh = st.number_input("Meter reading for one pass (kWh, MEASURED) — type the value from the meter",
                                    0.0001, 100.0, None, 0.0001, format="%.4f",
                                    placeholder="no value until you type the meter reading") if meter_on else None
        if meter_on and meter_kwh is None:
            st.caption("No meter value entered: grid electricity stays ESTIMATED.")
        st.subheader("WPS limits")
        lim_src = st.radio("Limits", ["Example values (illustrative, not a WPS)", "From my WPS", "None"])
        if lim_src.startswith("Example"):
            limits = stt.Limits(20.0, 200.0, example=True, source="illustrative example")
            st.caption("Example: min preheat 20 °C, max interpass 200 °C — NOT from a WPS. Status shows DEMO.")
        elif lim_src == "From my WPS":
            wps = st.text_input("WPS reference (required)", "", placeholder="e.g. WPS-017 rev B")
            mp = st.number_input("Minimum preheat (°C) from the WPS", -20.0, 400.0, None, 5.0,
                                 placeholder="leave empty if the WPS gives none")
            mi = st.number_input("Maximum interpass (°C) from the WPS", 20.0, 500.0, None, 5.0,
                                 placeholder="leave empty if the WPS gives none")
            wps_ok = st.checkbox("I copied these limits from the WPS named above")
            cand = stt.Limits(mp, mi, example=False, source=wps.strip())
            missing = [w for w, bad in (("a WPS reference", not wps.strip()),
                                        ("at least one limit", mp is None and mi is None),
                                        ("the confirmation tick", not wps_ok)) if bad]
            if cand.problem():
                st.error(cand.problem() + " Limits are NOT applied until corrected.")
            if missing:
                st.warning("WPS limits not applied yet — missing " + ", ".join(missing) + ". Status stays "
                           "INFORMATION ONLY.")
                limits = stt.Limits()
            else:
                limits = cand
        else:
            limits = stt.Limits()
        loc_default = ("SIMULATED lumped plate (one uniform temperature — no physical location)"
                       if source.startswith("Simulated") else "")
        loc = st.text_input("Measurement location (required for t8/5)", loc_default,
                            placeholder="as defined in your WPS / procedure, e.g. distance from the weld toe",
                            help="Interpass temperature only has meaning at a defined point. No default location "
                                 "is assumed; take it from your WPS or procedure.")
        if not loc.strip():
            st.warning("Measurement location not entered — the next-pass t8/5 stays unavailable.")
        jts = {k: v for k, v in conv["joint_types"].items() if not k.startswith("_")}
        jkeys = list(jts)
        joint = st.selectbox("Joint configuration (EN 1011-2 Table D.1, PROVISIONAL factors)", jkeys,
                             index=jkeys.index(conv["default_joint_type"]),
                             format_func=lambda k: f"{jts[k]['label']} (F2 "
                             + (f"{jts[k]['F2_range'][0]}–{jts[k]['F2_range'][1]}" if 'F2_range' in jts[k] else f"{jts[k]['F2']}")
                             + f", F3 {jts[k]['F3']})",
                             help=conv["default_joint_type_reason"])
        F2_user = (st.number_input("F2 inside the Table D.1 range", float(jts[joint]["F2_range"][0]),
                                   float(jts[joint]["F2_range"][1]), float(jts[joint]["F2_range"][1]), 0.01)
                   if "F2_range" in jts[joint] else None)
        with st.expander("Optional t8/5 range from your procedure (information only)"):
            use_rng = st.checkbox("Compare the t8/5 estimate with a range")
            rng = (st.number_input("min t8/5 (s)", 1.0, 100.0, 10.0), st.number_input("max t8/5 (s)", 1.0, 200.0, 25.0)) \
                if use_rng else None

        if source.startswith("Simulated"):
            st.subheader("Simulated job")
            passes = st.slider("Passes", 2, 12, 6)
            gap = st.slider("Handling gap between passes (s) — the simulated welder does not wait", 30, 300, 90, 10)
            if st.checkbox("Disconnect the thermocouple (sensor fault demo)"):
                fault_at = st.slider("…at time (s)", 100, 3000, 700, 50)

# ------------------------------------------------------------------------------------------- data
@st.cache_data(show_spinner=False)
def sim_bench(thick, heat_to, fan_after, ambient, fault_at):
    m = matdb.get("S355")
    rd, _ = sim.bench_run(m, block_mm=(100, 60, thick), T_amb=ambient, heat_to_C=heat_to, record_s=3000)
    off = next((r.t_s for r in rd if not r.meta["heater_on"]), None)
    fan = None if fan_after == "never" or off is None else off + float(fan_after)
    rd, truth = sim.bench_run(m, block_mm=(100, 60, thick), T_amb=ambient, heat_to_C=heat_to, record_s=3000,
                              fan_on_at_s=fan, fault_from_s=fault_at)
    return rd


@st.cache_data(show_spinner=False)
def sim_weld(mat_key, thick, passes, U, I, v, L, eta_t, gap, ambient, fault_at):
    m = matdb.get(mat_key if matdb.get(mat_key).readiness_supported else "S355")
    rd, truth, plan = sim.weld_job(m, plate_mm=(400, 300, thick), passes=passes, U=U, I=I, v_mm_s=v, pass_len_mm=L,
                                   eta=eta_t, gap_s=gap, T_amb=ambient, T_start=ambient, fault_from_s=fault_at)
    return rd


static_readings, data_kind = [], Kind.SIMULATED
have_data = False                                  # header says "none yet" until something is loaded (#13)
arc_state = "logged"
heater_state = "logged"
if source.startswith("Simulated"):
    static_readings = (sim_bench(bl, heat_to, fan_after, ambient, fault_at) if mode == stt.BENCH else
                       sim_weld(mat_key, thick, passes, U, I, v, L, eta_t, gap, ambient, fault_at))
    have_data = True
elif source == "ESP32 serial" and mode == stt.BENCH and live is not None:
    data_kind = Kind.MEASURED                      # rows are read fresh on every refresh of the main view
    have_data = True
elif source.startswith("CSV") and up is not None:
    tmp = ROOT / ".replay_upload.csv"
    tmp.write_bytes(up.getvalue())
    src_csv = CsvReplaySource(tmp, csv_kind)
    static_readings, data_kind = src_csv.readings(), csv_kind
    have_data = True
    h_status, h_why = heater_column_status(static_readings)
    if mode == stt.BENCH and h_status != "valid":
        st.sidebar.warning(f"Heater state not usable ({h_why}): WeldSense cannot tell heating from cooling. No WAIT "
                           "or DEMO TARGET REACHED status unless you confirm below.")
        heater_state = ("cooling_only" if st.sidebar.checkbox(
            "This log contains ONLY cooling readings taken after the heater was switched off") else "unknown")
    if mode == stt.WELDING and "heater_on" in src_csv.columns():
        st.sidebar.warning("This log has a heater_on column — it looks like a BENCH recording (heated metal block), not "
                           "a weld. Switch Mode to Bench Demonstration. In welding mode the heater is never treated as a "
                           "welding arc.")
    if mode == stt.WELDING and "arc_on" not in src_csv.columns():
        st.sidebar.warning("This CSV has no arc_on column: readings taken during welding cannot be told apart from "
                           "pre-pass readings. t8/5 stays unavailable unless you confirm below.")
        arc_state = ("prepass_only" if st.sidebar.checkbox(
            "This log contains ONLY pre-pass (arc-off) readings at the measurement location") else "unknown")

if mode == stt.BENCH:
    cfg = engine.JobConfig(mode=stt.BENCH, material_key="S355", ambient_C=ambient, demo_target_C=demo_target,
                           ambient_confirmed=amb_ok, demo_target_confirmed=tgt_ok, heater_state=heater_state,
                           data_kind=data_kind)
else:
    cfg = engine.JobConfig(mode=stt.WELDING, material_key=mat_key, thickness_mm=thick, process=process, U_V=U, I_A=I,
                           travel_speed_mm_s=v, pass_length_mm=L, arc_time_s=t_arc, eta_thermal=eta_t,
                           eta_power_source=eta_ps, pulsed=pulsed, ambient_C=ambient, limits=limits,
                           inputs_confirmed=job_ok, ambient_confirmed=amb_ok,
                           arc_state=arc_state,
                           t85_range=rng, joint_type=joint, F2_user=F2_user, measurement_location=loc, data_kind=data_kind,
                           meter_kWh=meter_kwh)

# ------------------------------------------------------------------------------------------- header
if mode == stt.BENCH:
    st.markdown("<div class='ws-banner'><b>BENCH DEMONSTRATION MODE</b> — block temperature from a heated metal block (aluminium on our rig). "
                "The heater is switched by hand. Tests the cooling predictor only. Not a weld: no interpass, t8/5 or HAZ "
                "claims.</div>",
                unsafe_allow_html=True)
else:
    st.markdown("<div class='ws-banner' style='background:#13324a;border-color:#38bdf8'><b>S355 WELDING APPLICATION "
                "MODE</b> — proposed use for multi-pass welding, shown with simulated or replayed data. No live connection "
                "to a welding machine, and not yet validated on real S355 welds. WeldSense advises; it does not control "
                "the welding machine, gas or fan.</div>", unsafe_allow_html=True)
LIVE = source == "ESP32 serial" and mode == stt.BENCH
LIVE_RUNNING_AT_BUILD = bool(LIVE and live is not None and live.running)
NO_AUTO = bool(os.environ.get("WELDSENSE_NO_AUTOREFRESH"))
# Live: the main view is a Streamlit fragment that refreshes itself every refresh_s seconds; each refresh finishes
# normally, so old elements are cleared. Replay is a normal page (no fragment): changing the refresh timer of a
# fragment between runs (the old Play button did) left the browser talking to a fragment that no longer existed,
# and the view froze (17 Dec). Play now steps the page itself.
AUTO_EVERY = refresh_s if (LIVE_RUNNING_AT_BUILD and not NO_AUTO) else None


def _fmt_msg(m) -> str:
    t, txt, n, t0 = (tuple(m) + (1, None))[:4] if len(m) < 4 else m
    if t is None:
        when = "            "
    elif n > 1 and t0 is not None:
        when = f"t = {t0:7.1f}–{t:.1f} s (×{n})   "
    else:
        when = f"t = {t:7.1f} s   "
    return when + txt


def main_view():
  readings = static_readings
  if not have_data:
    st.caption("Temperature data: **none yet** — nothing is connected or loaded.")
  else:
    st.caption(f"Temperature data: **{data_kind.value}** — {DESCRIPTION[data_kind]}")
  if LIVE:
    if LIVE_RUNNING_AT_BUILD and not live.running:
        st.rerun(scope="app")                      # the session ended (unplug, error, disconnect): rebuild the page
    if live is None:
        if last_live is not None:
            _, lst_ = last_live.snapshot()
            if lst_.state == "error":
                st.error(f"🔴 **The live connection ended with an error.** {lst_.message}\n\n"
                         f"Saved: {lst_.rows} rows in `{Path(lst_.csv_path).name}` (raw, not edited; runs.json marks "
                         "the recording complete). The error is written in the run's events file.")
            elif lst_.rows:
                st.success(f"Run finished: {lst_.rows} rows saved in `{Path(lst_.csv_path).name}`. Load it with "
                           "'CSV replay' to look at it again, or connect for a new run with a new file name.")
        st.info("Live ESP32 input: choose the COM port in the sidebar and press Connect. The heater should be "
                "unplugged for the first connection test.")
        return
    _now_set = {"ambient_C": ambient, "ambient_confirmed": amb_ok, "target_C": demo_target, "target_confirmed": tgt_ok}
    if st.session_state.get("_pushed") != _now_set:     # only a change made in THIS tab is sent (#33)
        live.update_settings(_now_set)
        st.session_state["_pushed"] = _now_set
    readings, lstat = live.snapshot()
    if lstat.state == "no_data":
        st.error(f"🔴 **{lstat.message}**")
    alert = serial_live.active_alert(lstat.messages, live.now_s())
    if alert is not None:                              # ESP32 warning, shown big while its condition holds
        if alert[0] == "danger" and "MAX_SAFE_C" in alert[1] and not lstat.heater_on:
            st.error(f"🛑 **ESP32: block above {cp.RIG_DANGER_C:g} °C (MAX_SAFE_C).** The heater is marked OFF — make "
                     "sure it is really unplugged, keep clear of the block and let it cool. (Some rise for 1–2 min "
                     "after switch-off is normal.)")
        else:
            (st.error if alert[0] == "danger" else st.warning)(
                ("🛑 " if alert[0] == "danger" else "⚠️ ") + f"**ESP32: {alert[1]}** — WeldSense cannot switch the "
                "heater: " + ("do it by hand, then press Mark Heater OFF." if lstat.heater_on else "do it by hand."))
    sc = st.columns([1.3, 1, 1, 1, 1.4])
    icon = {"receiving": "🟢", "waiting_for_data": "🟡", "connecting": "🟡", "error": "🔴", "stopped": "⚪",
            "no_data": "🔴"}
    sc[0].markdown(f"**Serial:** {icon.get(lstat.state, '⚪')} {lstat.state.replace('_', ' ')}"
                   + (f" — {lstat.message}" if lstat.message else ""))
    sc[1].markdown(f"**Port:** {live.port} · {live.baud} baud")
    sc[2].markdown(f"**Rows recorded:** {lstat.rows}")
    sc[3].markdown("**Last data:** " + ("—" if lstat.last_rx_age_s is None else f"{lstat.last_rx_age_s:.1f} s ago"))
    sc[4].markdown(f"**Recording:** `{Path(lstat.csv_path).name}` (raw, never edited)")
    hc = st.columns([1.4, 1, 1, 2])
    hc[0].markdown(f"**Heater:** {'ON' if lstat.heater_on else 'OFF'} <span class='ws-kind'>OPERATOR-REPORTED</span>",
                   unsafe_allow_html=True)
    if hc[1].button("Mark Heater ON", disabled=lstat.heater_on):
        live.report("heater_on")
    if hc[2].button("Mark Heater OFF", disabled=not lstat.heater_on):
        live.report("heater_off")
    hc[3].caption("No fan in V1: the block cools in still air.")
    off_t = next((b.t_s for a, b in zip(reversed(readings[:-1]), reversed(readings[1:]))
                  if a.meta.get("heater_on") and not b.meta.get("heater_on")), None) if len(readings) > 1 else None
    now_live = live.now_s()
    st.caption("Press the button right after you switch the heater by hand. The state is OPERATOR-REPORTED and "
               "recorded by the ESP32 with its own clock; WeldSense does not measure heater current and switches "
               "nothing." + ("" if off_t is None or now_live is None or lstat.heater_on else
                             f" Time since heater OFF: {now_live - off_t:.0f} s."))
    hw = serial_live.heating_while_marked_off(readings, now_live)
    if hw:                                           # CALCULATED from the MEASURED readings (#4)
        st.warning("⚠️ " + hw)
    if lstat.messages:
        with st.expander(f"ESP32 messages ({len(lstat.messages)} recent, repeats grouped — every line is in the "
                         "events file)"):
            for m in reversed(lstat.messages):
                st.text(_fmt_msg(m))
    if not readings or now_live is None:
        st.info("Connected — waiting for the first readings from the ESP32 (it restarts when the port opens).")
        return

  if not readings:
    st.info("Upload a CSV log in the sidebar (or choose simulated data).")
    return

  t_end = readings[-1].t_s
  if LIVE:
    pos, playing = max(now_live, t_end), False                    # live: "now" on the ESP32's clock
  else:
    if st.session_state.get("pos_max") != t_end or "pos_slider" not in st.session_state:
        st.session_state.pos_slider = min(t_end, 900.0 if mode == stt.BENCH else 600.0)   # new data set
        st.session_state.pos_max = t_end
    if st.session_state.pop("_stop_play", False):
        st.session_state.play_toggle = False
    if st.session_state.get("play_toggle"):                     # Play: advance before drawing the slider
        st.session_state.pos_slider = min(t_end, st.session_state.pos_slider + 0.5 * st.session_state.get("speed_sel", 10))
    st.session_state.pos_slider = float(min(max(st.session_state.pos_slider, 0.0), t_end))
    pc1, pc2, pc3 = st.columns([6, 1, 1])
    pos = pc1.slider("Time in the record (s)", 0.0, float(t_end), step=1.0, key="pos_slider")
    playing = pc2.toggle("▶ Play", key="play_toggle")
    pc3.selectbox("Speed", [5, 10, 30], index=1, format_func=lambda x: f"{x}×", key="speed_sel")
    if playing and pos >= t_end:
        st.session_state["_stop_play"] = True                     # end of the record: Play switches itself off

  state = engine.evaluate(readings, pos, cfg)
  f, s = state["forecast"], state["status"]
  hist = engine.pass_history(readings, cfg) if (mode == stt.WELDING and source.startswith("Simulated")) else None
  facts = cp.build_facts(state, hist, readings)
  if LIVE:                                           # live rig context for the Copilot (operator-reported states)
      facts["rig_live"] = {
          "data_source": f"live ESP32 serial on {live.port}, recording {Path(lstat.csv_path).name}",
          "reading_time": {"value": round(pos, 1), "unit": "s", "kind": "MEASURED",
                           "source": "ESP32 clock of the latest reading"},
          "heater": {"state": "ON" if lstat.heater_on else "OFF", "kind": "OPERATOR-REPORTED",
                     "note": "button pressed by the operator after switching by hand; not a measured current"},
          "time_since_heater_off": ({"value": round(pos - off_t), "unit": "s", "kind": "CALCULATED"}
                                    if off_t is not None and not lstat.heater_on else None)}

  tabs = st.tabs(["◉ Control room", "Readiness & history", "Material intelligence", "t8/5 (next pass)", "Energy",
                  "🤖 Copilot", "Validation & evidence", "Is it real?"])

  # ------------------------------------------------------------------------------------------- control room
  with tabs[0]:
      left, right = st.columns([1.05, 2.0])
      with left:
          lvl = {"ok": "ws-ok", "wait": "ws-wait", "stop": "ws-stop", "info": "ws-info"}[s.level]
          st.markdown(f"<div class='ws-card {lvl}'><div class='ws-big'>{s.label}</div>"
                      f"<div style='margin-top:6px'>{s.reason}</div>"
                      f"<div style='margin-top:6px;font-size:.8rem;opacity:.8'>Decided by the rule-based engine "
                      f"(not AI).</div></div>", unsafe_allow_html=True)
          tname = "Block temperature" if mode == stt.BENCH else "Plate temperature (measurement point)"
          Tl = state["T_last"]
          st.markdown(f"**{tname}:** {'—' if Tl is None else f'{Tl:.1f} °C'} {badge(data_kind)}", unsafe_allow_html=True)
          if state["T_display"] is not None:
              st.caption(f"Smoothed (Kalman, display only): {state['T_display']:.1f} °C")
          lab = "Estimated time to demo target" if mode == stt.BENCH else "Estimated time to max interpass"
          ttt = f.time_to_target_s if (f.available and f.direction == "cooling") else None
          if s.code == "WAIT":
              if ttt is not None:
                  txt = f"{ttt:.0f} s" + (f" (about {ttt / 60:.0f} min)" if ttt >= 90 else "")
              elif "horizon" in (f.reason or ""):
                  txt = f"more than {fcm.load_settings()['max_horizon_s'] / 60:.0f} min (beyond the forecast horizon)"
              elif f.available and f.direction != "cooling":
                  txt = "not yet — the temperature is not falling yet (at or near its peak)"
              else:
                  txt = f"not available yet — {f.reason or 'no cooling forecast'}"
              st.markdown(f"**{lab}:** {txt} {badge(Kind.CALCULATED)}", unsafe_allow_html=True)
          elif s.code == "DEMO_TARGET_REACHED":
              st.markdown(f"**{lab}:** reached — the block is at or below the demo target")
          elif s.code == "HEATING":
              st.markdown(f"**{lab}:** starts when the heater is switched off")
          if f.available:
              c1, c2 = st.columns(2)
              c1.metric("in 5 s (forecast)", f"{f.T_plus[5.0]:.1f} °C")
              c2.metric("in 10 s (forecast)", f"{f.T_plus[10.0]:.1f} °C")
              qcol = {"high": "🟢", "medium": "🟠", "low": "🔴"}.get(f.quality, "⚪")
              st.markdown(f"**Forecast quality:** {qcol} {f.quality.upper()} — {f.model}")
              st.caption("; ".join(f.quality_reasons) + (f" · {f.reason}" if f.reason else "")
                         + f" · settings {f.settings_version}")
          else:
              st.markdown(f"**Forecast:** unavailable — {f.reason}")
          qv = state["quality"]
          st.markdown("**Sensor:** " + ("✅ valid" if qv.valid else "❌ " + "; ".join(qv.problems)))
          if mode == stt.WELDING and state["t85"] is not None:
              t_ = state["t85"]
              if t_.applicable and not t_.experimental:
                  st.markdown(f"**t8/5 next pass (estimate):** {t_.t85_s:.1f} s {badge(Kind.CALCULATED)} — "
                              "information only; provisional conventions", unsafe_allow_html=True)
              elif not t_.applicable:
                  st.caption(f"t8/5 next pass: unavailable — {t_.reason}")
      with right:
          t_all = np.array([r.t_s for r in readings if r.t_s <= pos])
          T_all = np.array([np.nan if r.value_C is None else r.value_C for r in readings if r.t_s <= pos])
          fig = go.Figure()
          fig.add_trace(go.Scatter(x=t_all, y=T_all, mode="lines", name=f"{tname} ({data_kind.value})",
                                   line=dict(color="#e5edf7", width=1.6)))
          bad_t = [r.t_s for r, _ in state["rejected"]]
          if bad_t:
              fig.add_trace(go.Scatter(x=bad_t, y=[None] * len(bad_t), mode="markers", name="rejected readings"))
          _src_key = "heater_on" if mode == stt.BENCH else "arc_on"       # a bench heater is never shown as an arc
          act = [r for r in readings if r.t_s <= pos and r.meta.get(_src_key)]
          if act:
              # shade heat-source-on periods
              spans, cur = [], None
              for r in readings:
                  if r.t_s > pos:
                      break
                  on = bool(r.meta.get(_src_key))
                  if on and cur is None:
                      cur = r.t_s
                  if not on and cur is not None:
                      spans.append((cur, r.t_s))
                      cur = None
              if cur is not None:
                  spans.append((cur, pos))
              for i_span, (a, b) in enumerate(spans):          # label only the first span (labels overlapped)
                  # Annotation arguments go on the first span only: with annotation_position set and no text,
                  # Plotly draws its placeholder "new text" on every later span.
                  label = (dict(annotation_text=("arc on" if mode == stt.WELDING else "heater on"),
                                annotation_position="top left") if i_span == 0 else {})
                  fig.add_vrect(x0=a, x1=b, fillcolor="#f59e0b", opacity=0.12, line_width=0, **label)
          if f.available and f.fit:
              horizon = pos + (min(f.time_to_target_s, 900) + 30 if f.time_to_target_s else 120)
              px_, py_ = fcm.projection(f, pos, horizon)
              if len(px_):
                  fig.add_trace(go.Scatter(x=px_, y=py_, mode="lines", name=f"forecast ({f.quality})",
                                           line=dict(color="#f59e0b", dash="dash", width=2)))
          if mode == stt.BENCH and cfg.demo_target_C is not None:
              fig.add_hline(y=cfg.demo_target_C, line_dash="dot", line_color="#a78bfa", annotation_text="demo target",
                            annotation_position="bottom right")
          if mode == stt.WELDING:
              if cfg.limits.max_interpass_C is not None:
                  fig.add_hline(y=cfg.limits.max_interpass_C, line_dash="dot", line_color="#ef4444",
                                annotation_text="max interpass" + (" (example)" if cfg.limits.example else ""))
              if cfg.limits.min_preheat_C is not None:
                  fig.add_hline(y=cfg.limits.min_preheat_C, line_dash="dot", line_color="#60a5fa",
                                annotation_text="min preheat" + (" (example)" if cfg.limits.example else ""))
          fig.add_vline(x=pos, line_color="#64748b")
          fig.update_layout(template="plotly_dark", height=460, margin=dict(l=10, r=10, t=30, b=10),
                            xaxis_title="time (s)", yaxis_title="°C", legend=dict(orientation="h", y=-0.18))
          st.plotly_chart(fig, width="stretch")

  # ------------------------------------------------------------------------------------------- readiness
  with tabs[1]:
      if mode == stt.BENCH:
          st.subheader("Bench run")
          st.write("In bench mode the status compares **block temperature** with the **demo target**. "
                   "Use `scripts/bench_protocol.py` to compare predicted and actual time-to-target over many runs "
                   "(development runs first, then frozen settings, then independent validation runs).")
      else:
          st.subheader("Interpass readiness")
          c = st.columns(4)
          c[0].metric("Measured now", "—" if state["T_last"] is None else f"{state['T_last']:.1f} °C")
          c[1].metric("Min preheat", "—" if cfg.limits.min_preheat_C is None else f"{cfg.limits.min_preheat_C:.0f} °C")
          c[2].metric("Max interpass", "—" if cfg.limits.max_interpass_C is None else f"{cfg.limits.max_interpass_C:.0f} °C")
          c[3].metric("Status", s.label)
          st.caption(f"Limits: {cfg.limits.source or 'none entered'} · measurement location: {cfg.measurement_location}")
          st.markdown("""**Status rules (first match wins):** 1 sensor invalid/stale → NO GO: CHECK SENSOR · 2 no limits →
  INFORMATION ONLY · 3 material without a thermal model → INFORMATION ONLY · 4 below min preheat → PREHEAT REQUIRED ·
  5 above max interpass → WAIT (+ estimated time) · 6 in range, experimental material → ADVISORY ONLY · 7 in range,
  supported material → THERMAL READY. Example limits add the prefix DEMO.""")
          if hist:
              st.markdown("**Pass history (simulated job)** — temperature just before each pass, and where the plate "
                          "was above the limit after the previous pass, WeldSense's wait estimate 20 s after arc-off "
                          "versus the time the data actually took. 'None' in the last column means the simulated welder started "
                          "the next pass before the plate reached the limit (the simulated welder does not wait), so "
                          "there is nothing to compare.")
              df = pd.DataFrame(hist)
              st.dataframe(df.round(1), hide_index=True, width="stretch")

  # ------------------------------------------------------------------------------------------- materials
  with tabs[2]:
      mats = matdb.all_materials()
      st.subheader("Material Intelligence")
      rows = []
      for m in mats:
          rows.append({"Grade": m.name, "Family": m.family, "Status": m.status_label,
                       "k at 20 °C (W/m K)": round(m.conductivity(20), 1), "ρ (kg/m³)": m.density(),
                       "cp at 20 °C (J/kg K)": round(m.specific_heat(20)),
                       "α = k/(ρ·cp) at 20 °C (mm²/s)": round(m.diffusivity(20) * 1e6, 2),
                       "Solidus–liquidus (°C)": (f"{m.raw['solidus_C']}–{m.raw['liquidus_C']}"
                                                 if m.raw.get("solidus_C") else "not included")})
      st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
      st.caption("Diffusivity is CALCULATED from the PUBLISHED k, ρ and cp. Copper is not in V1.")
      sel = matdb.get(cfg.material_key)
      st.markdown(f"**{sel.name}** — {sel.status_label}. {sel.raw['status_note']}")
      st.markdown(f"*Metallurgy:* {sel.raw['metallurgy_note']}")
      st.markdown("**Where every value comes from** (PUBLISHED; team verification shown per source)")
      srows = []
      for prop in ("density", "conductivity", "specific_heat", "expansion"):
          if not isinstance(sel.raw.get(prop), dict):
              continue
          pr = sel.raw[prop]
          src = sel.source_of(prop)
          how = (f"value {pr['value']:g}" if "value" in pr else f"formula {pr['formula']}" if "formula" in pr else
                 "points " + ", ".join(f"{a:g} °C: {b:g}" for a, b in pr["points"]) if "points" in pr else "—")
          srows.append({"Property": prop.replace("_", " "), "Value / model": f"{how} {pr.get('unit', '')}".strip(),
                        "Valid range (°C)": "–".join(str(x) for x in pr["range_C"]) if "range_C" in pr else "as stated",
                        "Source": f"[{src['id']}] {src['citation']}",
                        "Source note": src.get("note", ""), "Approximation": sel.notes(prop) or "—",
                        "Team verified": "yes" if src["team_verified"] else "NOT YET"})
      srows.append({"Property": "melting range", "Value / model": sel.raw.get("melting_note", "—"),
                    "Valid range (°C)": "—", "Source": "see value", "Source note": "", "Approximation": "—",
                    "Team verified": "NOT YET"})
      srows.append({"Property": "thermal diffusivity", "Value / model": "k / (ρ·cp)", "Valid range (°C)": "as inputs",
                    "Source": "CALCULATED from the rows above", "Source note": "", "Approximation": "—",
                    "Team verified": "—"})
      st.dataframe(pd.DataFrame(srows), hide_index=True, width="stretch")
      if sel.key == "S355":
          Ts = np.arange(20, 1200, 10)
          fig = go.Figure()
          fig.add_trace(go.Scatter(x=Ts, y=[sel.conductivity(x) for x in Ts], name="k (W/m K)"))
          fig.add_trace(go.Scatter(x=Ts, y=[min(sel.specific_heat(x), 1500) for x in Ts], name="cp (J/kg K, capped 1500)",
                                   yaxis="y2"))
          fig.update_layout(template="plotly_dark", height=320, title="EN 1993-1-2 carbon steel: temperature dependence",
                            xaxis_title="°C", yaxis2=dict(overlaying="y", side="right", automargin=True), margin=dict(t=40, b=10, r=70))
          st.plotly_chart(fig, width="stretch")

  # ------------------------------------------------------------------------------------------- t8/5
  with tabs[3]:
      if mode == stt.BENCH:
          st.info("t8/5 does not apply in bench mode: the block never reaches 800 °C.")
      else:
          t = state["t85"]
          if t is None or not t.applicable:
              st.warning("t8/5 estimate unavailable: " + (t.reason if t else "—"))
          elif t.experimental:
              st.subheader("Experimental thermal modelling — not a t8/5 result")
              st.warning(f"{state['material'].name} is experimental in WeldSense. The calculated 800→500 °C time "
                         f"({t.t85_s:.1f} s, {t.branch}) comes from the Rosenthal solution with unbenchmarked properties. "
                         "It is NOT an authoritative t8/5 estimate and must not be used for decisions; the t8/5 panel "
                         "is S355-only.")
              st.table(pd.DataFrame([{"Input": k, "Value": f"{v:.4g}" if isinstance(v, (int, float)) else str(v)}
                                     for k, v in t.inputs.items()]))
              st.markdown("**Assumptions**\n" + "\n".join(f"- {a}" for a in t.assumptions))
          else:
              st.subheader(f"t8/5 for the next pass: {t.t85_s:.1f} s")
              st.caption("t8/5 is the time the weld and its heat-affected zone take to cool from 800 to 500 °C. It is NOT "
                         "the waiting time before the next pass; that estimate is in the Control room tab.")
              st.markdown(f"{badge(Kind.CALCULATED)} **{t.method}**, {t.branch}. Information only — it never sets the "
                          "thermal status. Conventions are PROVISIONAL (see below).", unsafe_allow_html=True)
              st.table(pd.DataFrame([{"Input": k, "Value": f"{v:.4g}" if isinstance(v, (int, float)) else str(v)}
                                     for k, v in t.inputs.items()]))
              if t.range_note:
                  st.info(t.range_note)
              st.markdown("**Assumptions**\n" + "\n".join(f"- {a}" for a in t.assumptions))
              if t.benchmark:
                  st.markdown("**Formula vs published data — PROVISIONAL sensitivity range** (MAPE per paper over the "
                              "four efficiency / shape-factor combinations; an average over a dataset, not an error band "
                              "for this estimate, and not a final accuracy claim):")
                  st.table(pd.DataFrame([{"Paper": k, "Primary MAPE (η 0.85, applicable joint) %":
                                          ("pending" if v.get("primary") is None else f"{v['primary']:.1f}"),
                                          "Range over 4 combinations (%)": f"{v['min']:.1f} – {v['max']:.1f}",
                                          "Status": v["status"]} for k, v in t.benchmark.items()]))

  # ------------------------------------------------------------------------------------------- energy
  with tabs[4]:
      if mode == stt.BENCH:
          st.info("Energy accounting is part of the welding application mode.")
      else:
          e = state["energy"]
          st.subheader("Energy per pass")
          st.markdown("Arc energy = U·I·t → per length → **heat input** (× thermal efficiency) · **grid electricity** = arc "
                      "energy ÷ power-source efficiency (or a meter) → **estimated CO₂**. The two efficiencies are never "
                      "mixed. No savings are claimed.")
          st.caption("Estimates from entered or assumed parameters, not measurements, unless you enter a meter reading. "
                     "Shielding gas, filler metal and auxiliary equipment are not included.")
          cons = e.consistency
          if cons:
              st.caption(f"Consistency: pass length ÷ arc-on time = {cons['L_over_t_mm_s']:.2f} mm/s vs entered "
                         f"{cons['travel_speed_entered_mm_s']:.2f} mm/s ({cons['mismatch']:.0%} apart; tolerance "
                         f"{cons['tolerance']:.0%}).")
          for w in e.warnings:
              st.warning(w)
          st.caption(f"Welding parameters U = {U:g} V, I = {I:g} A, arc-on time = {t_arc:g} s, pass length = {L:g} mm, "
                     f"travel speed = {v:g} mm/s: " + ("ENTERED (confirmed)" if job_ok else "PRESET example values, not confirmed") + (" · grid electricity: MEASURED meter reading (replaces "
                     "only the grid estimate)" if meter_kwh is not None else " · no meter reading: grid electricity "
                     "is ESTIMATED"))
          if e.ok:
              st.table(pd.DataFrame([{"Quantity": v.label, "Value": f"{v.value:.4g} {v.unit}", "Provenance": v.kind.value,
                                      "How": v.source} for v in e.values.values()]))
              st.caption("Idle and waiting time are logged in the pass history; no idle energy is calculated without a "
                         "meter.")

  # ------------------------------------------------------------------------------------------- copilot
  with tabs[5]:
      key = gm.get_api_key(st.secrets if hasattr(st, "secrets") else None)
      model = gm.get_model(st.secrets if hasattr(st, "secrets") else None)
      st.subheader("WeldSense Copilot")
      st.caption(("🟢 Gemini configured" + (f" (model {model})" if model else "")) if key else
                 "⚪ Gemini not configured — predefined answers only (add GEMINI_API_KEY to .env or Streamlit secrets).")
      if key:
          st.caption("🔒 " + cp.PRIVACY_NOTE)
      who = "engineer"                                  # one audience (welder/manager modes removed)
      lang = st.selectbox("Language", cp.LANGS, format_func=lambda x: {"en": "English", "hi": "हिंदी"}[x])
      quick = (["How long until the block reaches the target?", "Why is the status what it is?",
                "How good is the forecast?", "How much time has it been cooling?", "Is the sensor OK?",
                "What would this mean on a real weld?", "How does the forecast work?", "Is this validated?",
                "Summarise this run", "Is it safe right now?", "When should I switch the heater off?"]
               if mode == stt.BENCH else
               ["How long until I can start the next pass?", "Why is the status what it is?", "What is t8/5 here?",
                "How good is the forecast?", "Why does aluminium behave differently from S355?",
                "Is the sensor OK?", "What energy did one pass use?", "Summarise this job"])
      qcols = st.columns(4)
      asked = None
      for i, q in enumerate(quick):
          if qcols[i % 4].button(q, key=f"q{i}"):
              asked = q
      typed = st.chat_input("Ask about the current job…")
      question = typed or asked
      hist_chat = st.session_state.setdefault("chat", [])
      if question:
          with st.spinner("Copilot is reading the engine's facts… (Gemini can take up to about a minute on the free "
                          "tier)" if key else "Copilot is reading the engine's facts…"):
              a = cp.answer(facts, who, question, lang, api_key=key, model=model)
          a = {**a, "at": (f"based on the reading at t = {pos:.0f} s" + (" (live)" if LIVE else ""))}
          hist_chat.append((question, a))
      for q, a in reversed(hist_chat[-6:]):
          with st.chat_message("user"):
              st.write(q)
          with st.chat_message("assistant"):
              st.markdown(f"**{a['label']}**")
              st.write(a["text"])
              st.caption(a["note"] + (f" · {a['at']}" if a.get("at") else ""))
      with st.expander("Facts the Copilot may use (from the engine)"):
          st.json(facts)
      st.download_button("Download job report (Markdown)", cp.shift_report(facts), "weldsense_report.md")

  # ------------------------------------------------------------------------------------------- validation
  with tabs[6]:
      import json as _json
      lv_path = ROOT / "results" / "literature_validation.json"
      st.subheader("t8/5 estimate vs published data — PROVISIONAL sensitivity analysis")
      st.caption("Comparison of a calculated estimate with PUBLISHED mean values (Brätz: 17 reported mean conditions) "
                 "and DERIVED values (Ren: t8/5 = 300 / reported mean cooling rate). Not a validation on our own welds. "
                 "No final accuracy claim until the conventions below are verified.")
      if lv_path.exists():
          lv = _json.loads(lv_path.read_text(encoding="utf-8"))
          cv = lv["conventions"]
          pr = lv.get("primary", {})
          st.markdown("**Primary (PROVISIONAL): η 0.85 (EN 1011-2 Annex D) with each dataset's applicable joint "
                      "configuration** — " + "; ".join(f"{k}: " + (f"{v['MAPE_pct']:.1f} % MAPE (bias {v['bias_pct']:+.1f} %)"
                      if v.get("available") else v["reason"]) for k, v in pr.items()))
          st.markdown(f"**Conventions.** MAG thermal efficiency {cv['thermal_efficiency_MAG']['values']} — "
                      f"*{cv['thermal_efficiency_MAG']['status']}* ({cv['thermal_efficiency_MAG']['selection_rule']}). "
                      f"Shape factors — *{cv['shape_factors']['status']}*. {cv['efficiency_application']}")
          st.dataframe(pd.DataFrame([{"Dataset": k, "Joint configuration": v["joint_type"], "Status": v["status"],
                                      "Basis": v["basis"]} for k, v in cv["dataset_joint_configuration"].items()]),
                       hide_index=True, width="stretch")
          rows = []
          for cname, c in lv["sensitivity"]["combinations"].items():
              for src, x in c["per_paper"].items():
                  rows.append({"Combination": cname, "Paper": src, "n": x["n"], "MAPE %": round(x["MAPE_pct"], 1),
                               "max APE %": round(x["max_APE_pct"], 1), "bias %": round(x["bias_pct"], 1),
                               "Applicable configuration?": str(x["is_applicable_configuration"])})
          st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
          img = ROOT / "results" / "fig_literature_per_paper.png"
          if img.exists():
              st.image(str(img))
          st.markdown(f"**Self-calibration:** {lv['self_calibration_conclusion']['statement']}")
          ro = lv["rogalski_underwater_separate"]
          st.markdown(f"**Rogalski 2023 (underwater, separate; {ro['configuration']}; {ro['efficiency']}):** EN 1011-2 "
                      f"MAPE {ro['EN 1011-2']['MAPE_pct']:.0f}% — {ro['note']}")
          po = lv["preheat_observation"]
          st.markdown(f"**Preheat observation (Brätz Table 3):** {po['row_a']} · {po['row_b']}. {po['statement']}")
      else:
          st.warning("Run `python scripts/validate_literature.py` to create the results.")
      st.subheader("Cooling predictor — bench protocol")
      sts = fcm.load_settings()
      st.markdown(f"Forecast settings **{sts['version']}** — frozen: **{sts['frozen']}**"
                  + (f" on {sts['frozen_on']}" if sts['frozen'] else " (development stage)"))
      res = sorted((ROOT / "results").glob("bench_validation_*.json"))
      if res:
          for p in res:
              d = _json.loads(p.read_text(encoding="utf-8"))
              st.markdown(f"**{p.stem}** — {d.get('label', 'bench validation')} (settings {d['settings_version']}, "
                          f"code {d.get('code_version', {}).get('code_sha256', '—')}, {len(d['validation_runs'])} runs)")
              st.markdown("**Primary — run level (one prediction per run, runs are the independent units):**")
              st.json(d.get("primary_run_level", {}))
              with st.expander("Secondary — repeated checkpoints within runs (not independent)"):
                  st.json(d.get("secondary_checkpoints_not_independent", {}))
      else:
          st.info("No physical bench validation yet. Record runs with the ESP32 rig, then: develop → freeze → validate "
                  "(scripts/bench_protocol.py). `validate` accepts MEASURED runs only and refuses copied development "
                  "files and simulated examples; simulated runs can only be used for a pipeline check.")

  # ------------------------------------------------------------------------------------------- provenance
  with tabs[7]:
      st.subheader("What is measured, entered, published, calculated, simulated or assumed")
      st.table(pd.DataFrame([{"Kind": k.value, "Meaning": DESCRIPTION[k]} for k in Kind] + [
          {"Kind": "OPERATOR-REPORTED", "Meaning": "a state the operator reports by pressing a button right after "
           "switching the heater by hand; recorded with the ESP32's clock. Not measured: WeldSense does not sense "
           "heater current."}]))
      if mode == stt.BENCH:
          if LIVE:
              dev_kind, dev_note = "OPERATOR-REPORTED", "Mark Heater buttons; key sent to the ESP32"
          elif source.startswith("Simulated"):
              dev_kind, dev_note = "SIMULATED", "set by the simulation"
          else:
              dev_kind, dev_note = "from the CSV (heater_on)", ("operator-reported when recorded with the "
                                                                          "WeldSense rig; checked for usability")
          tgt_kind = "ENTERED" if tgt_ok else "ASSUMED (default 150 °C)"
          rows_ = [
              {"Item": "Block temperature readings", "Kind now": data_kind.value,
               "Note": "MEASURED only from the physical thermocouple (ESP32 + MAX6675) or a log of it"},
              {"Item": "Heater state (ON / OFF)", "Kind now": dev_kind, "Note": dev_note + ". Accurate only if the "
               "button is pressed when the switch is flipped."},
              {"Item": "Fan", "Kind now": "not used in V1", "Note": "the block cools in still air; the CSV keeps a "
               "fan_on column (always 0) for file compatibility"},
              {"Item": "Time since heater OFF", "Kind now": "CALCULATED", "Note": "from the reported OFF time on "
               "the ESP32 clock"},
              {"Item": "Status (HEATING / WAIT / DEMO TARGET REACHED / …)", "Kind now": "CALCULATED",
               "Note": "rule-based engine, not AI"},
              {"Item": "Time to demo target, 5 s / 10 s forecast", "Kind now": "CALCULATED",
               "Note": f"cooling curve fitted to the readings (settings {fcm.load_settings()['version']})"},
              {"Item": "Forecast quality High/Medium/Low", "Kind now": "CALCULATED", "Note": "documented criteria; "
               "not yet checked on independent bench runs"},
              {"Item": "ESP32 warnings (heater-off temperature, DANGER)", "Kind now": "CALCULATED by the ESP32",
               "Note": "reminders from the measured temperature; the ESP32 switches nothing"},
              {"Item": "Demo target", "Kind now": tgt_kind, "Note": "confirm in the sidebar"},
              {"Item": "Ambient temperature", "Kind now": "ENTERED" if amb_ok else "ASSUMED (PRESET)",
               "Note": "confirm in the sidebar"},
              {"Item": "Block material (aluminium)", "Kind now": "ENTERED", "Note": "a label only: "
               "the bench forecast is fitted to the readings, not to material properties"},
              {"Item": "WPS limits, t8/5, energy, welding parameters", "Kind now": "not used in bench mode",
               "Note": "welding application mode only"},
              {"Item": "Heater / mains control", "Kind now": "not implemented",
               "Note": "switched by hand; WeldSense and the ESP32 never switch them"},
          ]
      else:
          rows_ = [
              {"Item": "Temperature readings", "Kind now": data_kind.value, "Note": "MEASURED only with a physical sensor log"},
              {"Item": "Status (WAIT / THERMAL READY / …)", "Kind now": "CALCULATED", "Note": "rule-based engine, not AI"},
              {"Item": "Wait time, 5 s / 10 s forecast", "Kind now": "CALCULATED", "Note": "cooling curve fitted to readings"},
              {"Item": "Forecast quality High/Medium/Low", "Kind now": "CALCULATED", "Note": "documented criteria; not yet "
               "checked on independent bench runs"},
              {"Item": "WPS limits", "Kind now": "ASSUMED (example)" if cfg.limits.example else ("ENTERED" if
               (cfg.limits.min_preheat_C is not None or cfg.limits.max_interpass_C is not None) else "none applied"),
               "Note": "applied only with a WPS reference, a value and the confirmation tick"},
              {"Item": "t8/5 (S355 only)", "Kind now": "CALCULATED", "Note": "EN 1011-2 estimate from the pre-pass "
               "temperature; conventions PROVISIONAL; literature comparison is a provisional sensitivity range"},
              {"Item": "Material properties", "Kind now": "PUBLISHED", "Note": "sources in data/materials.json; team "
               "verification pending"},
              {"Item": "MAG thermal efficiency", "Kind now": "ASSUMED (standard value)",
               "Note": "default 0.85 = EN 1011-2:2001+A1:2003 Annex D, p. 44 (MAG, process 135) — the convention of the "
                       "t8/5 formula, checked in the standard text; 0.80 = EN 1011-1:2009 Table 1, sensitivity case only; "
                       "configurable (config/en1011_conventions.json)"},
              {"Item": "Power-source efficiency", "Kind now": "ASSUMED", "Note": "editable; replaced by a meter reading if "
               "entered"},
              {"Item": "Welding parameters U, I, t, L, v", "Kind now": "ENTERED" if job_ok else "ASSUMED (PRESET)",
               "Note": "PRESET until confirmed; stay ENTERED even with a meter"},
              {"Item": "Ambient temperature", "Kind now": "ENTERED" if amb_ok else "ASSUMED (PRESET)", "Note": "confirm in the sidebar"},
              {"Item": "Grid electricity", "Kind now": "MEASURED" if meter_kwh is not None else "CALCULATED (estimate)",
               "Note": "meter reading or arc energy ÷ power-source efficiency"},
              {"Item": "Grid emission factor", "Kind now": "PUBLISHED", "Note": "CEA v22.0, FY 2025-26 (team-supplied)"},
              {"Item": "HAZ width", "Kind now": "not shown", "Note": "no validated model in V1 (research notes)"},
              {"Item": "Machine / gas / fan control", "Kind now": "not implemented", "Note": "future, after real welding trials"},
          ]
      st.table(pd.DataFrame(rows_))
      st.markdown("**Research notes (not in V1):** HAZ width (analytical models over-predict published widths 2–4×), "
                  "real-weld t8/5 measurement (needs a thermocouple in a drilled hole near the fusion line, ≥10 Hz logging, "
                  "arc-noise checks and its own validation plan), gas and current control (after real welding trials).")


if AUTO_EVERY:
    st.fragment(run_every=AUTO_EVERY)(main_view)()
else:
    main_view()
    if (not LIVE and not NO_AUTO and st.session_state.get("play_toggle")
            and not st.session_state.get("_stop_play")):
        time.sleep(0.5)                                         # replay Play: next step of the record
        st.rerun()