"""Multi-provider LLM failover router: NVIDIA free Nemotron -> OpenRouter :free -> Gemini Flash Lite -> Ollama."""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from env_utils import load_windows_env

_DEFAULT_COOLDOWN_S = 60.0

DEFAULT_PROVIDERS_CONFIG: dict[str, Any] = {
    "chain": [
        {
            "name": "nvidia-nemotron",
            "base_url": "https://integrate.api.nvidia.com/v1",
            "api_key_env": "NVIDIA_API_KEY",
            "model": "nvidia/nemotron-3.5-lightning-30b-a3b",
            "tools": True,
            "timeout_s": 10.0,
            "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
        },
        {
            "name": "openrouter-free-nemotron",
            "base_url": "https://openrouter.ai/api/v1",
            "api_key_env": "OPENROUTER_API_KEY",
            "model": "nvidia/nemotron-3.5-lightning:free",
            "tools": True,
            "timeout_s": 10.0,
        },
        {
            "name": "openrouter-free-gemma",
            "base_url": "https://openrouter.ai/api/v1",
            "api_key_env": "OPENROUTER_API_KEY",
            "model": "google/gemma-4-26b-a4b-it:free",
            "tools": True,
            "timeout_s": 10.0,
        },
        {
            "name": "openrouter-fast",
            "base_url": "https://openrouter.ai/api/v1",
            "api_key_env": "OPENROUTER_API_KEY",
            "model": "google/gemini-3.5-flash-lite",
            "tools": True,
            "timeout_s": 12.0,
        },
        {
            "name": "ollama-local",
            "base_url": "http://127.0.0.1:11434/v1",
            "api_key_env": "",
            "model": "auto",
            "tools": False,
            "timeout_s": 25.0,
        },
    ]
}

_OLLAMA_PREF = ("qwen2.5-coder:7b", "dolphin-llama3:8b", "deepseek-r1-1.5b-16k:latest")


def providers_config_path() -> Path:
    return Path.home() / ".freefall" / "providers.json"


def ensure_providers_config(path: Path | None = None) -> Path:
    target = path or providers_config_path()
    if not target.exists():
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(DEFAULT_PROVIDERS_CONFIG, indent=2) + "\n", encoding="utf-8")
        except OSError:
            pass
    return target


def load_provider_chain(path: Path | None = None) -> list[dict[str, Any]]:
    target = ensure_providers_config(path)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        chain = raw.get("chain") if isinstance(raw, dict) else None
        if isinstance(chain, list) and chain:
            return [item for item in chain if isinstance(item, dict) and item.get("base_url")]
    except Exception:
        pass
    return list(DEFAULT_PROVIDERS_CONFIG["chain"])


def _pick_ollama_model(base_url: str) -> str | None:
    root = base_url.rstrip("/").removesuffix("/v1")
    try:
        r = httpx.get(f"{root}/api/tags", timeout=1.5)
        r.raise_for_status()
        names = [m["name"] for m in r.json().get("models", []) if isinstance(m, dict) and m.get("name")]
        for pref in _OLLAMA_PREF:
            if pref in names:
                return pref
        return names[0] if names else None
    except Exception:
        return None


@dataclass
class FailoverRouter:
    """Calls OpenAI-compatible providers in priority order with rate-limit cooldowns."""

    config_path: Path | None = None
    cooldown_s: float = _DEFAULT_COOLDOWN_S
    _cooldowns: dict[str, float] = field(default_factory=dict)
    last_provider: str = ""
    last_errors: list[str] = field(default_factory=list)

    def _get_api_key(self, env_name: str) -> str:
        if not env_name:
            return "local"
        val = os.environ.get(env_name)
        if val:
            return val
        try:
            return str(load_windows_env().get(env_name) or "")
        except Exception:
            return ""

    def status_summary(self) -> str:
        chain = load_provider_chain(self.config_path)
        ready: list[str] = []
        now = time.monotonic()
        for entry in chain:
            name = str(entry.get("name") or entry.get("model") or "?")
            env_name = str(entry.get("api_key_env") or "")
            if env_name and not self._get_api_key(env_name):
                continue
            if self._cooldowns.get(name, 0.0) > now:
                continue
            ready.append(name)
        return "Failover: " + (" -> ".join(ready[:4]) if ready else "none")

    def chat_completion(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 180,
        require_tools: bool = False,
        timeout_override_s: float | None = None,
    ) -> tuple[dict[str, Any], str]:
        """Try providers in order; returns (message_dict, provider_label)."""
        chain = load_provider_chain(self.config_path)
        now = time.monotonic()
        self.last_errors = []

        for entry in chain:
            name = str(entry.get("name") or "provider")
            base_url = str(entry.get("base_url") or "").rstrip("/")
            env_name = str(entry.get("api_key_env") or "")
            supports_tools = bool(entry.get("tools", True))
            if require_tools and not supports_tools:
                continue
            if self._cooldowns.get(name, 0.0) > now:
                self.last_errors.append(f"{name}: cooldown")
                continue

            api_key = self._get_api_key(env_name)
            if env_name and not api_key:
                self.last_errors.append(f"{name}: missing {env_name}")
                continue

            model = str(entry.get("model") or "")
            if model == "auto":
                picked = _pick_ollama_model(base_url)
                if not picked:
                    self.last_errors.append(f"{name}: offline")
                    continue
                model = picked

            timeout_s = float(timeout_override_s or entry.get("timeout_s") or 10.0)
            headers = {"Content-Type": "application/json"}
            if api_key and api_key != "local":
                headers["Authorization"] = f"Bearer {api_key}"
            body: dict[str, Any] = {
                "model": model,
                "max_tokens": max_tokens,
                "messages": messages,
            }
            extra_body = entry.get("extra_body")
            if isinstance(extra_body, dict):
                body.update(extra_body)
            if tools and supports_tools:
                body["tools"] = tools
                body["tool_choice"] = "auto"

            try:
                r = httpx.post(f"{base_url}/chat/completions", headers=headers, json=body, timeout=timeout_s)
                if r.status_code in (402, 404, 410, 429) or r.status_code >= 500:
                    # Cool down temporarily so subsequent calls stay snappy
                    self._cooldowns[name] = time.monotonic() + self.cooldown_s
                    self.last_errors.append(f"{name}: HTTP {r.status_code}")
                    continue
                r.raise_for_status()
                msg = ((r.json().get("choices") or [{}])[0].get("message") or {})
                content = str(msg.get("content") or "")
                # Strip <think> blocks from reasoning models (Nemotron / DeepSeek)
                if content:
                    msg = dict(msg)
                    msg["content"] = re.sub(r"<think>.*?</think>", "", content, flags=re.S).strip()
                if not msg.get("tool_calls") and not str(msg.get("content") or "").strip():
                    self.last_errors.append(f"{name}: empty reply")
                    continue
                label = f"{name}:{model.split('/')[-1]}"
                self.last_provider = label
                return msg, label
            except Exception as exc:
                self._cooldowns[name] = time.monotonic() + min(30.0, self.cooldown_s)
                self.last_errors.append(f"{name}: {type(exc).__name__}")
                continue

        raise RuntimeError("All providers failed: " + "; ".join(self.last_errors[-4:]))
