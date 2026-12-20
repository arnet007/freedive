"""Approximate USD cost and energy (Wh / J) estimators for Freedive tasks."""

from __future__ import annotations

# Approximate OpenRouter pricing ($ per 1M input / output tokens).
# Used strictly for relative tracking across runs; actual billing lives in OpenRouter.
_MODEL_PRICING_PER_M: list[tuple[str, tuple[float, float]]] = [
    ("claude-sonnet", (3.00, 15.00)),
    ("claude-haiku", (0.80, 4.00)),
    ("gemini-3.5-flash-lite", (0.10, 0.40)),
    ("gemini-2.5-flash-lite", (0.10, 0.40)),
    ("gemini-3-flash", (0.30, 1.50)),
    ("gemini-2.5-flash", (0.30, 1.50)),
    ("gpt-4o-mini", (0.15, 0.60)),
    ("ollama", (0.0, 0.0)),
    ("local", (0.0, 0.0)),
    ("fake", (0.0, 0.0)),
]

# Laptop-class power draw estimates (Watts) for relative energy comparisons
_W_CPU_ACTIVE = 15.0
_W_GPU_KOKORO = 32.0
_W_GPU_OLLAMA = 40.0
_WH_CLOUD_REQUEST = 0.0003  # rough amortized remote inference energy per request


def _rates_for_model(model: str) -> tuple[float, float]:
    low = (model or "").lower()
    for needle, rates in _MODEL_PRICING_PER_M:
        if needle in low:
            return rates
    return (0.50, 2.00)


def estimate_cloud_cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    """Estimate USD cost for a model call from token counts."""
    if input_tokens <= 0 and output_tokens <= 0:
        return 0.0
    in_rate, out_rate = _rates_for_model(model)
    return (input_tokens / 1_000_000.0) * in_rate + (output_tokens / 1_000_000.0) * out_rate


def estimate_energy_wh(
    *,
    duration_s: float,
    kind: str = "cpu",  # cpu | kokoro_gpu | ollama_gpu | gui_cloud
    cloud_calls: int = 0,
) -> float:
    """Estimate task energy in watt-hours (Wh) combining local draw and cloud calls."""
    dur = max(0.0, float(duration_s))
    watts = {
        "cpu": _W_CPU_ACTIVE,
        "kokoro_gpu": _W_GPU_KOKORO,
        "ollama_gpu": _W_GPU_OLLAMA,
        "gui_cloud": _W_CPU_ACTIVE,
    }.get(kind, _W_CPU_ACTIVE)
    local_wh = watts * (dur / 3600.0)
    cloud_wh = max(0, int(cloud_calls)) * _WH_CLOUD_REQUEST
    return local_wh + cloud_wh
