# WeldSense V1 reference

The detailed rules, assumptions and limits behind the [README](../README.md).

## Two modes, never mixed

| | **Welding Application Mode (S355)** | **Bench Demonstration Mode** |
|---|---|---|
| Temperature | plate temperature at the entered measurement point | **block** temperature (heated aluminium block) |
| Limits | WPS limits entered by the user (or clearly marked example values) | demo target (70 °C in our demonstration; the dashboard starts at 150 °C, which suits only the simulated run) |
| Status words | THERMAL READY · WAIT · PREHEAT REQUIRED · … | WAIT · **DEMO TARGET REACHED** |
| Data today | simulated job, or replayed logs; **no live connection to a welding machine** | **live ESP32 readings**, replayed ESP32 logs, or a simulated steel block that is not a model of our rig |
| What it shows | the proposed use in multi-pass welding; not validated on real S355 welds | how the cooling predictor behaves on real hardware; not a weld |
| Control | none: advice only | none: the heater is switched by hand |

## What it does

1. **Sensor layer** (`weldsense/sensing.py`) — one reading format; checks for out-of-range, stale readings,
   impossible jumps and dropouts; a Kalman filter for **one displayed value only** (its lag is tested). The forecast is
   fitted to the valid raw readings, not to the filtered value. Sources: simulated,
   CSV replay, and **live ESP32 serial** in Bench mode (`weldsense/serial_live.py`, below).
2. **Cooling predictor** (`weldsense/forecast.py`) — fits the measured cooling curve
   `dT/dt = −a(T−Ta) − b[(T+273.15)^4 − (Ta+273.15)^4]` (a, b fitted by nonlinear least squares; Ta entered) to the recent readings; updates with
   every reading; refits on recent readings when the cooling rate changes. **No time is given while the cooling is
   still speeding up** (just after the peak, while heat spreads inside the block — the model assumes cooling slows
   down). Outputs: **time to the target temperature**, 5 s / 10 s forecasts, and **Forecast Quality
   High/Medium/Low** from documented criteria (`config/forecast_settings.json`, version dev-3; its `changes` list
   records every change and why). No confidence percentage is shown.
3. **Status rules** (`weldsense/status.py`), first match wins: sensor invalid → NO GO: CHECK SENSOR · invalid WPS
   range (min preheat above max interpass) → INFORMATION ONLY, limits not applied · no limits → INFORMATION ONLY · material without a model → INFORMATION ONLY · below min preheat → PREHEAT REQUIRED · above max
   interpass → WAIT (+ time) · experimental material → ADVISORY ONLY · otherwise THERMAL READY. Example limits always
   add the prefix DEMO. Bench mode: WAIT / DEMO TARGET REACHED.
4. **Material Intelligence** (`data/materials.json`, `weldsense/matdb.py`) — S355 (literature-benchmarked,
   preliminary; EN 1993-1-2 temperature-dependent k and cp), AISI 304 (experimental, advisory only), 6061-T6
   (properties only). Diffusivity is calculated, α = k/(ρ·cp). Every value names its source; the dashboard shows a
   per-property table (value or model, valid range, full citation, source note, approximation, team-verified flag).
5. **t8/5 for the next pass** (`weldsense/t85.py`) — EN 1011-2 Annex D, **S355 only**. Uses the pre-pass plate
   temperature (latest valid arc-off reading at the entered measurement location; unavailable while the arc is on,
   without a location, or with an invalid sensor). Joint configuration from a Table D.1 dropdown (default: butt weld,
   runs between runs). Conventions provisional; literature shown as a provisional sensitivity range. 304 shows
   experimental thermal modelling only, not a t8/5 result. **Information only, never part of the status**.
   t8/5 is the cooling time of the weld and heat-affected zone from 800 to 500 °C. It is **not** the waiting time to the
   interpass limit, which comes from the cooling predictor (item 2).
6. **Energy** (`weldsense/energy.py`) — arc energy U·I·t → per length → heat input (× thermal efficiency) ·
   grid electricity = arc energy ÷ power-source efficiency, or an optional grid-meter reading per pass (MEASURED;
   it replaces only the grid estimate — U, I, t, L, v stay ENTERED) → estimated CO₂ (CEA factor). Checks that
   pass length ÷ arc-on time agrees with travel speed; pulsed MAG values labelled as estimates. Shielding gas, filler
   metal and auxiliary equipment are not included. Example (24 V, 200 A, 60 s, power-source efficiency 0.85 ASSUMED,
   0.675 kg CO₂/kWh): arc 0.080 kWh, grid 0.0941 kWh, 63.5 g CO₂. The thermal efficiency (also 0.85) is a different
   quantity and is used only for heat input.
7. **Copilot** (`weldsense/copilot.py`, `weldsense/gemini.py`) — Gemini **explains** the engine's fact sheet; it
   is instructed not to set or recommend parameters, and replies that do are rejected. Every number in a Gemini
   reply goes through a **quantity-level consistency check** (a current against currents, a temperature against
   temperatures…); "Set current to 12 A" is rejected even when the gas flow is 12 L/min. This is a guardrail, not a
   guarantee: it cannot judge whether the wording of an explanation is right. Rejected or failed replies fall back
   to labelled predefined answers. English and Hindi.

## What is real — provenance of every value

| Kind | Examples | Shown as |
|---|---|---|
| MEASURED | bench readings from a physical sensor (`data/bench/live/`) | green tag |
| ENTERED | WPS limits, welding parameters, ambient | blue tag |
| PUBLISHED | paper data, CEA factor, material properties | purple tag |
| CALCULATED | wait time, forecasts, t8/5, energy, diffusivity, status | orange tag |
| SIMULATED | the S355 welding job, the simulated bench run and `data/bench/example_SIMULATED/` | pink tag |
| ASSUMED | MAG thermal efficiency (0.85 EN 1011-2 Annex D; 0.80 EN 1011-1 as a sensitivity case), power-source efficiency, example limits, and every PRESET input (ambient, U, I, v, L, t) until the user confirms it | grey tag |

## Evidence so far

**t8/5 estimate vs published data — PROVISIONAL sensitivity analysis** (`scripts/validate_literature.py`,
`results/literature_validation.json`, `results/literature_sensitivity.csv`)

**Primary convention:** η = 0.85 for MAG, the value EN 1011-2:2001+A1:2003 Annex D itself gives (p. 44, process 135;
read in the standard text by a team reviewer), because the t8/5 formula is the Annex D formula. 0.80 (EN 1011-1:2009
Table 1) belongs to a different standard and is kept as a sensitivity case. This choice follows the standard text,
not the error size. **Primary result (PROVISIONAL): Brätz 11.9 % MAPE (bias +0.4 %) with η 0.85 and F = 0.9** —
provisional because the butt-weld Table D.1 factor and Brätz's joint configuration are not yet confirmed; Ren has
no primary result (configuration pending). All four combinations are reported below; no final accuracy claim yet.

| Combination | Brätz 2023 (17 reported mean conditions) | Ren 2026 (3 derived values) |
|---|---|---|
| η 0.80 (EN 1011-1, sensitivity), F = 1.0 (bead on plate) | 12.3 % (bias +1.7 %) | 18.4 % (+18.4 %) |
| η 0.80 (sensitivity), F = 0.9 (butt, runs between runs) | 13.2 % (−8.4 %) | 10.0 % (+6.5 %) |
| η 0.85 (EN 1011-2 Annex D), F = 1.0 | 15.5 % (+11.5 %) | 25.8 % (+25.8 %) |
| **η 0.85, F = 0.9 — primary for Brätz** | **11.9 % (+0.4 %)** | 13.2 % (+13.2 %) — Ren configuration pending |

Values are MAPE (mean absolute percentage error, bias in brackets). Applicable Table D.1 configuration: Brätz
F = 0.9 (provisional: multi-pass butt welds, t8/5 on the weld beads); Ren **pending** verification; Rogalski
bead on plate. Rogalski (12 **underwater** conditions) is reported separately: 347 % — the formula is not intended
for it. The η is applied to Brätz and Ren arc energy alike; Ren's own η = 0.88 is not used, so V1's earlier Ren
figure (30.2 %) is superseded. MAPE is an average over a dataset, **not an error band** for one estimate.
"Self-calibration" was re-tested for each combination; it only helps where raw EN 1011-2 is biased by the
convention, and is **not used**. The preheat effect is not claimed from these tables (Brätz rows 3–4 also differ
in grade and arc energy; observed trend only).

**Cooling predictor on hardware: two full bench runs recorded, formal validation not yet done.** The runs are in
`data/bench/live/` (heated aluminium block, target 70 °C). At the predefined point, 300 s after the peak, the predicted
wait was 9.0 % too long on 17 Dec 2026 (171 s) and 0.8 % too short on 18 Dec 2026 (20 s). Forecast quality was LOW at
both points. Repeated updates every 3 s (observations within two recordings, not independent trials) had a mean error of
66 s and 87 s, against 189 s and 309 s for a straight line through the same 180 s; the worst single errors were 6.4 and
5.5 minutes (`scripts/bench_results.py`, `results/bench_runs_summary.json`). The settings are still dev-3 and not frozen,
so this is evidence, not a validation. They were chosen on two trial runs of 16 Dec 2026 that are not in this repository. The other file in that folder is a short recording that ended when the USB connection dropped.

The validation protocol is ready (`scripts/bench_protocol.py`): record runs
with the ESP32 rig → tune on development runs → `freeze` (settings hash, SHA-256 content hash of every development
file, code version = hash of the forecasting/sensing code + Python/NumPy/SciPy versions) → `validate` on
independent runs. `validate` is a **physical** validation and refuses: unfrozen or changed settings, changed
forecasting code, any run not declared MEASURED or lacking `recorded_on`/`sensor`, any run without a recorded
heater-off time (a valid `heater_on` column — every value 1/0 or true/false, with an ON-to-OFF transition; blank or
unrecognised values count as unknown, never OFF — or a numeric `heater_off_s` in the manifest), files in `example_SIMULATED`,
and any file whose content matches a development file (renamed copies included), a simulated example, or another
validation file. It cannot prove a CSV came from a sensor — keep raw logs and rig photos. **Primary result is
run-level**: one prediction per run at a predefined point (the first prediction at or after 300 s after the peak —
the block keeps rising about 2 min after switch-off, so 60 s after heater-off had no prediction on the real runs;
frozen with the settings), so N
runs give N independent errors (MAE, median, max, bias, SD). The 15-s checkpoints within a run are reported only as
secondary information (they are not independent). `simulate-example` and
`develop` on simulated runs give a labelled **pipeline check only**, never a validation.

**The bench rig measures block temperature.** It can validate the cooling predictor (the main feature). It cannot
validate welding t8/5, HAZ or interpass behaviour of a real weld.

## Not in V1 (and not claimed)

- Machine, gas, current or fan control · gas savings · rework or savings percentages
- HAZ width (analytical models over-predict published widths 2–4×)
- Real-weld t8/5 measurement (needs its own thermocouple installation and plan)
- Copper; 316; temperature-dependent properties for 304/6061 beyond the stated approximations
- Live Gemini behaviour is tested with **mocked** responses in the test suite; check your own key with
  `scripts/check_gemini.py`.

## Things the team must still verify

- Material property values against their cited sources (`team_verified` flags in `data/materials.json`).
- EN 1011-2 Annex D constants and the Table D.1 shape factors (butt weld between runs 0.9; bead on plate 1.0;
  T-joint fillet range) against the standard text; record the result in `config/en1011_conventions.json`.
  (MAG efficiency 0.85 and the corner-fillet range 0.9–0.67 have been read in the standard by a team reviewer.)
- Ren 2026 joint configuration (Table D.1 row) in the paper.

## Live ESP32 input (Bench Demonstration mode)

Firmware: `hardware/esp32_weldsense_bench/esp32_weldsense_bench.ino` (ESP32 + MAX6675, a row every 0.5 s).
In the dashboard: **Bench Demonstration → Temperature data: ESP32 serial → COM port, baud 115200, folder, file name →
Connect**. The dashboard then owns the port (close the Arduino Serial Monitor and `bench_logger.py` first), updates
every 1–5 s, and records the raw CSV, an events file and a `runs.json` entry automatically: no CSV upload.

- **No fan in V1**: the block cools in still air (the CSV keeps a `fan_on` column, always 0, for compatibility).
- **Mark Heater ON / OFF** send the firmware's keys; the ESP32 writes the state into its rows with
  its own clock. They are **OPERATOR-REPORTED**: WeldSense does not measure heater current and switches nothing.
- The ESP32 restarts when the port opens: connect **before** switching the heater on. If its clock jumps back during a
  run (restart), recording stops with an error; start a new run.
- The ESP32's warnings appear on the page while they hold: an orange banner "switch the heater OFF now" at
  `HEAT_OFF_C` (90 °C in the shipped firmware) — based on the MEASURED temperature, so it also fires if Mark Heater ON
  was never pressed — and a red DANGER banner at `MAX_SAFE_C` (120 °C), on a sensor fault while the heater is ON, or if
  the block keeps rising after heater OFF. They are reminders: WeldSense cannot switch the heater.
- The dashboard also warns when the measured block temperature rises ≥ 3 °C in 60 s while the heater is marked OFF
  (forgot Mark Heater ON, or the heater is not really off; the first 180 s after Mark Heater OFF are ignored as normal
  overshoot).
- "ESP32 messages" groups repeated warnings (time range and count) so they cannot push heater events out; the events
  file keeps every line.
- Time to the demo target: a number while waiting (forecast horizon 2 h, settings dev-3), "more than 120 min" beyond
  it, "not falling yet" at the peak after switch-off, and "reached" once the block is at or below the target.
- If rows stop arriving for 5 s, the page shows **no data** (USB unplugged?), the live clock keeps running so the sensor
  check shows STALE and the forecast is switched off. A lost connection ends the session with an error screen; the error
  is written to the events file and the rows so far stay saved. Disconnect ends the run even if the USB driver stops
  answering.
- If you change the ambient or the demo target during a run, `runs.json` keeps the final values, the values at connect
  (`settings_at_connect`) and each change with its time; the change is also logged in the events file — once it has
  stayed the same for 3 s, so stepping 150 → 70 with the +/- buttons is one entry.
- A tab opened or reloaded during a recording takes the recording's settings (it cannot send defaults back into it);
  only a change made in a tab is sent.
- `runs.json` is updated every 30 s while recording, so a crash or a closed program still leaves the correct row count
  (marked `recording_complete: false`). Always press **Disconnect and finish the run** to close the port and mark the
  run complete. Restarting Python mid-run starts a NEW file — the raw files are never joined or edited.
- One session per port per dashboard process; reloading the page or a second tab reuses it. The live view refreshes
  itself (Streamlit fragment), so old page elements are cleared on every refresh. Replay is a normal page; Play steps
  through the record and switches itself off at the end.
- Copilot: one audience (engineer), English or Hindi. Without Gemini every listed question type has its own answer
  (time left, cooling so far / total cooling time, status, forecast quality, how the forecast works, cooling yet,
  sensor, safety, real-weld meaning, validation, summary); other questions get a list of what it can answer instead of
  a guess. Gemini waits up to 30 s per model.
- Tested with a simulated serial device (`tests/test_copilot_engine.py`, `tests/test_live_fixes.py`) and checked in a
  browser against a fake ESP32 replaying the first real run. First hardware run: 16 Dec 2026 (trial, not validation; not in this repository).

