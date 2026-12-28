# EN 1011-2 Annex D: choosing 2-D or 3-D heat flow

**Question.** WeldSense takes the *larger* of the two Annex D t8/5 equations. Annex D (Figure D.4) instead
selects the equation by comparing the plate thickness d with a transition thickness d_t. Do the two rules give the
same result for our default S355 configuration (butt weld, runs between runs, F2 = F3 = 0.9)?

**Equations used** (as commonly published; constants still to be confirmed against the standard text):

    2-D: t8/5 = (4300 - 4.3 T0) · 1e5 · Q²/d² · [1/(500-T0)² - 1/(800-T0)²] · F2
    3-D: t8/5 = (6700 - 5 T0) · Q · [1/(500-T0) - 1/(800-T0)] · F3
    d_t  = sqrt( (4300 - 4.3 T0)/(6700 - 5 T0) · 1e5 · Q · [1/(500-T0) + 1/(800-T0)] )

**Algebra.** Setting 2-D = 3-D and using [1/a² - 1/b²] / [1/a - 1/b] = 1/a + 1/b (a = 500-T0, b = 800-T0) gives

    d² = (4300 - 4.3 T0)/(6700 - 5 T0) · 1e5 · Q · [1/(500-T0) + 1/(800-T0)] · (F2/F3)

The 2-D value falls as 1/d² while the 3-D value does not depend on d, so 2-D is the larger one exactly when
d < d_t · sqrt(F2/F3). **When F2 = F3 this is d < d_t: both rules pick the same branch, and give the same t8/5.**

**Numerical check** (`tests/test_copilot_engine.py::test_larger_of_two_equals_transition_thickness_rule`):
Q 0.3–3.0 kJ/mm (10 values) × T0 0–300 °C (7 values) × d 2–80 mm (79 values) = **5 530 cases per configuration**.
The test also checks that the two equations give equal t8/5 at d_t.

| Configuration | F2 / F3 | Branch disagreements | Largest t8/5 difference |
|---|---|---|---|
| Bead on plate | 1.0 / 1.0 | 0 | 0 % |
| **Butt, runs between runs (default)** | **0.9 / 0.9** | **0** | **0 %** |
| Corner fillet, F2 = 0.67 | 0.67 / 0.67 | 0 | 0 % |
| Corner fillet, F2 = 0.9 | 0.9 / 0.67 | 228 | 34 % |

**Conclusion.** For the default S355 butt-weld configuration (and bead on plate) the "larger of the two" rule is
equivalent to the transition-thickness rule, so the calculation is **not changed**.

**Where they differ.** Whenever F2 ≠ F3 (corner fillet with F2 > 0.67, T-joint fillet with F2 < 0.67) the two rules
disagree in a thickness band next to d_t, by up to the ratio F2/F3 (34 % for 0.9/0.67). Whether Annex D applies its
d_t with or without the shape factors must be read in the standard. Until then the t8/5 panel shows a warning for
these joints. They are not part of the target application.
