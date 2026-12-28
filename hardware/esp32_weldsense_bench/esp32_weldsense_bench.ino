// WeldSense V1 — bench rig firmware (ESP32 + MAX6675 + K-type thermocouple; heater and fan switched BY HAND)
//
// What it does
//   * Reads the MAX6675 every 0.5 s and prints one line over USB serial (115200 baud), in one of two modes:
//       READABLE (default, for the Serial Monitor):
//         > Time   30.0 s | Temp   32.50 °C | Heater OFF | Fan OFF
//       CSV (for recording; the logger switches to it automatically by sending  c ):
//         time_s,temp_C,heater_on,fan_on
//     The temperature is left EMPTY (CSV) or shown as "----" (readable) when the thermocouple is open or the
//     reading is invalid (WeldSense treats that as a dropout, never as a temperature).
//   * The heater and the fan are switched BY HAND. The ESP32 does NOT switch anything. When you switch one, press
//     its key at that moment; the ESP32 records it in the heater_on / fan_on columns with its own clock:
//         h = I switched the heater ON      o = I switched the heater OFF      f = I switched the fan (toggle)
//     So heater_on / fan_on are OPERATOR-REPORTED events, not measurements of current.
//   * Warnings only (it cannot cut the power). They are based on the MEASURED temperature, so they still work if
//     you forgot to press h:
//       - above HEAT_OFF_C with the heater reported ON -> "switch the heater OFF now";
//       - above HEAT_OFF_C and still rising while the heater is marked OFF (h never pressed, or more than
//         RISE_CHECK_AFTER_S (180 s) after o) -> "rising above the heater-off temperature — switch the heater OFF now";
//       - above MAX_SAFE_C, or an invalid sensor while the heater is reported ON -> DANGER;
//       - rising STILL_RISING_C within 30 s, more than RISE_CHECK_AFTER_S after o -> "check that the heater is OFF".
//     An independent thermal cut-off fuse on the block is still required. Never leave the rig unattended.
//
// Other commands:  r = readable display   c = CSV output (the logger sends this itself)
//
// Wiring (MAX6675 on 3.3 V — NOT on VIN/5 V)
//   MAX6675  VCC->3V3  GND->GND  SCK->GPIO18  SO->GPIO19  CS->GPIO27   (T+ / T- to the thermocouple)
//   Heater: existing hand-switched arrangement, inspected by a qualified person (insulation, fuse, earth,
//   independent over-temperature cut-off). Nothing from the heater is connected to the ESP32.
//
// MAX6675 facts used: 12-bit, 0.25 °C per bit, 0 to 1023.75 °C, ~220 ms conversion, bit D2 = thermocouple open.
// The MAX6675 is read by simple bit-banging (the same method as the widely used Adafruit MAX6675 library), so no
// bus-mode or unused-pin settings can be wrong. No extra library is needed.

// ---------------- settings (change here) ----------------
const int   PIN_SCK       = 18;
const int   PIN_SO        = 19;
const int   PIN_CS        = 27;
const float HEAT_OFF_C    = 90.0;    // "switch the heater OFF now" reminder from this block temperature (your heater-off point)
const float MAX_SAFE_C    = 120.0;   // DANGER message — keep below your thermal fuse rating
const unsigned long SAMPLE_MS  = 500;  // 0.5 s, same as WeldSense's simulator; MAX6675 needs >= 220 ms
const int   MAX_BAD_IN_ROW = 6;      // 3 s of invalid readings while the heater is ON -> DANGER message
const float STILL_RISING_C = 3.0;    // after heater OFF: rise over 30 s that triggers "check the heater"
const float RISING_C       = 1.0;    // rise over 30 s counted as "still rising" above HEAT_OFF_C (heater not marked ON)
const unsigned long RISE_CHECK_AFTER_S = 180; // ignore the normal rise after switching off (about 2 min on the real rig)
// ---------------------------------------------------------

bool heaterOn = false, fanOn = false, csvMode = false;
unsigned long t0 = 0, lastSample = 0, offAt = 0, lastWarn = 0;
int badInRow = 0;
float hist[60];          // last 30 s of valid temperatures (60 x 0.5 s), kept all the time
int histN = 0, histI = 0;

uint8_t readByte() {
  uint8_t d = 0;
  for (int i = 7; i >= 0; i--) {
    digitalWrite(PIN_SCK, LOW);
    delayMicroseconds(10);
    if (digitalRead(PIN_SO)) d |= (1 << i);
    digitalWrite(PIN_SCK, HIGH);
    delayMicroseconds(10);
  }
  return d;
}

// returns NAN on open thermocouple / module not answering
float readMax6675() {
  digitalWrite(PIN_CS, LOW);
  delayMicroseconds(10);
  uint16_t hi = readByte();
  uint16_t v = (hi << 8) | readByte();
  digitalWrite(PIN_CS, HIGH);                    // starts the next conversion (~220 ms)
  // 0xFFFF / 0x0000: data line floating or module not powered. NOTE: 0x0000 is also exactly 0.00 °C, so a probe in
  // ice water may show an empty reading at exactly 0.00 — that is this safety rule, not a fault.
  if (v == 0xFFFF || v == 0x0000) return NAN;
  if (v & 0x8000) return NAN;                    // D15 must always be 0
  if (v & 0x0004) return NAN;                    // D2: thermocouple input open
  return (v >> 3) * 0.25;
}

void warn(const char* msg, unsigned long now) {   // at most one warning line every 2 s
  if (now - lastWarn < 2000) return;
  lastWarn = now;
  Serial.println(msg);
}

void setup() {
  pinMode(PIN_CS, OUTPUT);
  digitalWrite(PIN_CS, HIGH);
  pinMode(PIN_SCK, OUTPUT);
  digitalWrite(PIN_SCK, LOW);
  pinMode(PIN_SO, INPUT);
  Serial.begin(115200);
  delay(500);                          // let the MAX6675 finish its first conversion
  t0 = millis();
  Serial.println("# WeldSense bench rig ready (heater and fan switched BY HAND). Keys: h = heater switched ON, "
                 "o = heater switched OFF, f = fan switched, r = readable, c = CSV");
}

void loop() {
  unsigned long now = millis();
  while (Serial.available()) {
    char c = Serial.read();
    if (c == 'h')      { heaterOn = true;  Serial.println("# HEATER ON (reported by operator)"); }
    else if (c == 'o') { heaterOn = false; offAt = now; Serial.println("# HEATER OFF (reported by operator)"); }
    else if (c == 'f') { fanOn = !fanOn;   Serial.print("# FAN "); Serial.print(fanOn ? "ON" : "OFF");
                         Serial.println(" (reported by operator)"); }
    else if (c == 'c') { csvMode = true;  Serial.println("# CSV output"); Serial.println("time_s,temp_C,heater_on,fan_on"); }
    else if (c == 'r') { csvMode = false; Serial.println("# readable output"); }
  }
  if (now - lastSample < SAMPLE_MS) return;
  lastSample = now;

  float T = readMax6675();
  bool valid = !isnan(T);
  badInRow = valid ? 0 : badInRow + 1;

  // ---- 30 s history of valid readings (used by the "rising" checks) ----
  float rise30 = 0.0;                            // rise over the last 30 s (0 until 30 s of valid readings exist)
  if (valid) {
    if (histN == 60) rise30 = T - hist[histI];   // hist[histI] = the reading 30 s ago
    hist[histI] = T; histI = (histI + 1) % 60; if (histN < 60) histN++;
  }
  bool afterOffGrace = (offAt == 0) || ((now - offAt) / 1000 >= RISE_CHECK_AFTER_S);

  // ---- warnings (the ESP32 cannot switch the heater off) ----
  if (valid && T >= MAX_SAFE_C && heaterOn) {
    warn("# !!! DANGER: block above MAX_SAFE_C — SWITCH THE HEATER OFF AND UNPLUG IT NOW !!!", now);
  } else if (valid && T >= MAX_SAFE_C) {
    warn("# !!! DANGER: block above MAX_SAFE_C — heater marked OFF: make sure it is UNPLUGGED, keep clear, let it cool !!!", now);
  } else if (heaterOn && badInRow >= MAX_BAD_IN_ROW) {
    warn("# !!! DANGER: sensor invalid while the heater is ON — SWITCH THE HEATER OFF NOW !!!", now);
  } else if (heaterOn && valid && T >= HEAT_OFF_C) {
    warn("# >>> Heater-off temperature reached — switch the heater OFF now, then press o <<<", now);
  } else if (!heaterOn && offAt > 0 && valid && afterOffGrace && rise30 >= STILL_RISING_C) {
    warn("# !!! Temperature still rising long after heater OFF — check that the heater is really OFF !!!", now);
  } else if (!heaterOn && valid && T >= HEAT_OFF_C && afterOffGrace && rise30 >= RISING_C) {
    warn("# >>> Block rising above the heater-off temperature while the heater is marked OFF — switch the heater OFF now <<<", now);
  }

  // ---- one row per sample ----
  double ts = (now - t0) / 1000.0;
  if (csvMode) {
    Serial.print(ts, 1); Serial.print(',');
    if (valid) Serial.print(T, 2);
    Serial.print(','); Serial.print(heaterOn ? 1 : 0);
    Serial.print(','); Serial.println(fanOn ? 1 : 0);
  } else {
    char buf[110];
    if (valid) snprintf(buf, sizeof(buf), "> Time %7.1f s | Temp %8.2f °C | Heater %-3s | Fan %s",
                        ts, T, heaterOn ? "ON" : "OFF", fanOn ? "ON" : "OFF");
    else       snprintf(buf, sizeof(buf), "> Time %7.1f s | Temp     ---- °C (sensor open/invalid) | Heater %-3s | Fan %s",
                        ts, heaterOn ? "ON" : "OFF", fanOn ? "ON" : "OFF");
    Serial.println(buf);
  }
}
