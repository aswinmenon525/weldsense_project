# Bench rig: hardware, firmware and logger

This rig is used in **Bench Demonstration Mode** only. It heats an aluminium block, lets it cool, and gives WeldSense real temperature readings to predict from. The block is a stand-in for a heated plate. It is not a weld or a welded part.

**Nothing on the rig is switched by software.** A person switches the heater by hand. The ESP32 only measures, records and prints warnings.

## Parts

| Part | What it does |
|---|---|
| ESP32 development board | Reads the sensor every 0.5 s and sends the reading to the laptop over USB |
| MAX6675 module | Turns the thermocouple signal into a temperature, 0 to 1023.75 °C in 0.25 °C steps |
| K-type thermocouple | Measures the block temperature |
| Cartridge heater | Heats the block; mains powered, switched by hand |
| Aluminium block | The part that is heated and cooled |
| Laptop | Runs the dashboard and saves the raw CSV |

There is no fan in V1. The block cools in still air. The `f` key and the `fan_on` column are still in the firmware so that the file format stays the same, and `fan_on` is always 0 in our recordings.

## Files

- `esp32_weldsense_bench/esp32_weldsense_bench.ino`: the ESP32 firmware, for the Arduino IDE. It needs no extra library.
- `bench_logger.py`: an optional command-line logger. The dashboard can record a run by itself, so you only need this if you are not using the dashboard.

## Wiring

| MAX6675 | ESP32 |
|---|---|
| VCC | **3V3** (not VIN or 5 V) |
| GND | GND |
| SCK | GPIO 18 |
| SO | GPIO 19 |
| CS | GPIO 27 |
| T+ / T− | the thermocouple. If the reading falls when you warm the tip, swap the two wires |

Nothing from the heater connects to the ESP32.

## Safety

The heater runs on mains voltage, and neither the ESP32 nor WeldSense can switch it off.

- Before use, have the heater wiring inspected by a lab technician or a qualified electrician: insulation, fuse and earthing.
- Fit an independent thermal cut-off to the block.
- Put the block on a heat-resistant base, use only insulation rated for the temperature, and keep a fire extinguisher nearby.
- Never leave the rig while the heater is on.

### Warnings printed by the ESP32

They use the **measured** temperature, so they work even if you forgot to mark the heater ON. The limits are `HEAT_OFF_C` (90 °C) and `MAX_SAFE_C` (120 °C) at the top of the `.ino` file.

| Condition | Message |
|---|---|
| 90 °C or more, heater marked ON | Switch the heater OFF now, then press `o` |
| 90 °C or more and still rising, heater marked OFF (`h` never pressed, or more than 180 s after `o`) | Block rising above the heater-off temperature, switch the heater OFF now |
| 120 °C or more | DANGER: switch off and unplug. If it is already marked OFF: make sure it is unplugged and let it cool |
| Invalid sensor for 3 s, heater marked ON | DANGER: switch the heater OFF now |
| Rising 3 °C or more in 30 s, more than 180 s after `o` | Check that the heater is really OFF |

### The block keeps heating after switch-off

| Recording | Heater marked OFF at | Peak | Time to peak |
|---|---|---|---|
| 17 December 2026 | 104.0 °C | 115.25 °C | 170 s |
| 18 December 2026 | 127.25 °C | 132.5 °C | 105 s |

In both of our recordings the heater was switched off later than the 90 °C reminder, and on 18 December the block passed the 120 °C danger limit. **Do not copy that.** Switch off at the reminder, and expect the temperature to rise by roughly 5 to 11 °C afterwards.

## Record a run with the dashboard

1. Upload the firmware and close the Arduino Serial Monitor.
2. Start the dashboard and choose **Bench Demonstration**, then **ESP32 serial**.
3. Measure the room temperature and enter it. Set the demo target to 70 °C. Confirm both.
4. Pick the COM port (115200 baud) and press **Connect**. Wait for readings.
5. Switch the heater ON and press **Mark Heater ON**.
6. At the 90 °C reminder, switch the heater OFF and press **Mark Heater OFF**.
7. Let the block cool below 70 °C. One run is one file, so do not restart in between.
8. Press **Disconnect and finish the run**.

The dashboard saves the raw CSV, an events file and an entry in `runs.json`.

## Record a run with the logger instead

Never use the logger and the dashboard on the same port at the same time.

```powershell
python hardware\bench_logger.py --port COM5 --out data\bench\dev\run01.csv --ambient 27.5 --target 70 --notes "aluminium block"
```

Type a key and press Enter **at the moment you switch**:

| Key | Meaning |
|---|---|
| `h` | I switched the heater ON |
| `o` | I switched the heater OFF |
| `q` | Stop and save the run |

In the Arduino Serial Monitor you can also send `r` for a readable display and `c` for CSV output. Heater states are what the operator reports. They are not measured from the heater current.

Each CSV row is `time_s,temp_C,heater_on,fan_on`, for example `30.0,32.50,1,0`. The temperature is left empty when the thermocouple is open or the reading is invalid.

## Development and validation runs

Development runs go in `data\bench\dev\`. After `python scripts\bench_protocol.py develop data\bench\dev` and then `freeze`, record **new** runs in `data\bench\validation\` and run `validate`. Never edit a recorded CSV, and never reuse a development run for validation. We have not frozen the settings or done this validation yet.

## What has been checked

- The full chain (thermocouple, MAX6675, ESP32, USB, dashboard) was used for the two recordings in `data/bench/live/`.
- The automated tests use a simulated serial device. They do not test the physical board.
