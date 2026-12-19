"""OpenRouter balance check and Cloud/Local config profile switching for Freedive."""

from __future__ import annotations

import re
from pathlib import Path

import httpx

from env_utils import load_windows_env

CONFIG_PATH = Path.home() / ".config" / "freefall" / "config.toml"

CLOUD_ACCURATE_PROVIDER = "openrouter:anthropic/claude-sonnet-5.5"
CLOUD_FAST_PROVIDER = "openrouter:google/gemini-3.5-flash-lite"
CLOUD_DECIDER = "structured:openrouter:google/gemini-3.5-flash-lite"

_VISION_HINTS = ("vl", "vision", "llava", "moondream", "gemma3", "pixtral", "internvl")


def is_vision_model(model_name: str) -> bool:
    low = model_name.lower()
    return any(tok in low for tok in _VISION_HINTS)


def detect_ollama_model(timeout_s: float = 1.5) -> str:
    """Return an installed Ollama model name, preferring vision-capable models."""
    try:
        resp = httpx.get("http://127.0.0.1:11434/api/tags", timeout=timeout_s)
        resp.raise_for_status()
        models = [m.get("name", "") for m in resp.json().get("models", []) if m.get("name")]
    except Exception:
        return "qwen2.5-coder:7b"
    if not models:
        return "qwen2.5-coder:7b"
    for name in models:
        if is_vision_model(name):
            return name
    return models[0]


def read_active_profile(path: Path = CONFIG_PATH) -> str:
    """Return 'cloud_accurate', 'cloud_fast', 'local', or 'custom'."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return "cloud_accurate"
    m = re.search(r'^\s*provider\s*=\s*"([^"]+)"', text, re.MULTILINE)
    if not m:
        return "custom"
    prov = m.group(1)
    if prov == CLOUD_ACCURATE_PROVIDER:
        return "cloud_accurate"
    if prov == CLOUD_FAST_PROVIDER:
        return "cloud_fast"
    if prov.startswith("ollama:"):
        return "local"
    return "custom"


def _set_toml_string(text: str, key: str, value: str) -> str:
    pattern = re.compile(rf'^(\s*{re.escape(key)}\s*=\s*)"[^"]*"', re.MULTILINE)
    if pattern.search(text):
        return pattern.sub(rf'\1"{value}"', text, count=1)
    suffix = "" if not text or text.endswith("\n") else "\n"
    return f'{text}{suffix}{key} = "{value}"\n'


def apply_profile(profile: str, path: Path = CONFIG_PATH) -> tuple[str, str, str]:
    """Update provider and decider in config.toml. Returns (provider, decider, status_note)."""
    if profile == "cloud_accurate":
        provider, decider = CLOUD_ACCURATE_PROVIDER, CLOUD_DECIDER
        note = "Profile: Cloud Accurate (claude-sonnet-5.5)"
    elif profile == "cloud_fast":
        provider, decider = CLOUD_FAST_PROVIDER, CLOUD_DECIDER
        note = "Profile: Cloud Fast (gemini-3.5-flash-lite)"
    elif profile == "local":
        model = detect_ollama_model()
        provider, decider = f"ollama:{model}", "local"
        if is_vision_model(model):
            note = f"Profile: Local ({model})"
        else:
            note = f"Profile: Local ({model} — text-only; pull a vision model like qwen2.5vl for GUI)"
    else:
        raise ValueError(f"Unknown profile: {profile}")

    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text(encoding="utf-8") if path.exists() else "# Freefall user configuration\n"
    text = _set_toml_string(text, "provider", provider)
    text = _set_toml_string(text, "decider", decider)
    path.write_text(text, encoding="utf-8")
    return provider, decider, note


def fetch_openrouter_balance(timeout_s: float = 5.0) -> str:
    """Fetch remaining OpenRouter credits without logging or exposing the API key."""
    key = load_windows_env().get("OPENROUTER_API_KEY", "").strip()
    if not key:
        return "OpenRouter: no key"
    try:
        resp = httpx.get(
            "https://openrouter.ai/api/v1/credits",
            headers={"Authorization": f"Bearer {key}"},
            timeout=timeout_s,
        )
        resp.raise_for_status()
        data = resp.json().get("data") or {}
        total = float(data.get("total_credits", 0.0))
        used = float(data.get("total_usage", 0.0))
        remaining = max(0.0, total - used)
        return f"OpenRouter: ${remaining:.2f} left"
    except Exception:
        return "OpenRouter: balance unavailable"
