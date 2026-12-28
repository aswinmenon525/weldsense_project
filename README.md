# WeldSense

WeldSense tells a welder how long to wait before starting the next pass. It reads the plate temperature, works out how the metal is cooling, and shows either WAIT with the time left or that the plate is ready.

We are four students at VIT, and we built it for the Schneider Electric Yuva Yodha Energy Tech Hackathon (Challenge 04, Smart Manufacturing).

<img src="docs/bench_rig.jpg" alt="Our bench rig: ESP32 and MAX6675 on a breadboard, with a heater and thermocouple in an aluminium block" width="360">

That is our test rig. We don't weld on it. A heater warms an aluminium block, we switch the heater off by hand, and WeldSense predicts when the block will be down to 70 °C.

[Watch the demo video](https://youtu.be/2kFpJs5r_d8) (5 minutes): a full live run on the rig, from heating to 70 °C.

## Why

In multi-pass welding, the plate has to cool below a set limit (the interpass temperature) before the next pass. A contact thermometer or a temperature crayon tells you how hot the plate is now. Neither tells you how many minutes are left, so people guess.

## Run it

You need Python. These commands are for Windows PowerShell.

```powershell
git clone https://github.com/aswinmenon525/weldsense_project.git
cd weldsense_project
python -m venv .venv
& ".\.venv\Scripts\Activate.ps1"
pip install -r requirements.txt
streamlit run app\dashboard.py
```

It opens at http://localhost:8501 with a simulated welding job. To see real data without the rig:

1. Choose **Bench Demonstration**, then **CSV replay (logged data)**.
2. Upload `data/bench/live/run_20261217_111145.csv` and mark it as recorded by a physical sensor.
3. Set the ambient temperature to 26 °C and the demo target to 70 °C, then move the time slider.

The tests run with `python -m pytest -q`. There are 113.

The Copilot works without a key, using built-in answers. For Gemini, copy `.env.example` to `.env`, add your key, and check it with `python scripts\check_gemini.py`.

If you have the rig, the wiring, firmware and safety notes are in [hardware/README.md](hardware/README.md). Connect the dashboard before you switch the heater on, because the ESP32 restarts when the port opens.

## How it works

![Architecture](docs/WeldSense_Architecture.png)

An ESP32 reads a K-type thermocouple through a MAX6675 every half second. If a reading is out of range, stuck, missing or jumps too far, the dashboard says CHECK SENSOR and gives no advice.

For the prediction, we fit a cooling curve with convection and radiation terms to the last three minutes of readings. We fit it to the readings so that we don't have to know the block's mass, shape or surface.

The block keeps getting hotter for about two minutes after the heater goes off. Predictions made around that point were our worst ones, so WeldSense now gives no time until the cooling has settled.

Fixed rules make the decision, not AI. Gemini only explains the result, in English or Hindi. The code checks every number in its reply against our own values and throws the reply away if one doesn't match.

![The Copilot explaining a replay of the 18 December run](docs/copilot.jpg)

This is a replay of the 18 December run. The forecast at that moment was 2,161 s and the block actually took 1,947 s, so it was about three and a half minutes too long.

There is also a welding mode for S355 steel. It estimates t8/5, the time the next weld will take to cool from 800 to 500 °C, using EN 1011-2, along with the electricity and CO₂ for each pass. It runs on a simulated job for now.

## Results so far

We have two full runs from the rig. For each one we take a single prediction, five minutes after the peak temperature, and compare it with what happened:

| Run | Predicted wait | Actual wait | Error |
|---|---|---|---|
| 17 Dec 2026 | 34 min 28 s | 31 min 37 s | 9.0 % too long |
| 18 Dec 2026 | 40 min 19 s | 40 min 40 s | 0.8 % too short |

WeldSense rated its own forecast as low quality at that point in both runs. It updates the forecast as more readings come in.

The t8/5 formula is off by 11.9 % on average against 17 published welding conditions (Brätz et al., 2023). That number is provisional, because we still have to confirm which joint factor applies to those welds. Run `python scripts\validate_literature.py` to reproduce it.

## What it can't do yet

- We haven't tested it on a real weld. The rig tests the cooling prediction and nothing else.
- Two runs don't validate it. The prediction settings are still marked `dev-3` and aren't frozen.
- We don't claim any savings in time, gas or energy, because we haven't measured any.
- It only gives advice. It can't switch off the heater or control a welding machine.
- We still have to check some material values against their sources. They are marked in `data/materials.json`.

The short 17 December file in `data/bench/live/` is from when the USB connection dropped. We left out three other short recordings because the heater was never on. Files under `example_SIMULATED` are simulated, as the name says.

The status rules, efficiency assumptions, validation steps and live-mode behaviour are in [docs/REFERENCE.md](docs/REFERENCE.md).

## Licence

MIT. See [LICENSE](LICENSE).

Team WeldSense: Ethan John Thoppil, Aswin Menon, Samuel John Saju and Deign Thomas. We used AI tools to help build the dashboard website.
