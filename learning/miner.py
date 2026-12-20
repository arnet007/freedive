"""Miners for Freefall runs/*.jsonl traces and Freedive app.log history."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .metrics import estimate_cloud_cost_usd, estimate_energy_wh

_RE_APP_LINE = re.compile(r"^\[(?P<ts>[^\]]+)\]\s+\[(?P<tag>[^\]]+)\]\s+(?P<msg>.*)$")
_RE_ROUTE = re.compile(r"^\[(?P<src>[^\]]+)\]\s+\((?P<ms>\d+)ms\)\s+(?P<reply>.*)$")
_RE_TTS_SYNTH = re.compile(r"^kokoro synth=(?P<ms>\d+)ms audio=(?P<audio>[0-9.]+)s")
_RE_TASK_LINE = re.compile(r"^Task:\s*(.+?)(?:\n|$)")
_RE_INFO_QUERY = re.compile(
    r"^(?:what\s+(?:is|are|time|date)|who\s+is|explain|define|calculate|compute|how\s+many\s+stars|weather|temperature|system\s+status|list\s+files)\b",
    re.I,
)


@dataclass
class RunSummary:
    file: str
    task: str = ""
    provider: str = ""
    decider: str = ""
    status: str = "incomplete"
    turns: int = 0
    commands: int = 0
    duration_s: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    avg_ttft_ms: float = 0.0
    decision_calls: int = 0
    interrupts: int = 0
    early_done_suspicious: bool = False
    should_have_routed_locally: bool = False
    est_cost_usd: float = 0.0
    est_energy_wh: float = 0.0


@dataclass
class RouteRecord:
    ts: str
    query: str
    source: str
    latency_ms: int
    reply: str
    est_cost_usd: float = 0.0
    est_energy_wh: float = 0.0


@dataclass
class AppLogStats:
    routes: list[RouteRecord] = field(default_factory=list)
    tts_synths_ms: list[int] = field(default_factory=list)
    tts_audio_s: list[float] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    auto_allowed: int = 0


def mine_runs_dir(runs_dir: Path, *, limit: int = 400) -> list[RunSummary]:
    """Parse non-empty Freefall runs/*.jsonl files into RunSummary objects."""
    if not runs_dir.exists():
        return []
    files = sorted(runs_dir.glob("*.jsonl"), key=lambda p: p.stat().st_mtime)
    if limit > 0:
        files = files[-limit:]

    summaries: list[RunSummary] = []
    for path in files:
        try:
            if path.stat().st_size == 0:
                continue
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue

        rs = RunSummary(file=path.name)
        ttfts: list[float] = []
        last_t = 0.0
        has_any = False

        for raw in lines:
            if not raw.strip():
                continue
            try:
                e = json.loads(raw)
            except Exception:
                continue
            has_any = True
            tp = e.get("type")
            t_val = e.get("t")
            if isinstance(t_val, (int, float)) and t_val > last_t:
                last_t = float(t_val)

            if tp == "session":
                rs.provider = str(e.get("provider") or "")
                rs.decider = str(e.get("decider") or "")
            elif tp == "turn" and not rs.task:
                ctx = str(e.get("context") or "")
                if m := _RE_TASK_LINE.match(ctx.strip()):
                    rs.task = " ".join(m.group(1).strip().split())[:160]
            elif tp == "turn_done":
                rs.turns = max(rs.turns, int(e.get("turn") or 0))
                rs.commands += int(e.get("commands") or 0)
                if isinstance(e.get("input_tokens"), (int, float)):
                    rs.input_tokens += int(e["input_tokens"])
                if isinstance(e.get("output_tokens"), (int, float)):
                    rs.output_tokens += int(e["output_tokens"])
                if isinstance(e.get("ttft_ms"), (int, float)):
                    ttfts.append(float(e["ttft_ms"]))
            elif tp == "decision":
                rs.decision_calls += 1
            elif tp == "interrupt":
                rs.interrupts += 1
            elif tp == "run_done":
                rs.status = str(e.get("status") or "done")
                rs.turns = max(rs.turns, int(e.get("turns") or 0))
                rs.commands = max(rs.commands, int(e.get("commands") or 0))

        if not has_any or (rs.turns == 0 and not rs.task):
            continue

        rs.duration_s = round(last_t, 2)
        rs.avg_ttft_ms = round(sum(ttfts) / len(ttfts), 1) if ttfts else 0.0

        # Detect premature step_done heuristics on multi-step tasks
        task_low = rs.task.lower()
        if rs.status == "done" and rs.turns <= 4 and any(k in task_low for k in ("wallpaper", "download", "photos", "background")):
            rs.early_done_suspicious = True

        # Detect non-GUI informational queries that slipped into GUI planner
        if rs.task and _RE_INFO_QUERY.match(rs.task) and not any(k in task_low for k in ("chrome", "browser", "click", "wallpaper", "open ")):
            rs.should_have_routed_locally = True

        # Planner + approximate decider cost (decider ~450 in / 40 out tokens per call)
        planner_cost = estimate_cloud_cost_usd(rs.provider, rs.input_tokens, rs.output_tokens)
        decider_cost = estimate_cloud_cost_usd(rs.decider, rs.decision_calls * 450, rs.decision_calls * 40)
        rs.est_cost_usd = round(planner_cost + decider_cost, 6)
        rs.est_energy_wh = round(
            estimate_energy_wh(
                duration_s=rs.duration_s,
                kind="gui_cloud",
                cloud_calls=rs.turns + rs.decision_calls,
            ),
            6,
        )
        summaries.append(rs)

    return summaries


def mine_app_log(log_path: Path) -> AppLogStats:
    """Parse Freedive timestamped app.log for router, MCP, TTS, and error history."""
    stats = AppLogStats()
    if not log_path.exists():
        return stats

    last_send = ""
    try:
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return stats

    for line in lines:
        m = _RE_APP_LINE.match(line.strip())
        if not m:
            continue
        ts, tag, msg = m.group("ts"), m.group("tag"), m.group("msg")
        if tag == "send":
            last_send = msg.strip()
        elif tag == "route":
            rm = _RE_ROUTE.match(msg)
            if not rm:
                continue
            src = rm.group("src")
            ms = int(rm.group("ms"))
            reply = rm.group("reply")
            if src == "dispatch_gui":
                continue
            # Estimate tiny text-only cost for OpenRouter text/MCP calls
            if src.startswith("mcp:"):
                cost = estimate_cloud_cost_usd("gemini-3.5-flash-lite", 1400, 140)
                energy = estimate_energy_wh(duration_s=ms / 1000.0, kind="cpu", cloud_calls=2)
            elif src.startswith("text:"):
                cost = estimate_cloud_cost_usd(src.split(":", 1)[1], 300, 80)
                energy = estimate_energy_wh(duration_s=ms / 1000.0, kind="cpu", cloud_calls=1)
            elif src.startswith("ollama:"):
                cost = 0.0
                energy = estimate_energy_wh(duration_s=ms / 1000.0, kind="ollama_gpu", cloud_calls=0)
            else:
                cost = 0.0
                energy = estimate_energy_wh(duration_s=ms / 1000.0, kind="cpu", cloud_calls=0)
            stats.routes.append(
                RouteRecord(
                    ts=ts,
                    query=last_send,
                    source=src,
                    latency_ms=ms,
                    reply=reply,
                    est_cost_usd=round(cost, 6),
                    est_energy_wh=round(energy, 6),
                )
            )
            last_send = ""
        elif tag == "tts":
            tm = _RE_TTS_SYNTH.match(msg)
            if tm:
                stats.tts_synths_ms.append(int(tm.group("ms")))
                stats.tts_audio_s.append(float(tm.group("audio")))
        elif tag == "confirm" and "auto-allowed" in msg.lower():
            stats.auto_allowed += 1
        elif tag == "error":
            stats.errors.append(f"[{ts}] {msg}")

    return stats
