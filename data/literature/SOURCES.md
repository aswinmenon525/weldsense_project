# Published measurements used by WeldSense

Every number in the CSV files in this folder is copied from the paper's table, unchanged. Where we derived a
value (for example t8/5 from a cooling rate), the derivation is done in `scripts/validate_literature.py`, never in
the CSV.

| File | Paper | What was measured | Used for |
|---|---|---|---|
| `braetz2023_t85.csv` | Brätz O., von Arnim M., Eichler S., Gericke A., Hildebrand J., Bergmann J.P., Kuhlmann U., Henkel K.-M. (2023). *Mechanical properties of MAG butt welded dissimilar structural steel joints with varying strength from grade S355 up to S960.* Welding in the World 67:2791–2802. https://doi.org/10.1007/s40194-023-01600-9 (open access, CC BY 4.0) | Table 3: **17 reported mean conditions** (averages over multi-pass samples — not 17 independent welds) for multi-pass MAG butt welds, S355J2+N joined to S690–S960, 10 and 20 mm plate, preheat 25–170 °C; mean current, voltage, arc energy given **without** an efficiency factor (Table 3 footnote, ISO/TR 18491); t8/5 measured with an IR camera "on the solidified weld beads" | Literature comparison of the EN 1011-2 estimate (provisional sensitivity analysis) |
| `ren2026_fillpass.csv` | Ren T., Gaudet M.J., Ivey D.G., Lehnhoff G., Gilmore I., Li L., Henein H. (2026). *Effect of heat input on thermal cycling of inter-critically reheated coarse-grained HAZ in multi-pass pulsed GMAW X70 line pipe.* Int J Adv Manuf Technol 144:3301–3326. https://doi.org/10.1007/s00170-026-17999-6 | Table 2 (fill passes: travel speed, power, preheat/interpass) and Sect. 4.1 (mean ± SD of measured 800–500 °C cooling rate, two-colour pyrometer); arc efficiency 0.88 as used by the authors (recorded, but NOT applied: the same efficiency convention is used for all datasets) | Second literature comparison (3 derived values; joint configuration pending) |
| `rogalski2023_underwater.csv` | Rogalski G., Świerczyńska A., Fydrych D. (2023). *Determination of t8/5 cooling times for underwater local dry welding of steel.* Marine Structures 91:103477. https://doi.org/10.1016/j.marstruc.2023.103477 | Table 6: t8/5 from thermocouples at the fusion line, S355J2, 6–20 mm, heat input 0.9/1.3/1.7 kJ/mm, bead-on-plate in a local dry cavity under 13 °C water | Out-of-domain illustration only (reported separately, never pooled): shows where an air-welding formula breaks |

Supporting facts (not data sets):

| Paper | Fact used |
|---|---|
| Kaiser S., Erxleben K., Silvayeh Z., Gomboc D., Rhode M., Domitner J., Kannengiesser T. (2026). *Concept for measuring and calculating the temperature field during in-service welding of gas pipelines.* Welding in the World. https://doi.org/10.1007/s40194-026-02446-7 (open access) | Real WPS interpass limit of max. 250 °C for structural/pipeline steel (our dashboard's example limit is 200 °C and is not taken from a WPS); TIG thermal efficiency 0.7–0.8 in practice vs 0.6 in EN 1011 (Sect. 2.3.3); thermocouples show interpass temperature climbing pass after pass (150–200 °C); pyrometer t8/5 readings unreliable when the torch, filler or the welder's arm blocks the view (Sect. 3.2) |
| Haelsig A., Kusch M., Mayer P. (2012). *New findings on the efficiency of gas shielded arc welding.* Welding in the World 56:98–104. https://doi.org/10.1007/BF03321400 (we read the abstract only) | Arc efficiency changes by more than 15 % with settings, so fixed efficiency values should not be relied on |

## Conventions applied in the comparison (config/en1011_conventions.json)

| Item | Value(s) | Status |
|---|---|---|
| MAG thermal efficiency | **0.85 primary** — EN 1011-2:2001+A1:2003 Annex D p. 44 (MAG, process 135), the formula's own convention; 0.80 — EN 1011-1:2009 Table 1, sensitivity case | 0.85 **checked** in the standard text by a team reviewer; chosen from the text, not by comparing errors |
| Shape factors F2/F3 (EN 1011-2 Table D.1) | 1.0 bead on plate; 0.9 runs between runs in butt welds; single-run corner fillet F2 0.9–0.67 / F3 0.67; single-run T fillet F2 0.45–0.67 / F3 0.67 | Corner fillet **checked** by a team reviewer; the other rows **provisional** |
| Brätz joint configuration | butt weld, runs between runs (F = 0.9) | **Provisional** — paper: multi-pass butt welds, t8/5 on the weld beads; which beads (root or not) is not stated |
| Ren joint configuration | — | **Pending** — not yet checked in the paper; results shown for both F = 1.0 and F = 0.9 |
| Rogalski joint configuration | bead on plate (F = 1.0) | **Provisional** — from the paper's description |

## Known limitations of the data

* Brätz: 17 reported mean conditions, not 17 independent welds, and not our experiments (all 17 rows were compared with
  the published Table 3 on 30 Dec 2026); 10 and 20 mm plate only, so our 6 mm example is outside the range; t8/5 measured on the bead surface; arc energy given without
  efficiency, so the efficiency convention above is applied (0.85 primary, 0.80 sensitivity).
* Ren: t8/5 is derived as 300 / CR8/5 from the paper's average cooling rate; 19 mm groove, bead-surface pyrometer.
  Arc energy per length is taken as P / v and the same efficiency convention is applied (the paper's own 0.88 is not
  used, so V1's earlier Ren figure of 30.2 % — which used 0.88 and F = 1.0 — is superseded).
* Rogalski: "heat input q" is used as given (assumed to already include the efficiency factor); welding under water,
  so outside the domain of any air-welding formula.
* None of the data is for austenitic stainless steel (AISI 304). WeldSense's stainless case is **not validated**, and
  WeldSense shows no t8/5 result for it (experimental thermal modelling only).
* No final t8/5 accuracy claim is made until the conventions and dataset configurations are verified.
