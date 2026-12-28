# WeldSense bench rig — firmware and logger (manual heater; no fan in V1)

Status: ESP32 DevKit + MAX6675 + K-type thermocouple. The **heater is switched by hand** (no fan in V1 — the `f` key
and `fan_on` column stay in the firmware for later, always 0 if unused); the ESP32 only
measures and records. The firmware logic (MAX6675 bit reading, 0.5 s rows, readable/CSV output, warnings) and the
logger were checked on a computer against a SIMULATED MAX6675; the MAX6675 reading was also seen working on the team's
board (room temperature, warming when held). An SSR-switched heater is a possible future rig improvement, not V1.

## Files
- `esp32_weldsense_bench/esp32_weldsense_bench.ino` — ESP32 firmware (Arduino IDE, no extra library).
- `bench_logger.py` — laptop logger: switches the ESP32 to CSV, saves the raw CSV, forwards your keys, writes the run
  into `runs.json` (kind MEASURED, recorded_on, sensor, heater_state_source, ambient, target).

## Wiring
| MAX6675 | ESP32 |
|---|---|
| VCC / GND | **3V3** (not VIN/5 V) / GND |
| SCK / SO / CS | GPIO 18 / GPIO 19 / GPIO 27 |
| T+ / T− | thermocouple (if the reading falls when you hold the tip, swap them) |

Heater: the existing hand-switched arrangement, **inspected by a VIT lab technician or qualified electrician**
(insulation, fuse, earthing, independent thermal cut-off on the block). Nothing from the heater connects to the ESP32.

## Keys (Serial Monitor or logger)
`h` heater switched ON · `o` heater switched OFF · `f` fan switched (not used in V1) · `r` readable display · `c` CSV.
Press `h`/`o`/`f` **at the moment you switch**. These are operator-reported events, not measured currents.

## Warnings (the ESP32 cannot cut the power)
Values as shipped in the sketch (`HEAT_OFF_C` = 90 °C, `MAX_SAFE_C` = 120 °C; change them at the top of the .ino).
They are based on the MEASURED temperature, so they work even if `h` was never pressed.
- ≥ 90 °C with the heater reported ON: "switch the heater OFF now, then press o".
- ≥ 90 °C and still rising while the heater is marked OFF (`h` never pressed, or more than 180 s after `o`):
  "Block rising above the heater-off temperature … switch the heater OFF now".
- ≥ 120 °C, or sensor invalid while the heater is ON: DANGER message.
- Still rising ≥ 3 °C per 30 s, more than 180 s after you pressed `o`: "check that the heater is really OFF".
- Above 120 °C with the heater marked OFF, the DANGER line says "make sure it is UNPLUGGED, keep clear, let it cool"
  instead of "switch it off". (180 s: on the real rig the block kept rising about 2 min after switch-off.)
- Expect about 10 °C of overshoot after switching off (first trial run, 16 Dec 2026: off near 115 °C, peak 125 °C).

## One experiment
1. Room temperature measured; block on bricks/tiles; fire extinguisher nearby.
2. `py hardware\bench_logger.py --port COM5 --out data\bench\dev\run01.csv --ambient 27.5 --notes "aluminium block on bricks"`
3. Switch the heater ON → type `h` + Enter.
4. At about 90 °C (the reminder appears) switch the heater OFF → type `o` + Enter.
5. Let it cool below your demo target (e.g. 70 °C). Do not restart the program before then: one run = one file.
6. Type `q` + Enter. Never leave the rig while the heater is on.
7. Dashboard: Bench mode → CSV replay → the file → "a physical sensor (MEASURED)". The prediction at each moment uses
   only the readings up to that moment.

**Live alternative (no logger, no upload):** in the dashboard choose Bench Demonstration → ESP32 serial → COM4 →
Connect, and use the Mark Heater buttons instead of the h / o keys. The dashboard records the same CSV,
events file and runs.json entry. Use either the logger or the live dashboard for a run — never both on one port.

## Development vs validation
Development runs → `data\bench\dev\` → `py scripts\bench_protocol.py develop data\bench\dev` → `freeze` → NEW runs into
`data\bench\validation\` → `validate`. Never edit a recorded CSV; never reuse a development run for validation.
