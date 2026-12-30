# WeldSense

WeldSense is a low-cost thermal digital-twin prototype for multi-pass welding. It monitors temperature, estimates how the metal will cool, and tells the operator whether to wait and for roughly how long.

**Where it stands today:** our physical demonstration uses a heated aluminium block, not a weld. The welding side of the application runs on simulated or replayed data. Validation on real welds is still pending.

Team WeldSense, VIT. Built for the Schneider Electric Yuva Yodha Energy Tech Hackathon 2026, Challenge 04 (Smart Manufacturing).

[Watch the demo video](https://youtu.be/2kFpJs5r_d8) (5 minutes, a live run on the bench rig) · [Run it](#install-and-run) · [Results](#experimental-results) · [Limitations](#limitations)

## The problem

In multi-pass welding, the plate has to cool below a set limit, the maximum interpass temperature, before the next pass. A contact thermometer or temperature crayon shows how hot the plate is now. Neither shows how many minutes are left, so the wait is often a guess. Starting too early breaks the welding procedure. Waiting too long leaves the welder and the machine idle.

We have not measured how much time workshops lose this way. That is part of the planned pilot.

## Two separate modes

| | Bench Demonstration Mode | Welding Application Mode |
|---|---|---|
| Purpose | Test the cooling prediction on real hardware | Show the proposed use in multi-pass welding |
| Temperature data | **Real** readings from our rig, live or replayed | **Simulated** job, or a replayed CSV log |
| What is heated | An aluminium block, as a stand-in for a heated plate | An S355 steel plate, in simulation |
| Hardware | ESP32, MAX6675, K-type thermocouple, cartridge heater | None connected |
| Limit used | Demo target, 70 °C in our demonstration | Limits from a welding procedure (WPS), or marked example values |
| Extra calculations | None | t8/5, electricity and CO₂ per pass |
| Validated on real welds? | No. It is not a weld | No. Not yet tested with real S355 welds |

In both modes WeldSense only advises. It does not control the heater, welding machine, welding current, shielding gas or a fan, and it does not start or stop any equipment. On the rig, a person switches the heater by hand.

<img src="docs/bench_rig.jpg" alt="Bench rig: an ESP32 and MAX6675 on a breadboard, connected to a thermocouple in an aluminium block with a cartridge heater" width="340">

*Bench Demonstration Mode: our rig. The aluminium block is not a welded part.*

![Dashboard in Welding Application Mode with a simulated S355 job](docs/welding_mode_simulated.png)

*Welding Application Mode: the temperatures shown are simulated, and the limits are examples, not a real WPS.*

## How it works

![System architecture showing the two modes and the shared engine](docs/WeldSense_Architecture.png)

### Hardware (bench mode only)

```
cartridge heater (switched by hand) → aluminium block → K-type thermocouple → MAX6675 → ESP32 → USB serial → laptop
```

The ESP32 takes a reading every 0.5 seconds. It prints reminders at 90 °C and 120 °C, but it cannot cut the heater's power. Wiring, firmware and safety notes are in [hardware/README.md](hardware/README.md).

### Software

| Folder | What is in it |
|---|---|
| `app/` | The Streamlit dashboard |
| `weldsense/` | The engine: sensor checks, cooling forecast, status rules, t8/5, energy, Copilot |
| `hardware/` | ESP32 firmware and an optional command-line logger |
| `config/` | Forecast settings, EN 1011-2 conventions, grid emission factor |
| `data/` | Bench recordings, simulated examples, published data, material properties |
| `scripts/` | Scripts that reproduce the results, and the bench validation procedure |
| `results/` | The output of those scripts |
| `tests/` | Automated tests |
| `docs/` | Detailed [reference](docs/REFERENCE.md) and diagrams |

### Cooling prediction

1. **Read.** The ESP32 sends the temperature over USB. Missing, stale, out-of-range or suddenly jumping readings are rejected.
2. **Smooth for display.** A Kalman filter smooths one temperature shown on screen. The forecast does not use it. It is fitted to the valid raw readings.
3. **Fit.** A cooling curve with convection and radiation terms is fitted to the last 180 seconds by nonlinear least squares:

   `dT/dt = -a(T - Ta) - b[(T + 273.15)^4 - (Ta + 273.15)^4]`

   `T` is the measured temperature and `Ta` the entered room temperature, both in °C. `a` and `b` are fitted, so the block's mass, shape and surface do not have to be known.
4. **Predict.** The fitted curve is extended to the target to get the remaining time. It is refitted as new readings arrive.
5. **Grade.** The forecast is marked HIGH, MEDIUM or LOW from the number of readings, the time they cover, the fit error, and how far ahead the curve is extended. This is not a statistical confidence level.

**Why there is no forecast straight after switch-off.** The block keeps warming after the heater goes off, because heat is still spreading inside it. In our two recordings the peak came 170 and 105 seconds later. Just after the peak, cooling is still speeding up, while the model assumes it slows down. WeldSense therefore waits for the curve to settle. The first forecast came about 4 minutes after the peak in both runs.

We have only tried this on one aluminium block in still air. We do not claim that it works for every material or welding condition.

### Decision rules

Fixed rules in [`weldsense/status.py`](weldsense/status.py) compare the latest **measured** temperature with the limit. A forecast alone never produces a "go".

| Meaning | Bench mode shows | Welding mode shows |
|---|---|---|
| GO | DEMO TARGET REACHED | THERMAL READY |
| WAIT | WAIT, with the estimated time | WAIT, with the estimated time |
| CHECK SENSOR | NO GO: CHECK SENSOR | NO GO: CHECK SENSOR |

Other states cover heating, missing limits and a plate below its minimum preheat. In welding mode, THERMAL READY means only that the temperature is within the entered limits. Every other WPS requirement still applies.

### What Gemini does and does not do

Gemini is an optional explanation assistant called the Copilot. It can answer questions about the current result in English or Hindi. It does not measure, predict or decide, and it does not judge whether the next pass is safe.

- The readings, the forecast and the decision all work without Gemini or the internet.
- Predefined answers are stored in the application, separate from Gemini. They are used when there is no key or connection, or when a Gemini reply is rejected.
- The numbers in a Gemini reply are compared with the engine's values for the same kind of quantity. A reply that fails is thrown away. This is a guardrail. It cannot guarantee that the wording of an explanation is correct.
- With a key set, the job's fact sheet is sent to Google.

![Copilot explaining a replay of the 18 December bench recording](docs/copilot.jpg)

*Bench mode, replaying the 18 December recording. The forecast at that moment was 2,161 s and the block took 1,947 s, so it was about three and a half minutes too long.*

## Welding calculations

These belong to Welding Application Mode. They are **calculated examples, not measurements**.

### t8/5 is not the waiting time

t8/5 is the time the weld and its heat-affected zone take to cool from 800 °C to 500 °C. It lasts seconds and affects the steel's hardness and toughness. The wait for the interpass temperature is a separate, much longer period. The two are linked, because a hotter plate gives the next weld a longer t8/5, but one cannot be used in place of the other.

For an S355 butt weld using EN 1011-2 Annex D (6 mm plate, 24 V, 200 A, 5 mm/s, MAG thermal efficiency 0.85, shape factor 0.9), the arc energy is 0.96 kJ/mm and the heat input 0.816 kJ/mm:

| Plate temperature before the pass | Calculated t8/5 |
|---|---|
| 20 °C | 18.92 s |
| 150 °C | 35.27 s |
| 250 °C | 68.15 s |

### Electricity and CO₂ per pass

Example: 24 V, 200 A, 60 seconds of arc time, an assumed power-source efficiency of 85 %, and the Indian grid factor of 0.675 kg CO₂/kWh (CEA, FY 2025-26).

| Quantity | Estimate |
|---|---|
| Arc electricity | 0.080 kWh |
| Electricity from the grid | 0.094 kWh |
| CO₂ from that electricity | about 64 g |

- These are estimates from entered or assumed values. We have not metered a welding machine.
- The 0.85 thermal efficiency above is the share of arc heat that enters the plate. The 85 % power-source efficiency is electrical. They happen to have the same value but are never mixed.
- Shielding gas, filler metal and auxiliary equipment are not included.
- We have not measured any energy or CO₂ saving, and we do not claim one. Any benefit has to be shown in real workshop trials.

## Install and run

You need Python 3.12 or newer. These commands are for Windows PowerShell.

```powershell
git clone https://github.com/aswinmenon525/weldsense_project.git
cd weldsense_project
python -m venv .venv
& ".\.venv\Scripts\Activate.ps1"
pip install -r requirements.txt
streamlit run app\dashboard.py
```

The dashboard opens at http://localhost:8501 in Welding Application Mode with a simulated job.

**Replay our real bench data (no hardware needed)**

1. Choose **Bench Demonstration**, then **CSV replay (logged data)**.
2. Upload `data/bench/live/run_20261217_111145.csv` and mark it as recorded by a physical sensor.
3. Set the ambient temperature to 26 °C and the demo target to 70 °C, then move the time slider. The target starts at 150 °C, which suits only the built-in simulation.

**Connect the ESP32**

1. Wire the MAX6675 as shown in [hardware/README.md](hardware/README.md).
2. Open `hardware/esp32_weldsense_bench/esp32_weldsense_bench.ino` in the Arduino IDE, select your ESP32 board and port, and upload it. No extra library is needed.
3. Close the Arduino Serial Monitor, because only one program can use the port.
4. In the dashboard choose **Bench Demonstration**, then **ESP32 serial**. Set the room temperature and the 70 °C target, pick the COM port (115200 baud) and press **Connect**.
5. Check that readings arrive **before** you switch the heater on. The ESP32 restarts when the port opens.
6. Press **Mark Heater ON** and **Mark Heater OFF** when you switch the heater. These buttons only record what you did.

**Turn on Gemini (optional)**

Copy `.env.example` to `.env`, add your own `GEMINI_API_KEY`, and check it with `python scripts\check_gemini.py`. The key is read from the environment, `.env` or Streamlit secrets, and Git ignores both local files.

**Run the tests**

```powershell
python -m pytest -q
```

There are 121 tests, and all of them pass. They cover the calculations, sensor checks, status rules, Copilot guardrail and the numbers quoted in this README. They use a simulated ESP32 and mocked Gemini replies, so they do not test real hardware or the live Gemini service.

## Experimental results

### Bench recordings (real data, aluminium block)

For each recording we compare one prediction with what happened. It is made at a fixed checkpoint, five minutes after the temperature peak.

| | 17 December 2026 | 18 December 2026 |
|---|---|---|
| Readings | 6,110 | 7,249 |
| Recording length | 51 min | 60 min |
| Predicted wait to 70 °C | 34 min 28 s | 40 min 19 s |
| Actual wait | 31 min 37 s | 40 min 40 s |
| Error | 171 s, 9.0 % too long | 20 s, 0.8 % too short |
| **Forecast quality at the checkpoint** | **LOW** | **LOW** |
| Settings | dev-3, not frozen | dev-3, not frozen |

The quality was LOW because the forecast looked more than 11 times further ahead than the 3 minutes of readings it was fitted to. Two runs are early evidence, not a validation.

We also made a new prediction every 3 seconds until the block reached 70 °C, and compared it with a simple baseline: a straight line through the same last 180 seconds. These are **repeated observations within two recordings, not independent trials**.

| | 17 December | 18 December |
|---|---|---|
| Mean error, WeldSense | 66 s | 87 s |
| Mean error, straight line | 189 s | 309 s |
| Error compared with the straight line | about 65 % lower | about 72 % lower |
| WeldSense updates within 2 minutes | 88 % | 79 % |
| WeldSense updates that were too early | 10 %, by up to 48 s | 17 %, by up to 91 s |
| Worst single WeldSense error | 6.4 min | 5.5 min |

![Prediction error over time for WeldSense and the straight-line baseline in both recordings](results/fig_bench_runs.png)

*Both methods get closer as the block nears 70 °C. WeldSense's early forecasts still jump by several minutes.*

The 65 % and 72 % describe prediction error against a simple baseline on two bench recordings. They say nothing about productivity, welding efficiency or energy use. `python scripts\bench_results.py` reproduces every number and the chart in about a minute.

### Comparison with published research (not our experiments)

We performed a preliminary comparison of the t8/5 calculation against 17 published mean welding conditions reported in Brätz et al. (2023), obtaining a provisional MAPE (mean absolute percentage error) of approximately 11.9 %. The joint configuration factor remains subject to confirmation, and further independent validation is required.

The 17 values are means from Table 3 of the paper. They are not 17 independent welds, and we did not make them. The paper covers 10 and 20 mm plates, so our 6 mm example is outside its range. `python scripts\validate_literature.py` reproduces the figure and shows how it changes with other assumptions.

## Limitations

- No real weld has been tested. The rig checks the cooling prediction on a heated block and nothing else.
- There are only two full bench recordings, from one block in still air, both graded LOW at the checkpoint.
- The forecast settings are development settings (`dev-3`). We chose them using two trial runs from 16 December, which are not in this repository.
- The heater state is what the operator reports. WeldSense does not measure heater current.
- Some material properties and EN 1011-2 factors still have to be checked against their sources. They are marked in `data/materials.json` and `config/en1011_conventions.json`.
- The software does not predict the width of the heat-affected zone, hardness, cracking or weld quality.

`data/bench/live/` also holds a short 17 December file from a test where the USB connection dropped. We left out three other short recordings because the heater was never on. Everything under `data/bench/example_SIMULATED/` is simulated.

## Next steps

None of this has been done yet.

1. Freeze the prediction settings and validate them on new, independent bench runs. The procedure is ready in `scripts/bench_protocol.py`.
2. Test with real S355 welds in the VIT welding laboratory.
3. Compare predicted and measured cooling between passes.
4. Study the heat-affected zone by sectioning, etching and inspecting the welds.
5. Run an advice-only pilot at two or three local workshops.
6. In the pilot, measure interpass waiting time, idle energy of the welding machine, energy per metre of accepted weld, rework, throughput, weld quality and WPS compliance.
7. After that, look at more materials and closer integration with industrial equipment.

## References and data sources

- Brätz O., von Arnim M., Eichler S., Gericke A., Hildebrand J., Bergmann J.P., Kuhlmann U., Henkel K.-M. (2023). Mechanical properties of MAG butt welded dissimilar structural steel joints with varying strength from grade S355 up to S960. *Welding in the World* 67, 2791–2802. https://doi.org/10.1007/s40194-023-01600-9
- EN 1011-2:2001+A1:2003, Welding: Recommendations for welding of metallic materials, Part 2: Arc welding of ferritic steels, Annex D.
- Central Electricity Authority (2026). CO₂ Baseline Database for the Indian Power Sector, User Guide, Version 22.0. [PDF](https://cea.nic.in/api/cdm-report-version/view-pdf/en/82)
- Bench recordings: our own rig, 17 and 18 December 2026, in `data/bench/live/`.

Two more papers used in the t8/5 sensitivity check, and what we took from each source, are listed in [data/literature/SOURCES.md](data/literature/SOURCES.md). Sources for material properties are in `data/materials.json`.

## Licence and team

MIT. See [LICENSE](LICENSE).

Ethan John Thoppil (team lead), Aswin Menon, Samuel John Saju and Deign Thomas. We used AI tools to help build the dashboard website.
