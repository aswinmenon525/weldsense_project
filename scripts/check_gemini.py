"""Check your Gemini setup without the dashboard.

    python scripts/check_gemini.py

Reads GEMINI_API_KEY (and optional GEMINI_MODEL) from .streamlit/secrets.toml, the environment or .env. Never prints the key. Shows: internet reachability, which models your key
can use, and a timed test answer.
"""
from __future__ import annotations

import os
import sys
import time
import tomllib
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from weldsense import copilot as cpl  # noqa: E402
from weldsense import gemini as cp  # noqa: E402


def load_secrets():
    p = ROOT / ".streamlit" / "secrets.toml"
    if p.exists():
        return tomllib.loads(p.read_text(encoding="utf-8"))
    return {}


def main():
    sec = load_secrets()
    key = cp.get_api_key(sec)
    model = cp.get_model(sec)
    if not key or "paste-your-key" in key or key == "your-key-here":
        print("❌ No key found. Put GEMINI_API_KEY in .env (see .env.example) or .streamlit/secrets.toml.")
        return
    print(f"✓ Key found (ends with …{key[-4:]})")

    t = time.time()
    try:
        r = requests.get(cp.GEMINI_LIST_URL, headers={"x-goog-api-key": key}, timeout=15)
        print(f"✓ Reached Google in {time.time()-t:.1f} s (HTTP {r.status_code})")
        if r.status_code != 200:
            print("  Google says:", r.json().get("error", {}).get("message", "")[:200])
            return
    except Exception as e:  # noqa: BLE001
        print(f"❌ Could not reach Google ({type(e).__name__}). Check internet, VPN or college firewall; "
              "try a phone hotspot.")
        return

    models = cp.discover_models(key)
    print("✓ Text models your key can use (best first):", ", ".join(models[:8]) or "none")

    facts = {"recommendation": {"status": "WAIT", "estimated_wait": {"value": 42, "unit": "s", "kind": "CALCULATED"}},
             "plate_temperature_at_measurement_point": {"value": 238.0, "unit": "°C", "kind": "SIMULATED"}}
    print("\nTiming each model (up to 20 s each)…")
    results = []
    for m in models[:5]:
        cp._working_model = None
        t = time.time()
        text, info = cp.ask_gemini(facts, cpl.system_prompt("welder", "en"), "In one sentence: can I start the next pass?",
                                   key, models=[m], timeout=20.0, total_budget=25.0)
        if text is not None:
            problems = cpl.check_reply(text, facts)
            info = "number check: " + ("passed" if not problems else "REJECTED " + "; ".join(problems))
        dt = time.time() - t
        ok = text is not None
        results.append((m, ok, dt))
        print(f"  {'✓' if ok else '✗'} {m:<28} {dt:5.1f} s  {(text or '')[:80]}  [{info}]")
    good = sorted([r for r in results if r[1]], key=lambda r: r[2])
    if good:
        best = good[0]
        print(f"\n✓ Fastest working model for your key: {best[0]} ({best[2]:.1f} s)")
        print("  To use it every time, set it in .env (GEMINI_MODEL=...) or .streamlit/secrets.toml, then restart:")
        print(f'  GEMINI_MODEL = "{best[0]}"')
        if model and model != best[0]:
            print(f"  (currently set: {model})")
    else:
        print("\n❌ No model answered. Google's free tier may be busy; try again in a few minutes.")


if __name__ == "__main__":
    main()
