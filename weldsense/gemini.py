"""Gemini API access for the WeldSense Copilot (REST, v1beta generateContent).

Key: GEMINI_API_KEY from Streamlit secrets, the environment, or a local .env file (python-dotenv).
Model: GEMINI_MODEL (optional). The key is sent only in the x-goog-api-key header — never in a URL, log or
error message.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODELS = ("gemini-2.5-flash-lite", "gemini-2.5-flash", "gemini-flash-latest", "gemini-2.0-flash")
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
GEMINI_LIST_URL = "https://generativelanguage.googleapis.com/v1beta/models?pageSize=200"
_SKIP_WORDS = ("embed", "image", "tts", "audio", "live", "vision", "aqa", "learnlm", "imagen", "veo", "robotics")
_working_model: str | None = None
_discovered_cache: dict[str, list[str]] = {}
BUSY_CODES = (429, 500, 502, 503, 504)


def _load_dotenv() -> None:
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env", override=False)
    except Exception:  # noqa: BLE001 - python-dotenv is optional
        pass


def get_api_key(secrets=None) -> str | None:
    key = None
    try:
        if secrets is not None and "GEMINI_API_KEY" in secrets:
            key = secrets["GEMINI_API_KEY"]
    except Exception:  # noqa: BLE001 - st.secrets raises if no secrets file
        key = None
    if not key:
        _load_dotenv()
    return key or os.environ.get("GEMINI_API_KEY") or None


def get_model(secrets=None) -> str | None:
    """Optional fixed model name from secrets (GEMINI_MODEL) or the environment."""
    m = None
    try:
        if secrets is not None and "GEMINI_MODEL" in secrets:
            m = secrets["GEMINI_MODEL"]
    except Exception:  # noqa: BLE001
        m = None
    if not m:
        _load_dotenv()
    return m or os.environ.get("GEMINI_MODEL") or None


def discover_models(api_key: str, get=None, timeout: float = 15.0) -> list[str]:
    """Ask Google which text models this key can use; best candidates first."""
    if get is None:
        import requests
        get = requests.get
    try:
        r = get(GEMINI_LIST_URL, headers={"x-goog-api-key": api_key}, timeout=timeout)
        if r.status_code != 200:
            return []
        items = r.json().get("models", [])
    except Exception:  # noqa: BLE001
        return []
    names = []
    for it in items:
        name = str(it.get("name", "")).replace("models/", "")
        methods = it.get("supportedGenerationMethods", [])
        if "generateContent" not in methods or not name.startswith("gemini"):
            continue
        if any(w in name for w in _SKIP_WORDS):
            continue
        names.append(name)

    def rank(n):
        ver = re.findall(r"(\d+(?:\.\d+)?)", n)
        v = float(ver[0]) if ver else 0.0
        return ("flash" not in n, "lite" in n, ("preview" in n) or ("exp" in n), -v, n)
    return sorted(set(names), key=rank)


def ask_gemini(facts: dict, system_prompt: str, question: str, api_key: str,
               models=None, timeout: float = 30.0, post=None, get=None,
               model: str | None = None, sleep=None, retry_wait: float = 1.5,
               total_budget: float = 60.0) -> tuple[str | None, str]:
    # timeout 30 s per model (was 12 s): on 17 Dec, scripts/check_gemini.py measured 7 s for a SHORT question; with the
    # full fact sheet replies took longer than 12 s and every model timed out. total_budget caps the whole wait.
    """Returns (text or None, info). If the usual model names are not available to this key,
    it asks Google for the list of models the key can use and tries those."""
    global _working_model
    if sleep is None:
        import time
        sleep = time.sleep
    if post is None:
        import requests
        post = requests.post
    body = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": "FACTS:\n" + json.dumps(facts, ensure_ascii=False)
                                                  + "\n\nQUESTION:\n" + question}]}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 2048},
    }
    if models is None:
        # 1) a model you fixed in secrets, 2) the last one that worked, 3) the best models THIS key
        #    can use (asked from Google once), 4) well-known names as a last resort
        if api_key not in _discovered_cache:
            _discovered_cache[api_key] = discover_models(api_key, get=get)
        models = ([m for m in [model or get_model(), _working_model] if m]
                  + _discovered_cache[api_key][:4] + list(DEFAULT_MODELS))
    tried, discovered, retried, busy, net_errors, no_think, cut_retry = [], False, set(), [], [], set(), set()
    import time as _t
    clock, t_start = _t.monotonic, _t.monotonic()
    queue = list(dict.fromkeys(models))
    while queue:
        m = queue.pop(0)
        if m in tried:
            continue
        tried.append(m)
        if clock() - t_start > total_budget:
            break
        mbody = body
        think = None
        if "2.5-flash" in m:                      # 2.5 Flash: switch off the 'thinking' step (faster)
            think = {"thinkingBudget": 0}
        elif re.match(r"gemini-[3-9]", m):        # Gemini 3+: ask for low thinking (faster)
            think = {"thinkingLevel": "low"}
        if think and m not in no_think:
            mbody = {**body, "generationConfig": {**body["generationConfig"], "thinkingConfig": think}}
        try:
            r = post(GEMINI_URL.format(model=m), json=mbody, timeout=timeout,
                     headers={"x-goog-api-key": api_key, "Content-Type": "application/json"})
        except Exception as e:  # noqa: BLE001 - slow model or network: try the next model
            net_errors.append(f"{m}: {type(e).__name__}")
            if type(e).__name__ in ("ConnectionError", "SSLError", "ProxyError") and not queue:
                return None, f"network error: {type(e).__name__} (check internet / college firewall)"
            continue
        if r.status_code in BUSY_CODES and m not in retried:
            retried.add(m)                      # busy: wait a moment and try the same model once more
            sleep(retry_wait)
            tried.remove(m)
            queue.insert(0, m)
            continue
        if r.status_code == 404 or r.status_code in BUSY_CODES:
            if r.status_code in BUSY_CODES:
                busy.append(m)
            if not queue and not discovered:
                discovered = True
                queue = [x for x in discover_models(api_key, get=get) if x not in tried][:5]
            continue
        if r.status_code != 200:
            try:
                msg = str(r.json().get("error", {}).get("message", ""))[:120]
            except Exception:  # noqa: BLE001
                msg = ""
            if r.status_code == 400 and think and m not in no_think and "think" in msg.lower():
                no_think.add(m)                   # this model does not take the thinking setting: resend
                tried.remove(m)
                queue.insert(0, m)
                continue
            return None, f"Gemini error {r.status_code}" + (f": {msg}" if msg else "")
        try:
            data = r.json()
            cand = data["candidates"][0]
            text = "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", [])
                           if not p.get("thought")).strip()
            finish = str(cand.get("finishReason", ""))
        except Exception:  # noqa: BLE001
            return None, "Gemini returned no answer"
        if finish == "MAX_TOKENS" and m not in cut_retry:
            cut_retry.add(m)                      # reply was cut off: once more with thinking off, more room
            no_think.add(m)
            body = {**body, "generationConfig": {**body["generationConfig"], "maxOutputTokens": 4096}}
            tried.remove(m)
            queue.insert(0, m)
            continue
        if finish == "MAX_TOKENS":
            text = text.rstrip(" ,;:") + " …"
        if not text:
            return None, f"{m} returned an empty answer"
        _working_model = m
        return text, m
    if net_errors and not busy:
        return None, ("Gemini did not answer in time (" + "; ".join(net_errors[:3]) + "). Slow network or busy "
                      "free tier: try again, or run scripts/check_gemini.py")
    if busy:
        return None, ("all Gemini models were busy (Google's free tier is under high demand; try again in a "
                      "minute). Tried: " + ", ".join(dict.fromkeys(busy)))
    return None, ("no Gemini model available to this key (tried: " + ", ".join(tried[:6]) + ")")


