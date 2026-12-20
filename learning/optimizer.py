"""Learning cycle: tunes routing thresholds, suggests skills, and writes Markdown report."""

from __future__ import annotations

import json
import re
import time
from collections import Counter
from pathlib import Path
from typing import Any

from .metrics import estimate_energy_wh
from .miner import AppLogStats, RunSummary, mine_app_log, mine_runs_dir

_DEFAULT_TRAY_DIR = Path(__file__).resolve().parent.parent
_DEFAULT_RUNS_DIR = _DEFAULT_TRAY_DIR.parent / "freefall-cli" / "runs"

_STOP_WORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "into", "your", "have",
        "are", "was", "were", "can", "you", "my", "me", "it", "to", "in", "on", "of",
        "as", "at", "by", "or", "is", "a", "an", "please", "just", "now", "set", "get",
        "open", "use", "then", "also", "what", "how", "why", "who",
    }
)


def state_path() -> Path:
    return Path.home() / ".freefall" / "learning_state.json"


def report_path() -> Path:
    return Path.home() / ".freefall" / "learning_report.md"


def load_learning_state(path: Path | None = None) -> dict[str, Any]:
    target = path or state_path()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def _existing_skill_names(skills_dir: Path) -> set[str]:
    if not skills_dir.exists():
        return set()
    return {p.stem.lower() for p in skills_dir.glob("*.md")}


def _suggest_skills(runs: list[RunSummary], app_stats: AppLogStats, existing: set[str]) -> list[dict[str, str]]:
    """Find recurring multi-step tasks and propose new agentskills.io-style skills."""
    counter: Counter[str] = Counter()
    examples: dict[str, str] = {}

    for r in runs:
        if not r.task:
            continue
        low = r.task.lower()
        if any(k in low for k in ("chrome", "tab")) and any(k in low for k in ("close", "new", "search")):
            key = "chrome-tab-workflow"
        elif "youtube" in low:
            key = "youtube-media"
        elif "screenshot" in low or "describe" in low:
            key = "screen-describe"
        elif "notepad" in low or "write " in low:
            key = "quick-note"
        elif "wallpaper" in low or "background" in low:
            key = "set-wallpaper"
        elif "download" in low:
            key = "find-download"
        else:
            words = [w for w in re.findall(r"[a-z]{4,}", low) if w not in _STOP_WORDS]
            if len(words) < 2:
                continue
            key = f"{words[0]}-{words[1]}"
        counter[key] += 1
        examples.setdefault(key, r.task)

    for rec in app_stats.routes:
        if rec.source.startswith("mcp:"):
            tool_part = rec.source.split(".", 1)[-1].replace("_", "-")
            key = f"mcp-{tool_part}"
            counter[key] += 1
            examples.setdefault(key, rec.query)

    suggestions: list[dict[str, str]] = []
    for name, count in counter.most_common(8):
        if name.lower() in existing:
            continue
        if count < 2 and not name.startswith("chrome-") and not name.startswith("youtube-"):
            continue
        mode = "tool" if name.startswith("mcp-") else "gui"
        suggestions.append(
            {
                "name": name,
                "count": str(count),
                "mode": mode,
                "triggers": name.replace("-", ", "),
                "example": examples.get(name, "")[:120],
                "body": (
                    f"Handle recurring '{name}' requests cleanly. Example seen {count}x: "
                    f"\"{examples.get(name, '')[:120]}\""
                ),
            }
        )
        if len(suggestions) >= 5:
            break
    return suggestions


def promote_suggested_skill(skill: dict[str, str], skills_dir: Path | None = None) -> Path:
    """Write a suggested skill dict into %USERPROFILE%\\.freefall\\skills\\<name>.md."""
    target_dir = skills_dir or (Path.home() / ".freefall" / "skills")
    target_dir.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9-]+", "-", skill["name"].lower()).strip("-") or "custom-skill"
    path = target_dir / f"{slug}.md"
    content = (
        "---\n"
        f"name: {slug}\n"
        f"description: Auto-suggested skill from Freedive learning ({skill.get('count', '1')}x seen)\n"
        f"triggers: {skill.get('triggers', slug)}\n"
        f"mode: {skill.get('mode', 'gui')}\n"
        "---\n"
        f"{skill.get('body', '').strip()}\n"
    )
    path.write_text(content, encoding="utf-8")
    return path


def _compute_tuning(runs: list[RunSummary], app_stats: AppLogStats) -> dict[str, Any]:
    """Derive practical routing threshold recommendations from measured traces."""
    gui_misroutes = [r for r in runs if r.should_have_routed_locally]
    high_interrupt_runs = [r for r in runs if r.interrupts >= 50]
    early_done_runs = [r for r in runs if r.early_done_suspicious]

    mcp_latencies = [r.latency_ms for r in app_stats.routes if r.source.startswith("mcp:")]
    text_latencies = [r.latency_ms for r in app_stats.routes if r.source.startswith("text:")]
    ollama_latencies = [r.latency_ms for r in app_stats.routes if r.source.startswith("ollama:")]

    avg_mcp_ms = round(sum(mcp_latencies) / len(mcp_latencies)) if mcp_latencies else 0
    avg_text_ms = round(sum(text_latencies) / len(text_latencies)) if text_latencies else 0
    avg_ollama_ms = round(sum(ollama_latencies) / len(ollama_latencies)) if ollama_latencies else 0

    notes: list[str] = []
    if gui_misroutes:
        notes.append(f"{len(gui_misroutes)} non-GUI informational query(ies) previously fell into the GUI planner (fixed by SmartRouter).")
    if early_done_runs:
        notes.append(f"{len(early_done_runs)} wallpaper/download run(s) stopped early (<=4 turns) — post-download Win32 wallpaper hook protects against this.")
    if high_interrupt_runs:
        notes.append(f"{len(high_interrupt_runs)} run(s) had >=50 user mouse_move interrupts; pausing hand movement during acting cuts total latency.")
    if avg_mcp_ms > 0:
        notes.append(f"Average MCP tool round-trip is {avg_mcp_ms} ms (well within 12 s timeout).")
    if app_stats.tts_synths_ms:
        avg_synth = sum(app_stats.tts_synths_ms) / len(app_stats.tts_synths_ms)
        avg_audio = sum(app_stats.tts_audio_s) / max(1, len(app_stats.tts_audio_s))
        rtf = (avg_synth / 1000.0) / max(0.01, avg_audio)
        notes.append(f"Kokoro CUDA avg synth {avg_synth:.0f} ms for {avg_audio:.2f} s audio (RTF {rtf:.2f}x — {1/max(0.01,rtf):.1f}x faster than realtime).")

    return {
        "router_timeout_s": max(10, min(20, int((max(avg_mcp_ms, avg_text_ms, 3000) / 1000.0) * 3))),
        "skip_local_ollama_for_qa": (avg_ollama_ms == 0 or avg_ollama_ms > 8000),
        "gui_misroute_count": len(gui_misroutes),
        "early_done_suspicious_count": len(early_done_runs),
        "high_interrupt_runs": len(high_interrupt_runs),
        "avg_mcp_ms": avg_mcp_ms,
        "avg_text_ms": avg_text_ms,
        "notes": notes,
    }


def run_learning_cycle(
    *,
    runs_dir: Path | None = None,
    app_log: Path | None = None,
    skills_dir: Path | None = None,
    out_state: Path | None = None,
    out_report: Path | None = None,
) -> dict[str, Any]:
    """Mine logs, compute cost/latency/energy, tune routing hints, suggest skills, write report."""
    rdir = runs_dir or _DEFAULT_RUNS_DIR
    alog = app_log or (_DEFAULT_TRAY_DIR / "app.log")
    sdir = skills_dir or (Path.home() / ".freefall" / "skills")
    spath = out_state or state_path()
    mpath = out_report or report_path()

    runs = mine_runs_dir(rdir)
    app_stats = mine_app_log(alog)
    existing_skills = _existing_skill_names(sdir)
    suggestions = _suggest_skills(runs, app_stats, existing_skills)
    tuning = _compute_tuning(runs, app_stats)

    # Aggregate totals across GUI runs + routed local/MCP calls + Kokoro TTS
    gui_cost = sum(r.est_cost_usd for r in runs)
    route_cost = sum(r.est_cost_usd for r in app_stats.routes)
    total_cost = round(gui_cost + route_cost, 4)

    gui_energy = sum(r.est_energy_wh for r in runs)
    route_energy = sum(r.est_energy_wh for r in app_stats.routes)
    tts_energy = sum(estimate_energy_wh(duration_s=ms / 1000.0, kind="kokoro_gpu") for ms in app_stats.tts_synths_ms)
    total_energy_wh = round(gui_energy + route_energy + tts_energy, 4)
    total_energy_j = round(total_energy_wh * 3600.0, 1)

    total_in_tok = sum(r.input_tokens for r in runs)
    total_out_tok = sum(r.output_tokens for r in runs)
    gui_avg_s = round(sum(r.duration_s for r in runs) / len(runs), 1) if runs else 0.0
    route_avg_ms = round(sum(r.latency_ms for r in app_stats.routes) / len(app_stats.routes)) if app_stats.routes else 0

    state: dict[str, Any] = {
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "gui_runs_mined": len(runs),
        "routed_queries_mined": len(app_stats.routes),
        "tts_utterances_mined": len(app_stats.tts_synths_ms),
        "auto_allowed_count": app_stats.auto_allowed,
        "total_input_tokens": total_in_tok,
        "total_output_tokens": total_out_tok,
        "est_cost_usd": total_cost,
        "est_energy_wh": total_energy_wh,
        "est_energy_j": total_energy_j,
        "gui_avg_duration_s": gui_avg_s,
        "route_avg_latency_ms": route_avg_ms,
        "tuning": tuning,
        "suggested_skills": suggestions,
    }

    spath.parent.mkdir(parents=True, exist_ok=True)
    spath.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")

    # Render crisp Markdown report
    lines = [
        "# Freedive Learning & Trace Optimization Report",
        "",
        f"Generated: `{state['updated_at']}`",
        "",
        "> **Note:** USD costs and energy (Wh / Joules) are estimates based on logged token counts, measured durations, and laptop-class CPU/GPU power profiles (15 W CPU, 32 W Kokoro CUDA, 40 W Ollama, 0.0003 Wh/cloud call).",
        "",
        "## Summary Totals",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| GUI runs mined (`runs\\*.jsonl`) | **{len(runs)}** |",
        f"| Routed local / MCP queries (`app.log`) | **{len(app_stats.routes)}** |",
        f"| Kokoro CUDA utterances | **{len(app_stats.tts_synths_ms)}** |",
        f"| Auto-allowed confirmations | **{app_stats.auto_allowed}** |",
        f"| Planner tokens (in / out) | **{total_in_tok:,}** / **{total_out_tok:,}** |",
        f"| Estimated total cost (USD) | **${total_cost:.4f}** |",
        f"| Estimated total energy | **{total_energy_wh:.4f} Wh** ({total_energy_j:,.1f} J) |",
        f"| Avg GUI run duration | **{gui_avg_s:.1f} s** |",
        f"| Avg routed/MCP latency | **{route_avg_ms} ms** |",
        "",
        "## Routing & Optimization Findings",
        "",
    ]
    for note in tuning["notes"] or ["Not enough trace data yet — keep using Freedive to build recommendations."]:
        lines.append(f"- {note}")
    lines.extend(
        [
            "",
            f"- **Tuned router timeout:** `{tuning['router_timeout_s']} s`",
            f"- **Skip slow local Ollama for Q&A:** `{tuning['skip_local_ollama_for_qa']}`",
            "",
            "## Suggested New Skills",
            "",
        ]
    )
    if suggestions:
        lines.append("| Skill Name | Seen | Mode | Example Trigger |")
        lines.append("|---|---|---|---|")
        for s in suggestions:
            lines.append(f"| `{s['name']}` | {s['count']}x | `{s['mode']}` | {s['example']} |")
    else:
        lines.append("_All frequent workflows are already covered by your existing skills._")

    lines.extend(["", "## Recent Routed Queries (`app.log`)", ""])
    if app_stats.routes:
        lines.append("| Time | Source | Latency | Est. Cost | Est. Energy | Query |")
        lines.append("|---|---|---|---|---|---|")
        for rec in app_stats.routes[-12:]:
            lines.append(
                f"| `{rec.ts}` | `{rec.source}` | {rec.latency_ms} ms | ${rec.est_cost_usd:.5f} | {rec.est_energy_wh:.5f} Wh | {rec.query[:60]} |"
            )
    else:
        lines.append("_No routed queries logged yet._")

    lines.extend(["", "## Recent GUI Runs (`runs\\*.jsonl`)", ""])
    if runs:
        lines.append("| File | Status | Turns | Time | Interrupts | Est. Cost | Est. Energy | Task |")
        lines.append("|---|---|---|---|---|---|---|---|")
        for r in runs[-12:]:
            flag = " ⚠" if r.early_done_suspicious or r.should_have_routed_locally else ""
            lines.append(
                f"| `{r.file}` | {r.status}{flag} | {r.turns} | {r.duration_s:.1f}s | {r.interrupts} | ${r.est_cost_usd:.4f} | {r.est_energy_wh:.5f} Wh | {r.task[:48]} |"
            )

    mpath.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return state


def format_spoken_summary(state: dict[str, Any]) -> str:
    """Concise 2-sentence spoken summary of learning stats."""
    runs = state.get("gui_runs_mined", 0)
    routes = state.get("routed_queries_mined", 0)
    cost = float(state.get("est_cost_usd", 0.0))
    wh = float(state.get("est_energy_wh", 0.0))
    sug = state.get("suggested_skills") or []
    s_txt = f" I suggested {len(sug)} new skill" + ("s." if len(sug) != 1 else ".") if sug else ""
    return (
        f"Mined {runs} GUI runs and {routes} routed queries. "
        f"Estimated total cost is {cost:.3f} dollars and energy is {wh:.3f} watt hours.{s_txt}"
    )
