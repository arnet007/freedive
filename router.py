"""Smart hybrid router: handles non-GUI queries via local tools/Ollama without vision tokens."""

from __future__ import annotations

import ast
import datetime as dt
import json
import operator
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from browser_tabs import handle_tab_query
from context_memory import ContextMemory
from env_utils import load_windows_env
from hinglish import normalize_hinglish_command
from learning import format_spoken_summary, load_learning_state, promote_suggested_skill, run_learning_cycle
from llm_router import FailoverRouter
from memory_store import MemoryStore
from skills_mcp import MCPManager, SkillRegistry
from system_control import handle_control_query
from voice_id import forget_voice, has_voiceprint
from window_control import handle_window_query

_FAILOVER = FailoverRouter()

_OLLAMA_URL = "http://127.0.0.1:11434"
_OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
_FAST_CLOUD_MODEL = "google/gemini-3.5-flash-lite"
_PREFERRED_MODELS = ("qwen2.5-coder:7b", "dolphin-llama3:8b", "deepseek-r1-1.5b-16k:latest")

_GUI_CUES = re.compile(
    r"\b("
    r"click|double[\s-]click|right[\s-]click|scroll|drag|swipe|hover|"
    r"open|launch|close|switch\s+to|focus|minimi[sz]e|maximi[sz]e|"
    r"save|download|upload|wallpaper|photos|chrome|edge|firefox|browser|"
    r"tab|window|screen|this\s+image|this\s+page|on\s+screen|right\s+here|"
    r"type|press|hotkey|win\+|ctrl\+|alt\+|shift\+|"
    r"install|settings|set\s+as|navigate|go\s+to|search\s+google|youtube|play|pause|"
    r"button|menu|dialog|desktop|folder|file\s+explorer"
    r")\b",
    re.I,
)

_LOCAL_QA_STARTS = re.compile(
    r"^(?:what\s+(?:is|are|was|were)|who\s+is|why\s+|how\s+(?:do|does|can|to)|"
    r"explain|define|translate|write\s+a|draft|compare|difference\s+between|"
    r"tell\s+me\s+(?:about|a)|give\s+me\s+a)\b",
    re.I,
)

_RE_TIME = re.compile(
    r"\b(?:what(?:'s| is)\s+(?:the\s+)?(?:current\s+)?time|what\s+time\s+(?:is\s+it|it\s+is)|"
    r"tell\s+me\s+the\s+time|check\s+the\s+time|current\s+time|time\s+now)\b|^\s*(?:the\s+)?time\s*\??\s*$",
    re.I,
)
_RE_DATE = re.compile(
    r"\b(?:what(?:'s| is)\s+(?:the\s+|today(?:'s)?\s+)?date|what\s+(?:date|day)\s+(?:is\s+it|it\s+is|is\s+today)|"
    r"today(?:'s)?\s+date|current\s+date|tell\s+me\s+the\s+date)\b|^\s*(?:the\s+)?date\s*\??\s*$",
    re.I,
)
_RE_WEATHER = re.compile(
    r"\b(?:weather|temperature|temp|forecast|how\s+hot|how\s+cold|raining)"
    r"(?:\s+(?:in|for|at)\s+([a-zA-Z0-9 ,.-]{2,40}))?\b",
    re.I,
)
_WEATHER_STOP = frozenset({"now", "today", "outside", "here", "right now", "currently", "my area"})
_RE_STATUS = re.compile(
    r"\b(?:system\s+status|pc\s+status|cpu\s+usage|ram\s+usage|memory\s+usage|"
    r"battery(?:\s+(?:status|percentage|level))?|disk\s+space|free\s+space|how\s+much\s+ram)\b",
    re.I,
)
_RE_CALC = re.compile(
    r"^(?:(?:calculate|compute|eval|what\s+is|what(?:'s)|how\s+much\s+is)\s+)?([0-9+\-*/().%\s^]{3,60})\??$",
    re.I,
)
_RE_READ_FILE = re.compile(r"^(?:read|summari[sz]e)\s+(?:file\s+)?[\"']?([A-Za-z]:\\[^\"']+|~[\\/][^\"']+)[\"']?$", re.I)
_RE_MCP_CALL = re.compile(r"^mcp\s+([a-zA-Z0-9_-]+)\s+([a-zA-Z0-9_.-]+)(?:\s+(\{.*\}))?$", re.I)
_RE_LEARNING = re.compile(
    r"\b(?:learning\s+report|run\s+learning|optimi[sz]e\s+from\s+logs|trace\s+optimi[sz]ation|"
    r"cost\s+and\s+energy|energy\s+stats|usage\s+stats|suggest\s+(?:new\s+)?skills)\b",
    re.I,
)
_RE_PROMOTE_SKILL = re.compile(r"^(?:promote|save|accept|install)\s+skill\s+([a-zA-Z0-9_-]+)$", re.I)
_RE_DEEP_RESEARCH = re.compile(r"^(?:deep\s+research(?:\s+(?:on|about))?|research\s+with\s+citations(?:\s+(?:on|about))?)\s+(.+)$", re.I)
_RE_KB_INDEX = re.compile(r"^index\s+(?:my\s+)?(.+?)(?:\s+folder)?$", re.I)
_RE_RUN_PYTHON = re.compile(r"^(?:run\s+python|execute\s+python|python)\s*[: ]\s*(.+)$", re.I | re.S)
_RE_RUN_SHELL = re.compile(r"^(?:run\s+(?:command|shell|powershell)|execute\s+(?:command|shell)|shell|powershell)\s*[: ]\s*(.+)$", re.I)

_BIN_OPS: dict[type[ast.operator], Any] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS: dict[type[ast.unaryop], Any] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def safe_calc(expr: str) -> str | None:
    """Safely evaluate basic arithmetic expressions without eval()."""
    cleaned = expr.replace("^", "**").strip()
    try:
        tree = ast.parse(cleaned, mode="eval")
    except SyntaxError:
        return None

    def _eval(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
            if isinstance(node.op, ast.Pow):
                right = _eval(node.right)
                if abs(right) > 100:
                    raise ValueError("exponent too large")
            return float(_BIN_OPS[type(node.op)](_eval(node.left), _eval(node.right)))
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
            return float(_UNARY_OPS[type(node.op)](_eval(node.operand)))
        raise ValueError("unsupported expression")

    try:
        val = _eval(tree)
        if abs(val - round(val)) < 1e-9:
            return str(int(round(val)))
        return f"{val:.6g}"
    except Exception:
        return None


def get_system_status() -> str:
    """Quick CPU, RAM, C: free disk, and battery report via PowerShell."""
    ps = (
        "$cpu=(Get-CimInstance Win32_Processor | Measure-Object -Property LoadPercentage -Average).Average;"
        "$os=Get-CimInstance Win32_OperatingSystem;"
        "$ramUsed=[math]::Round(($os.TotalVisibleMemorySize-$os.FreePhysicalMemory)/1MB,1);"
        "$ramTot=[math]::Round($os.TotalVisibleMemorySize/1MB,1);"
        "$d=Get-PSDrive C;"
        "$free=[math]::Round($d.Free/1GB,1);"
        "$bat=Get-CimInstance Win32_Battery -ErrorAction SilentlyContinue | Select-Object -First 1;"
        "$bs=if($bat){\", Battery $($bat.EstimatedChargeRemaining)%\"}else{''};"
        "Write-Output \"CPU $([math]::Round($cpu))% | RAM ${ramUsed}/${ramTot} GB | C: ${free} GB free${bs}\""
    )
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", ps],
            text=True,
            timeout=6,
            creationflags=flags,
            stderr=subprocess.DEVNULL,
        ).strip()
        return out or "System status unavailable."
    except Exception as exc:
        return f"System status failed: {exc}"


def _clean_for_speech(text: str) -> str:
    """Strip emojis/symbols and expand temperature units so Kokoro TTS sounds natural."""
    out = text or ""
    out = out.replace("°C", " degrees Celsius").replace("°F", " degrees Fahrenheit")
    out = re.sub(r"[\U00010000-\U0010FFFF\u2600-\u27BF\uFE0F]", "", out)
    out = re.sub(r"\s{2,}", " ", out).strip()
    return out


def _fetch_weather(city: str = "") -> str:
    cleaned = re.sub(r"[?.!,]+$", "", (city or "").strip())
    if cleaned.lower() in _WEATHER_STOP:
        cleaned = ""
    target = cleaned.replace(" ", "+")
    url = f"https://wttr.in/{target}?format=3" if target else "https://wttr.in/?format=3"
    try:
        r = httpx.get(url, timeout=5.0, headers={"User-Agent": "curl/8.0"})
        r.raise_for_status()
        txt = _clean_for_speech(r.text.strip())
        return txt[:160] if txt else "Weather unavailable."
    except Exception as exc:
        return f"Weather lookup failed: {exc}"


def _pick_ollama_model() -> str | None:
    try:
        r = httpx.get(f"{_OLLAMA_URL}/api/tags", timeout=1.5)
        r.raise_for_status()
        names = [m["name"] for m in r.json().get("models", []) if isinstance(m, dict) and m.get("name")]
        for pref in _PREFERRED_MODELS:
            if pref in names:
                return pref
        return names[0] if names else None
    except Exception:
        return None


_NATURAL_MCP_CUES = re.compile(
    r"\b("
    r"search\s+(?:the\s+)?web|look\s+up|latest\s+|news\s+|who\s+won|price\s+of|"
    r"downloads?|desktop|documents|find\s+(?:the\s+)?file|list\s+files|recent\s+files|read\s+file|"
    r"git\s+(?:status|log|commits?)|github|stars?\s+on|open\s+issues|repo|"
    r"system\s+status|cpu|ram|battery|disk|"
    r"pdf|page\s+\d+|knowledge\s+base|my\s+docs|my\s+notes|indexed|deep\s+research|citations|"
    r"(?:latest|newest|downloaded|last)\s+(?:image|picture|photo|wallpaper)"
    r")\b",
    re.I,
)


def _ask_openrouter_with_mcp(
    prompt: str,
    mcp: MCPManager,
    memory_ctx: str = "",
) -> tuple[str, str]:
    """Auto-discover & execute MCP tools via multi-provider failover (NVIDIA free -> OpenRouter :free -> Gemini -> Ollama)."""
    tools = mcp.tool_specs()
    sys_msg = (
        "You are Freedive (also known as Nandi), a concise desktop voice assistant. "
        "Use the provided MCP tools whenever helpful to inspect files, search the web, "
        "check git/GitHub, set a local/downloaded image as wallpaper, or read system status. "
        "Answer in 1 to 2 crisp, natural sentences with no emojis or markdown, suitable for speaking aloud. "
        "Shorten long random hex strings in filenames when speaking."
    )
    if memory_ctx:
        sys_msg += f" {memory_ctx}"

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": sys_msg},
        {"role": "user", "content": prompt},
    ]
    tuned = load_learning_state().get("tuning") or {}
    timeout_s = float(max(10, min(20, int(tuned.get("router_timeout_s") or 12))))

    msg, provider_label = _FAILOVER.chat_completion(
        messages,
        tools=tools or None,
        max_tokens=180,
        timeout_override_s=timeout_s,
    )
    tool_calls = msg.get("tool_calls") or []
    if not tool_calls:
        txt = _clean_for_speech(str(msg.get("content") or ""))
        if not txt:
            raise RuntimeError("Empty provider reply")
        return txt, provider_label

    # Execute up to 3 tool calls and synthesize a concise spoken reply
    messages.append(msg)
    used_labels: list[str] = []
    for tc in tool_calls[:3]:
        fn = tc.get("function") or {}
        fn_name = str(fn.get("name") or "")
        raw_args = fn.get("arguments") or "{}"
        try:
            args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
        except Exception:
            args = {}
        try:
            label, result = mcp.call_by_fullname(fn_name, args)
        except Exception as exc:
            label, result = fn_name, f"Tool error: {exc}"
        used_labels.append(label)
        messages.append(
            {
                "role": "tool",
                "tool_call_id": tc.get("id", ""),
                "name": fn_name,
                "content": str(result)[:3500],
            }
        )

    final_msg, final_provider = _FAILOVER.chat_completion(messages, max_tokens=140, timeout_override_s=timeout_s)
    final_txt = _clean_for_speech(str(final_msg.get("content") or ""))
    if not final_txt:
        raise RuntimeError("Empty reply after tool call")
    return final_txt, f"mcp:{'+'.join(used_labels)} ({final_provider.split(':', 1)[0]})"


def _ask_openrouter_text(prompt: str, memory_ctx: str = "") -> tuple[str, str]:
    key = os.environ.get("OPENROUTER_API_KEY") or load_windows_env().get("OPENROUTER_API_KEY")
    if not key:
        raise RuntimeError("OPENROUTER_API_KEY not set")
    sys_msg = (
        "You are Freedive, a concise desktop voice assistant. "
        "Answer in 1 to 2 short, clear sentences suitable for speaking aloud."
    )
    if memory_ctx:
        sys_msg += f" {memory_ctx}"
    r = httpx.post(
        _OPENROUTER_URL,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json={
            "model": _FAST_CLOUD_MODEL,
            "max_tokens": 120,
            "messages": [
                {"role": "system", "content": sys_msg},
                {"role": "user", "content": prompt},
            ],
        },
        timeout=10.0,
    )
    r.raise_for_status()
    txt = (((r.json().get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
    if not txt:
        raise RuntimeError("Empty OpenRouter reply")
    return txt, _FAST_CLOUD_MODEL


def _ask_ollama(prompt: str, memory_ctx: str = "", model: str | None = None) -> tuple[str, str]:
    chosen = model or _pick_ollama_model()
    if not chosen:
        raise RuntimeError("Ollama not running or no models installed")
    sys_msg = (
        "You are Freedive, a concise desktop voice assistant. "
        "Reply in 1 to 2 short, direct sentences suitable for speaking aloud."
    )
    if memory_ctx:
        sys_msg += f" {memory_ctx}"
    payload = {
        "model": chosen,
        "stream": False,
        "options": {"num_predict": 120},
        "messages": [
            {"role": "system", "content": sys_msg},
            {"role": "user", "content": prompt},
        ],
    }
    r = httpx.post(f"{_OLLAMA_URL}/api/chat", json=payload, timeout=25.0)
    r.raise_for_status()
    reply = (r.json().get("message") or {}).get("content", "").strip()
    # Strip <think>...</think> blocks emitted by reasoning models like deepseek-r1
    reply = re.sub(r"<think>.*?</think>", "", reply, flags=re.S).strip()
    return reply or "Done.", chosen


@dataclass
class RouteResult:
    handled: bool
    source: str = ""  # memory | tool | ollama | mcp | skill
    reply: str = ""
    rewritten_prompt: str = ""


class SmartRouter:
    """Routes non-GUI tasks locally (tools, memory, MCP, Ollama) to save cloud vision tokens."""

    def __init__(
        self,
        memory: MemoryStore,
        skills: SkillRegistry,
        mcp: MCPManager,
        *,
        enabled: bool = True,
    ) -> None:
        self.memory = memory
        self.skills = skills
        self.mcp = mcp
        self.enabled = enabled
        self.context = ContextMemory()

    def toggle(self) -> bool:
        self.enabled = not self.enabled
        return self.enabled

    def enrich_gui_prompt(self, text: str) -> str:
        """Attach relevant memories, recent dialogue context, and matching GUI skill instructions."""
        parts = [text.strip()]
        skill = self.skills.match(text)
        if skill and skill.mode == "gui" and skill.body:
            parts.append(f"[Skill '{skill.name}': {skill.body}]")
        mem_ctx = self.memory.format_prompt_context(text, limit=3)
        if mem_ctx:
            parts.append(mem_ctx)
        recent_ctx = self.context.format_recent_context(limit=3)
        if recent_ctx:
            parts.append(recent_ctx)
        return " ".join(parts)

    def _finish(self, user_text: str, source: str, reply: str) -> RouteResult:
        if source != "sandbox_confirm":
            self.context.record_exchange(user_text, reply, source=source)
            if m := re.match(r"^Opened\s+(.+?)\.?$", reply):
                self.context.record_app(m.group(1))
        return RouteResult(handled=True, source=source, reply=reply)

    def try_handle(self, text: str) -> RouteResult:
        raw_clean = " ".join((text or "").strip().split())
        if not raw_clean:
            return RouteResult(handled=False)
        clean = normalize_hinglish_command(raw_clean)

        # 0. Short-term ContextMemory recall commands
        low_c = clean.lower().rstrip("?.!")
        if re.match(r"^(?:what\s+did\s+i\s+(?:just\s+)?ask|last\s+request|repeat\s+my\s+last\s+command)$", low_c):
            turns = self.context.recent_turns(limit=1)
            msg = f"You asked: {turns[-1]['q']}" if turns else "I don't have a recent request yet."
            return RouteResult(handled=True, source="context", reply=msg)
        if re.match(r"^(?:what\s+was\s+your\s+last\s+answer|last\s+answer|repeat\s+that)$", low_c):
            ans = self.context.last_answer()
            return RouteResult(handled=True, source="context", reply=ans or "I don't have a recent answer yet.")
        if re.match(r"^(?:clear|reset|forget)\s+(?:the\s+)?(?:conversation|chat|context)(?:\s+history)?$", low_c):
            self.context.clear()
            return RouteResult(handled=True, source="context", reply="Cleared recent conversation context.")

        # 1. Explicit memory, Voice ID & provider status commands always work
        if re.match(r"^(?:learn|enroll|record)\s+my\s+voice\b", clean, re.I):
            return RouteResult(handled=True, source="voice_id_enroll", reply="Starting Voice ID enrollment.")
        if re.match(r"^(?:forget|delete|remove|reset)\s+my\s+voice\b", clean, re.I):
            removed = forget_voice()
            return RouteResult(
                handled=True,
                source="voice_id",
                reply="Voice ID voiceprint deleted." if removed else "No saved voiceprint found.",
            )
        if re.match(r"^(?:provider|failover|model)\s+status\??$", clean, re.I):
            vp = "enrolled" if has_voiceprint() else "not enrolled"
            return RouteResult(handled=True, source="router", reply=f"{_FAILOVER.status_summary()}. Voice ID: {vp}.")

        mem_reply = self.memory.handle_memory_command(clean)
        if mem_reply is not None:
            return RouteResult(handled=True, source="memory", reply=mem_reply)

        # 1b. Learning / trace optimization commands
        if m := _RE_PROMOTE_SKILL.match(clean):
            want = m.group(1).strip().lower()
            st = load_learning_state()
            for item in st.get("suggested_skills") or []:
                if str(item.get("name", "")).lower() == want:
                    path = promote_suggested_skill(item, self.skills.directory)
                    self.skills.reload()
                    return RouteResult(handled=True, source="learning", reply=f"Saved new skill '{want}' to {path.name}.")
            return RouteResult(handled=True, source="learning", reply=f"No suggested skill named '{want}'. Run learning report first.")
        if _RE_LEARNING.search(clean) and not re.search(r"\b(chrome|browser|click|wallpaper)\b", clean, re.I):
            st = run_learning_cycle(skills_dir=self.skills.directory)
            return RouteResult(handled=True, source="learning", reply=format_spoken_summary(st))

        if not self.enabled:
            return RouteResult(handled=False, rewritten_prompt=self.enrich_gui_prompt(clean))

        # 1c. Deep research & local document indexing shortcuts
        if m := _RE_DEEP_RESEARCH.match(clean):
            topic = m.group(1).strip().rstrip("?.")
            from research import run_deep_research

            res = run_deep_research(topic)
            rp = Path(res["report_path"]).name if res.get("report_path") else ""
            suffix = f" Saved report as {rp}." if rp else ""
            return RouteResult(handled=True, source="deep_research", reply=f"{res['summary']}{suffix}")
        if m := _RE_KB_INDEX.match(clean):
            target_raw = m.group(1).strip().strip("\"'")
            shortcuts = {
                "downloads": Path.home() / "Downloads",
                "desktop": Path.home() / "Desktop",
                "documents": Path.home() / "Documents",
                "projects": Path.home() / "projects",
            }
            target = shortcuts.get(target_raw.lower(), Path(target_raw).expanduser())
            if target.exists():
                from research import KnowledgeBase

                kb = KnowledgeBase()
                res = kb.index_path(target)
                st = kb.stats()
                return RouteResult(
                    handled=True,
                    source="kb_index",
                    reply=f"Indexed {res['indexed']} files ({res['chunks']} chunks). Total index has {st['files']} files.",
                )

        # 1d. Code / Shell Sandbox (approval-gated via app.py confirm dialog!)
        if m := _RE_RUN_PYTHON.match(clean):
            code = m.group(1).strip()
            from sandbox import check_python_safety

            allowed, read_only, reason = check_python_safety(code)
            if not allowed:
                return RouteResult(handled=True, source="sandbox:blocked", reply=reason)
            payload = {
                "kind": "python",
                "code": code,
                "read_only": read_only,
                "prompt": f"[confirm] python: {code[:90]} ({reason}). Allow?",
            }
            return RouteResult(handled=True, source="sandbox_confirm", reply=json.dumps(payload))
        if m := _RE_RUN_SHELL.match(clean):
            cmd = m.group(1).strip()
            from sandbox import check_shell_safety

            allowed, read_only, reason = check_shell_safety(cmd)
            if not allowed:
                return RouteResult(handled=True, source="sandbox:blocked", reply=reason)
            payload = {
                "kind": "shell",
                "code": cmd,
                "read_only": read_only,
                "prompt": f"[confirm] shell: {cmd[:90]} ({reason}). Allow?",
            }
            return RouteResult(handled=True, source="sandbox_confirm", reply=json.dumps(payload))

        # 2. Explicit MCP call: "mcp <server> <tool> {json}"
        if m := _RE_MCP_CALL.match(clean):
            srv, tool_name, raw_args = m.group(1), m.group(2), m.group(3)
            try:
                args = json.loads(raw_args) if raw_args else {}
                out = self.mcp.call(srv, tool_name, args)
                return RouteResult(handled=True, source="mcp", reply=out[:400])
            except Exception as exc:
                return RouteResult(handled=True, source="mcp", reply=f"MCP error: {exc}")

        # 3. Direct tool-mode skill match
        skill = self.skills.match(clean)
        if skill and skill.mode == "tool" and skill.tool == "system_status":
            return RouteResult(handled=True, source="skill", reply=get_system_status())

        # 3b. Instant browser tab control (new, reopen, switch, close current/last/index; bulk confirms)
        if tab_res := handle_tab_query(clean):
            t_src, t_reply = tab_res
            return self._finish(raw_clean, t_src, t_reply)

        # 3c. Instant Win32 window & layout control (snap, side-by-side, grid, swap, undo, min/max/restore/close)
        if win_res := handle_window_query(clean, recent_apps=self.context.recent_apps(2)):
            w_src, w_reply = win_res
            return self._finish(raw_clean, w_src, w_reply)

        # 3d. Instant Windows media & system control (volume, media keys, brightness, screenshot, lock, known apps)
        if ctrl := handle_control_query(clean):
            c_src, c_reply = ctrl
            return self._finish(raw_clean, c_src, c_reply)

        # 4. Instant local tools (no GUI, no LLM cost)
        if _RE_TIME.search(clean) and not _GUI_CUES.search(clean):
            now = dt.datetime.now().strftime("%I:%M %p").lstrip("0")
            return RouteResult(handled=True, source="tool", reply=f"It's {now}.")
        if _RE_DATE.search(clean) and not _GUI_CUES.search(clean):
            today = dt.datetime.now().strftime("%A, %B %d, %Y")
            return RouteResult(handled=True, source="tool", reply=f"Today is {today}.")
        if _RE_STATUS.search(clean) and not _GUI_CUES.search(clean):
            return RouteResult(handled=True, source="tool", reply=get_system_status())
        if m := _RE_CALC.match(clean):
            expr = m.group(1).strip()
            if any(op in expr for op in "+-*/%^"):
                ans = safe_calc(expr)
                if ans is not None:
                    return RouteResult(handled=True, source="tool", reply=f"{expr} = {ans}")
        if (m := _RE_WEATHER.search(clean)) and not _GUI_CUES.search(clean):
            return RouteResult(handled=True, source="tool", reply=_fetch_weather(m.group(1) or ""))
        if m := _RE_READ_FILE.match(clean):
            target = Path(m.group(1)).expanduser()
            if target.exists() and target.is_file():
                try:
                    content = target.read_text(encoding="utf-8", errors="replace")[:4000]
                    if clean.lower().startswith("summari"):
                        mem_ctx = self.memory.format_prompt_context(clean)
                        reply, mdl = _ask_ollama(f"Summarize this file briefly:\n\n{content}", mem_ctx)
                        return RouteResult(handled=True, source=f"ollama:{mdl}", reply=reply)
                    return RouteResult(handled=True, source="tool", reply=content[:320].replace("\n", " "))
                except Exception as exc:
                    return RouteResult(handled=True, source="tool", reply=f"File read failed: {exc}")

        # 5. Natural-language MCP auto-discovery + fast text Q&A (never hijack mouse/GUI!)
        is_gui = bool(_GUI_CUES.search(clean))
        wants_mcp = bool(self.mcp.tools) and bool(_NATURAL_MCP_CUES.search(clean))
        wants_qa = bool(_LOCAL_QA_STARTS.match(clean))
        # Allow explicit "open chrome" etc. to always stay GUI; ignore "open-jarvis" or "open issues"
        # Direct local wallpaper requests ONLY when user explicitly names a local file or Downloads/latest/newest.
        # Deictic requests ("set that/this image/it as my wallpaper", "download...") ALWAYS go to the GUI agent.
        _wp_mentions_remote_or_ui = bool(
            re.search(
                r"https?://|\.(?:com|org|net|in|io|co)\b|"
                r"\b(?:go\s+to|chrome|edge|firefox|browser|website|webiste|site|page|tab|screen|"
                r"download|save|open|visible|showing|current(?:ly)?|"
                r"(?:this|that|the)\s+(?:image|picture|photo|pic|one)|set\s+it\s+as)\b",
                clean,
                re.I,
            )
        )
        _wp_mentions_local = bool(
            re.search(
                r"[A-Za-z]:\\|\.(?:jpe?g|png|webp|bmp)\b|\b(?:downloads?|latest|newest|last|recent)\b",
                clean,
                re.I,
            )
        )
        local_wallpaper = bool(
            re.search(r"\bwallpaper\b", clean, re.I)
            and _wp_mentions_local
            and not _wp_mentions_remote_or_ui
        )
        explicit_gui = bool(
            re.search(
                r"\b(click|drag|scroll|photos|chrome|edge|firefox|browser|tab|close\s+tab|press|hotkey|type\s+)\b"
                r"|\bopen\s+(?:a\s+|the\s+|my\s+)?(?:chrome|edge|firefox|browser|app|window|tab|photos|settings|notepad|explorer|calculator)\b",
                clean,
                re.I,
            )
            or (re.search(r"\bwallpaper\b", clean, re.I) and not local_wallpaper)
        )
        if local_wallpaper and self.mcp.tools:
            wants_mcp = True
        if (wants_mcp and not explicit_gui) or (not is_gui and wants_qa):
            mem_ctx = " ".join(
                p
                for p in (
                    self.memory.format_prompt_context(clean, limit=3),
                    self.context.format_recent_context(limit=3),
                )
                if p
            )
            try:
                if self.mcp.tools:
                    reply, src = _ask_openrouter_with_mcp(clean, self.mcp, mem_ctx)
                else:
                    reply, used = _ask_openrouter_text(clean, mem_ctx)
                    src = f"text:{used.split('/')[-1]}"
                return self._finish(raw_clean, src, reply)
            except Exception:
                pass
            model = _pick_ollama_model()
            if model:
                try:
                    reply, used = _ask_ollama(clean, mem_ctx, model=model)
                    return self._finish(raw_clean, f"ollama:{used}", _clean_for_speech(reply))
                except Exception as exc:
                    return RouteResult(handled=True, source="router", reply=f"Text reply timed out ({exc}).")
            return RouteResult(handled=True, source="router", reply="Could not reach text model right now.")

        return RouteResult(handled=False, rewritten_prompt=self.enrich_gui_prompt(clean))
