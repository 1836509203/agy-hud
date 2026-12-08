"""claude-hud inspired modular renderer for Antigravity CLI."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from agy_hud.config import get_agy_cli_dir
from agy_hud.git_info import GitInfo, format_project_path, get_git_info
from agy_hud.i18n import t
from agy_hud.speed import estimate_token_speed, format_token_speed
from agy_hud.themes import RESET, Theme, resolve_theme
from agy_hud.transcript import AgentActivity, TranscriptSummary, parse_transcript
from agy_hud.width import adaptive_bar_width, pad_right_width, truncate_plain, visible_width

EFFORT_TAG_RE = re.compile(
    r"\s*\((xhigh|high|medium|med|low|minimal|thinking|max|auto)\)",
    re.IGNORECASE,
)

EFFORT_SYMBOLS = {
    "minimal": "○",
    "low": "○",
    "medium": "◔",
    "med": "◔",
    "high": "◑",
    "xhigh": "◕",
    "max": "●",
    "thinking": "◑",
}

EFFORT_TEXT = {
    "minimal": "min",
    "low": "low",
    "medium": "medium",
    "med": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "max": "max",
    "thinking": "thinking",
    "auto": "auto",
}

BAR_STYLES = {
    "block": ("█", "░"),
    "line": ("━", "─"),
    "dot": ("●", "○"),
}

COMPLETED_AGENT_RETENTION_SEC = 60.0


def format_duration(seconds: Any) -> str:
    try:
        sec = int(seconds or 0)
    except (TypeError, ValueError):
        return ""
    if sec <= 0:
        return ""
    total_mins = max(1, (sec + 59) // 60)
    if total_mins < 60:
        return f"{total_mins}m"
    hours = total_mins // 60
    mins = total_mins % 60
    if hours >= 24:
        days = hours // 24
        rem_h = hours % 24
        return f"{days}d {rem_h}h" if rem_h > 0 else f"{days}d"
    return f"{hours}h {mins}m" if mins > 0 else f"{hours}h"


def format_elapsed_sec(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    if sec < 1:
        return "<1s"
    if sec < 60:
        return f"{sec}s"
    mins = sec // 60
    rem_s = sec % 60
    if mins < 60:
        return f"{mins}m {rem_s}s" if rem_s else f"{mins}m"
    hours = mins // 60
    rem_m = mins % 60
    return f"{hours}h {rem_m}m" if rem_m else f"{hours}h"


def format_tokens(count: Any) -> str:
    try:
        n = int(count or 0)
    except (TypeError, ValueError):
        return "0"
    if n <= 0:
        return "0"
    if n >= 1_000_000:
        mib = n / 1_048_576
        if abs(mib - round(mib)) < 0.02:
            return f"{int(round(mib))}M"
        val = n / 1_000_000
        return f"{int(round(val))}M" if abs(val - round(val)) < 0.05 else f"{val:.1f}M"
    if n >= 10_000:
        return f"{int(round(n / 1000))}k"
    if n >= 1_000:
        val = n / 1000
        return f"{int(round(val))}k" if abs(val - round(val)) < 0.05 else f"{val:.1f}k"
    return str(n)


def make_bar(pct: float, fill_role: str, theme: Theme, width: int, style: str = "block") -> str:
    pct = max(0.0, min(100.0, float(pct)))
    fill_ch, empty_ch = BAR_STYLES.get(style, BAR_STYLES["block"])
    filled = 0 if pct <= 0 else max(1, min(width, int(round(pct / 100.0 * width))))
    empty = width - filled
    out: list[str] = []
    if filled:
        out.append(theme.fg(fill_ch * filled, fill_role))
    if empty:
        out.append(theme.fg(empty_ch * empty, "bar_empty"))
    return "".join(out)


GEMINI_PREFIX_RE = re.compile(r"^gemini\s+(?:\d+(?:\.\d+)?\s+)?", re.IGNORECASE)


def parse_model_string(raw_name: str, model_id: str = "", effort: str = "") -> tuple[str, str, str]:
    """Parse a model display/id string into (clean_name, effort_key, model_id)."""
    match = EFFORT_TAG_RE.search(raw_name)
    if match:
        if not effort:
            effort = match.group(1)
        clean_name = EFFORT_TAG_RE.sub("", raw_name).strip()
    else:
        clean_name = raw_name.strip()

    return clean_name, effort.strip().lower(), (model_id or raw_name).strip()


def parse_model(data: dict[str, Any]) -> tuple[str, str, str]:
    model_obj = data.get("model", {})
    if isinstance(model_obj, dict):
        model_id = str(model_obj.get("id") or "")
        raw_name = str(model_obj.get("display_name") or model_id or "Gemini")
        effort = str(model_obj.get("effort") or model_obj.get("thinking_level") or "")
    else:
        raw_name = str(model_obj or "Gemini")
        model_id = raw_name
        effort = ""

    return parse_model_string(raw_name, model_id=model_id, effort=effort)


def _format_model_inner(name: str, effort_key: str, show_effort: bool) -> str:
    if show_effort and effort_key:
        sym = EFFORT_SYMBOLS.get(effort_key, "")
        txt = EFFORT_TEXT.get(effort_key, effort_key)
        return f"{name} {sym} {txt}" if sym else f"{name} {txt}"
    return name


def build_model_badge(clean_name: str, effort_key: str, show_effort: bool, theme: Theme) -> str:
    return theme.fg(f"[{_format_model_inner(clean_name, effort_key, show_effort)}]", "model", bold=True)


def shorten_role_model_name(clean_name: str) -> str:
    """Shorten verbose Gemini version prefixes for compact Orchestrator role display."""
    stripped = GEMINI_PREFIX_RE.sub("", clean_name.strip()).strip()
    return stripped or clean_name.strip()


def build_orchestrator_badge(
    planner: tuple[str, str, str],
    executor: tuple[str, str, str],
    show_effort: bool,
    theme: Theme,
) -> str:
    """Render Orchestrator badge showing both Planner and Executor models."""
    p_inner = _format_model_inner(shorten_role_model_name(planner[0]), planner[1], show_effort)
    e_inner = _format_model_inner(shorten_role_model_name(executor[0]), executor[1], show_effort)
    return theme.fg(f"[Orchestrator: {p_inner} → {e_inner}]", "model", bold=True)


def _load_cli_settings() -> dict[str, Any]:
    settings_path = get_agy_cli_dir() / "settings.json"
    if not settings_path.is_file():
        return {}
    try:
        obj = json.loads(settings_path.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def is_orchestrator_model(clean_name: str, model_id: str, data: dict[str, Any]) -> bool:
    probe = f"{clean_name} {model_id}".lower()
    if "orchestrator" in probe or "coordinator" in probe:
        return True
    orch = data.get("orchestrator")
    return isinstance(orch, dict) and bool(orch)


def resolve_orchestrator_roles(
    clean_name: str,
    model_id: str,
    data: dict[str, Any],
) -> tuple[tuple[str, str, str], tuple[str, str, str]] | None:
    """Resolve (planner, executor) model tuples when running in Orchestrator mode."""
    eff_clean, eff_id = clean_name, model_id
    cli_settings: dict[str, Any] | None = None

    if not is_orchestrator_model(clean_name, model_id, data):
        if not data.get("_use_cli_settings"):
            return None
        cli_settings = _load_cli_settings()
        settings_model = str(cli_settings.get("model") or "").strip()
        if not settings_model:
            return None
        s_clean, _, s_id = parse_model_string(settings_model)
        if not is_orchestrator_model(s_clean, s_id, {}):
            return None
        eff_clean, eff_id = s_clean, s_id

    orch = data.get("orchestrator")
    if not isinstance(orch, dict):
        if cli_settings is None:
            cli_settings = _load_cli_settings()
        orch = cli_settings.get("orchestrator")
    if not isinstance(orch, dict):
        orch = {}

    planner_raw = str(orch.get("planner") or "").strip()
    if not planner_raw:
        probe = f"{eff_clean} {eff_id}".lower()
        if "argon" in probe or "g1-pro" in probe:
            planner_raw = "Gemini 4 Argon"
        elif "carbon" in probe:
            planner_raw = "Gemini 4 Carbon"
        elif "opus" in probe:
            planner_raw = "Claude Opus 5.5"
        else:
            planner_raw = "Gemini 4 Neon"

    # Antigravity CLI omits executor from settings.json when set to default (Gemini 4 Hydrogen)
    executor_raw = str(orch.get("executor") or "").strip() or "Gemini 4 Hydrogen"
    return parse_model_string(planner_raw), parse_model_string(executor_raw)


def build_project_part(
    dir_name: str,
    git_info: GitInfo | None,
    theme: Theme,
    include_ab: bool = True,
    max_dir_len: int = 28,
    max_branch_len: int = 26,
) -> str:
    parts: list[str] = []
    if dir_name:
        parts.append(theme.fg(truncate_plain(dir_name, max_dir_len), "project", bold=True))
    if git_info and git_info.branch:
        branch = truncate_plain(git_info.branch, max_branch_len)
        inner = theme.fg(branch, "git_branch")
        if git_info.dirty:
            inner += theme.fg("*", "peach", bold=True)
        if git_info.untracked:
            inner += theme.fg("?", "warn", bold=True)
        if include_ab:
            if git_info.ahead:
                inner += " " + theme.fg(f"↑{git_info.ahead}", "git_branch")
            if git_info.behind:
                inner += " " + theme.fg(f"↓{git_info.behind}", "git_branch")
        parts.append(f"{theme.fg('git:(', 'git_wrap')}{inner}{theme.fg(')', 'git_wrap')}")
    return " ".join(parts)


MODEL_SUBFAMILY_TOKENS = (
    "argon",
    "neon",
    "hydrogen",
    "flash",
    "opus",
    "sonnet",
    "haiku",
    "gpt",
)


def _is_5h_key(key: str) -> bool:
    low = key.lower()
    return low.endswith("-5h") or "-5h-" in low


def _is_weekly_key(key: str) -> bool:
    low = key.lower()
    return "week" in low or low.endswith("-7d") or "-7d-" in low


def select_quota_keys(quota: dict[str, Any], clean_name: str, model_id: str) -> tuple[str | None, str | None]:
    if not isinstance(quota, dict) or not quota:
        return None, None
    probe = f"{clean_name} {model_id}".lower()

    # Map "Orchestrator (Argon)" / "gemini-pro-orchestrator-g1-pro" to argon bucket
    active_tokens = [tok for tok in MODEL_SUBFAMILY_TOKENS if tok in probe]
    if "g1-pro" in probe and "argon" not in active_tokens:
        active_tokens.insert(0, "argon")

    # 1. Check for a model-subfamily specific quota pool first (e.g. gemini-argon-wtu-weekly)
    for tok in active_tokens:
        matching_keys = [k for k in quota if tok in k.lower()]
        if matching_keys:
            k5 = next((k for k in matching_keys if _is_5h_key(k)), None)
            k7 = next((k for k in matching_keys if _is_weekly_key(k)), None)
            if k5 or k7:
                return k5, k7

    # 2. Fall back to provider-group buckets (3P vs standard Gemini)
    is_3p = any(k in probe for k in ("3p", "claude", "gpt", "sonnet", "opus", "haiku", "o1", "o3", "o4"))
    if is_3p:
        k5 = "3p-5h" if "3p-5h" in quota else ("gemini-5h" if "gemini-5h" in quota else None)
        k7 = "3p-weekly" if "3p-weekly" in quota else ("gemini-weekly" if "gemini-weekly" in quota else None)
    else:
        k5 = "gemini-5h" if "gemini-5h" in quota else ("3p-5h" if "3p-5h" in quota else None)
        k7 = "gemini-weekly" if "gemini-weekly" in quota else ("3p-weekly" if "3p-weekly" in quota else None)

    if not k5:
        k5 = next((k for k in quota if _is_5h_key(k)), None)
    if not k7:
        k7 = next((k for k in quota if _is_weekly_key(k)), None)
    return k5, k7


@dataclass
class QuotaPool:
    """Resolved 5h/7d quota bucket pair with display labels."""

    label_5h: str
    item_5h: dict[str, Any] | None
    label_7d: str
    item_7d: dict[str, Any] | None


def _quota_pool_tag(k5: str | None, k7: str | None, role_clean: str) -> str:
    if (k5, k7) == ("gemini-5h", "gemini-weekly"):
        return ""
    keys_probe = f"{k5 or ''} {k7 or ''}".lower()
    if "3p-" in keys_probe:
        return "3P"
    short = shorten_role_model_name(role_clean)
    return short.split()[0] if short else ""


def _pool_sort_key(item: tuple[tuple[str | None, str | None], str]) -> int:
    (k5, k7), _ = item
    if (k5, k7) == ("gemini-5h", "gemini-weekly"):
        return 0
    if k5 is not None and k7 is not None:
        return 1
    return 2


def select_quota_pools(
    quota: dict[str, Any],
    clean_name: str,
    model_id: str,
    lang: str,
    orchestrator_roles: tuple[tuple[str, str, str], tuple[str, str, str]] | None = None,
) -> list[QuotaPool]:
    """Select one or more deduplicated quota pools for the active model(s)."""
    base_5h = t(lang, "quota_5h")
    base_7d = t(lang, "quota_7d")
    if not isinstance(quota, dict) or not quota:
        return []

    if orchestrator_roles is None:
        k5, k7 = select_quota_keys(quota, clean_name, model_id)
        q5 = quota.get(k5) if k5 else None
        q7 = quota.get(k7) if k7 else None
        return [QuotaPool(base_5h, q5, base_7d, q7)] if (q5 or q7) else []

    (p_clean, _, p_id), (e_clean, _, e_id) = orchestrator_roles
    p_keys = select_quota_keys(quota, p_clean, p_id)
    e_keys = select_quota_keys(quota, e_clean, e_id)

    if p_keys == e_keys:
        k5, k7 = p_keys
        q5 = quota.get(k5) if k5 else None
        q7 = quota.get(k7) if k7 else None
        return [QuotaPool(base_5h, q5, base_7d, q7)] if (q5 or q7) else []

    entries = sorted([(p_keys, p_clean), (e_keys, e_clean)], key=_pool_sort_key)
    pools: list[QuotaPool] = []
    for (k5, k7), role_clean in entries:
        q5 = quota.get(k5) if k5 else None
        q7 = quota.get(k7) if k7 else None
        if not q5 and not q7:
            continue
        tag = _quota_pool_tag(k5, k7, role_clean)
        lbl5 = f"{tag} {base_5h}" if tag else base_5h
        lbl7 = f"{tag} {base_7d}" if tag else base_7d
        pools.append(QuotaPool(lbl5, q5, lbl7, q7))
    return pools


def render_context_entry(
    ctx: dict[str, Any],
    display: dict[str, Any],
    lang: str,
    theme: Theme,
    bar_width: int,
    label_width: int = 0,
    pct_pad: int = 0,
    show_ratio: bool = True,
    show_cache: bool = True,
    show_total: bool = True,
    token_speed: float | None = None,
    show_speed: bool = True,
) -> str:
    ctx_limit = ctx.get("context_window_size") or 0
    if ctx_limit <= 0:
        return ""

    used_pct = ctx.get("used_percentage")
    total_in = ctx.get("total_input_tokens") or 0
    total_out = ctx.get("total_output_tokens") or 0
    cumulative = total_in + total_out
    cur = ctx.get("current_usage") or {}

    if used_pct is not None:
        pct = max(0.0, min(100.0, float(used_pct)))
        ctx_used = int(round(pct / 100.0 * ctx_limit))
    else:
        cur_in = (
            (cur.get("input_tokens") or 0)
            + (cur.get("cache_creation_input_tokens") or 0)
            + (cur.get("cache_read_input_tokens") or 0)
        )
        ctx_used = cur_in or ctx.get("total_tokens") or total_in
        pct = max(0.0, min(100.0, (ctx_used / ctx_limit) * 100.0))

    pct_int = int(round(pct))
    warn_th = float(display.get("contextWarningThreshold", 70))
    crit_th = float(display.get("contextCriticalThreshold", 85))

    if pct >= crit_th:
        role = "crit"
        bold = True
    elif pct >= warn_th:
        role = "warn"
        bold = False
    else:
        role = "ctx_ok"
        bold = False

    lbl_raw = t(lang, "context")
    lbl = theme.fg(pad_right_width(lbl_raw, label_width) if label_width else lbl_raw, "subtext")
    pct_str = f"{pct_int}%".rjust(pct_pad) if pct_pad else f"{pct_int}%"

    parts = [lbl]
    if bar_width > 0 and display.get("showContextBar", True):
        parts.append(make_bar(pct, role, theme, bar_width, style=str(display.get("barStyle", "block"))))
    parts.append(theme.fg(pct_str, role, bold=bold))

    if show_ratio and display.get("showContextTokens", True):
        parts.append(theme.fg(f"({format_tokens(ctx_used)}/{format_tokens(ctx_limit)})", "subtext"))

    extras: list[str] = []
    if show_cache and display.get("showCacheHit", True):
        cache_read = cur.get("cache_read_input_tokens") or 0
        cur_in_total = (
            (cur.get("input_tokens") or 0)
            + (cur.get("cache_creation_input_tokens") or 0)
            + cache_read
        )
        if cache_read > 0 and cur_in_total > 0:
            cache_pct = int(round((cache_read / cur_in_total) * 100.0))
            extras.append(theme.fg(f"{t(lang, 'cache')} {cache_pct}%", "git_branch"))

    if show_total and display.get("showSessionTokens", True) and cumulative > 0:
        extras.append(theme.fg(f"{t(lang, 'tokens')} {format_tokens(cumulative)}", "subtext"))

    if show_speed and display.get("showTokenSpeed", True):
        speed_str = format_token_speed(token_speed)
        if speed_str:
            extras.append(theme.fg(speed_str, "usage_ok"))

    if extras:
        dot = theme.fg(" · ", "overlay")
        parts.append(theme.fg("·", "overlay"))
        parts.append(dot.join(extras))

    return " ".join(parts)


def render_quota_entry(
    label_text: str,
    item: dict[str, Any] | None,
    display: dict[str, Any],
    lang: str,
    theme: Theme,
    bar_width: int,
    label_width: int = 0,
    pct_pad: int = 0,
    show_time: bool = True,
) -> str:
    if not item or not display.get("showQuota", True):
        return ""
    frac = item.get("remaining_fraction")
    if frac is None:
        return ""

    rem_pct = max(0.0, min(100.0, float(frac) * 100.0))
    rem_int = int(round(rem_pct))
    mode = str(display.get("quotaValueMode", "remaining")).lower()
    display_pct = (100.0 - rem_pct) if mode == "used" else rem_pct
    display_int = int(round(display_pct))

    warn_th = float(display.get("quotaWarningThreshold", 50))
    crit_th = float(display.get("quotaCriticalThreshold", 20))

    if rem_pct <= crit_th:
        role = "crit"
        bold = True
    elif rem_pct <= warn_th:
        role = "peach"
        bold = False
    else:
        role = "usage_ok"
        bold = False

    lbl = theme.fg(pad_right_width(label_text, label_width) if label_width else label_text, "subtext")
    if rem_int <= 0:
        dur = format_duration(item.get("reset_in_seconds", 0))
        suffix = f" ({dur})" if dur else ""
        limit_txt = f"⚠ {t(lang, 'limit')}{suffix}"
        return f"{lbl} {theme.fg(limit_txt, 'crit', bold=True)}"

    pct_str = f"{display_int}%".rjust(pct_pad) if pct_pad else f"{display_int}%"
    parts = [lbl]
    if bar_width > 0 and display.get("showQuotaBar", True):
        parts.append(make_bar(display_pct, role, theme, bar_width, style=str(display.get("barStyle", "block"))))
    parts.append(theme.fg(pct_str, role, bold=bold))

    if show_time and display.get("showQuotaReset", True):
        dur = format_duration(item.get("reset_in_seconds", 0))
        if dur:
            parts.append(theme.fg(f"({dur})", "subtext"))

    return " ".join(parts)


def render_tools_line(
    summary: TranscriptSummary,
    display: dict[str, Any],
    lang: str,
    theme: Theme,
    max_w: int,
) -> str:
    if not display.get("showTools", True):
        return ""
    if not summary.running_tools and not summary.completed_tools:
        return ""

    sep = theme.fg(" | ", "overlay")
    parts: list[str] = []

    for name, target in summary.running_tools[-2:]:
        seg = f"{theme.fg('◐', 'warn')} {theme.fg(name, 'tool_name')}"
        if target:
            seg += theme.fg(f": {target}", "subtext")
        parts.append(seg)

    max_vis = int(display.get("toolsMaxVisible", 4))
    sorted_done = sorted(summary.completed_tools.items(), key=lambda kv: (-kv[1], kv[0]))
    shown = sorted_done if max_vis <= 0 else sorted_done[:max_vis]
    hidden_count = max(0, len(sorted_done) - len(shown))

    for name, cnt in shown:
        parts.append(f"{theme.fg('✓', 'ctx_ok')} {theme.fg(name, 'text')} {theme.fg(f'×{cnt}', 'subtext')}")

    if hidden_count > 0:
        parts.append(theme.fg(f"+{hidden_count} {t(lang, 'more')}", "subtext"))

    while len(parts) > 1 and visible_width(sep.join(parts)) > max_w:
        parts.pop()

    line = sep.join(parts)
    return line if visible_width(line) <= max_w else ""


def render_agents_lines(
    summary: TranscriptSummary,
    display: dict[str, Any],
    theme: Theme,
    max_w: int,
    now_ts: float,
) -> list[str]:
    if not display.get("showAgents", True) or not summary.agents:
        return []

    max_agents = max(1, int(display.get("agentsMaxVisible", 3)))
    running = [a for a in summary.agents if a.status == "running"][-max_agents:]
    rem_slots = max(0, min(2, max_agents - len(running)))
    recent_done = [
        a
        for a in summary.agents
        if a.status == "completed" and a.end_ts > 0 and 0 <= (now_ts - a.end_ts) <= COMPLETED_AGENT_RETENTION_SEC
    ][-rem_slots:] if rem_slots > 0 else []

    chosen: list[AgentActivity] = [*running, *recent_done]
    lines: list[str] = []
    for ag in chosen:
        icon = theme.fg("◐", "warn") if ag.status == "running" else theme.fg("✓", "ctx_ok")
        role_txt = theme.fg(truncate_plain(ag.role, 26), "agent")
        model_txt = f" {theme.fg(f'[{ag.model}]', 'subtext')}" if ag.model else ""
        elapsed = format_elapsed_sec((ag.end_ts or now_ts) - ag.start_ts) if ag.start_ts > 0 else ""
        elapsed_txt = f" {theme.fg(f'({elapsed})', 'subtext')}" if elapsed else ""
        line = f"{icon} {role_txt}{model_txt}{elapsed_txt}"
        if visible_width(line) <= max_w:
            lines.append(line)
    return lines


def _join(parts: list[str], sep: str) -> str:
    return sep.join(p for p in parts if p)


def _build_header_line(
    model_badge: str,
    dir_name: str,
    git_info: GitInfo | None,
    state_badge: str,
    alert_badges: list[str],
    vim_badge: str,
    duration_badge: str,
    title_raw: str,
    custom_line: str,
    display: dict[str, Any],
    theme: Theme,
    sep: str,
    max_w: int,
) -> str:
    def _title(limit: int) -> str:
        if not title_raw or not display.get("showSessionTitle", True):
            return ""
        clean = " ".join(title_raw.split())
        return theme.fg(truncate_plain(clean, limit), "subtext") if clean else ""

    show_ab = bool(display.get("showGitAheadBehind", True))
    proj_full = build_project_part(dir_name, git_info, theme, include_ab=show_ab)
    proj_compact = build_project_part(dir_name, git_info, theme, include_ab=False)
    proj_tight = build_project_part(dir_name, git_info, theme, include_ab=False, max_dir_len=16, max_branch_len=14)
    custom_seg = theme.fg(custom_line, "peach") if custom_line else ""

    candidates = [
        [model_badge, proj_full, state_badge, *alert_badges, vim_badge, duration_badge, _title(24), custom_seg],
        [model_badge, proj_full, state_badge, *alert_badges, vim_badge, duration_badge, _title(14), custom_seg],
        [model_badge, proj_full, state_badge, *alert_badges, vim_badge, duration_badge, custom_seg],
        [model_badge, proj_compact, state_badge, *alert_badges, vim_badge],
        [model_badge, proj_compact, *alert_badges],
        [model_badge, proj_tight, *alert_badges],
        [model_badge, *alert_badges],
    ]
    for segs in candidates:
        line = _join(segs, sep)
        if visible_width(line) <= max_w:
            return line
    return _join([model_badge, *alert_badges], sep)


def _pick_context_row(
    ctx: dict[str, Any],
    display: dict[str, Any],
    lang: str,
    theme: Theme,
    bar_w: int,
    align_w: int,
    max_w: int,
    token_speed: float | None = None,
) -> str:
    ctx_candidates = [
        render_context_entry(ctx, display, lang, theme, bar_width=bar_w, label_width=align_w, pct_pad=3, show_ratio=True, show_cache=True, show_total=True, token_speed=token_speed, show_speed=True),
        render_context_entry(ctx, display, lang, theme, bar_width=bar_w, label_width=align_w, pct_pad=3, show_ratio=True, show_cache=True, show_total=False, token_speed=token_speed, show_speed=True),
        render_context_entry(ctx, display, lang, theme, bar_width=bar_w, label_width=align_w, pct_pad=3, show_ratio=True, show_cache=True, show_total=False, token_speed=token_speed, show_speed=False),
        render_context_entry(ctx, display, lang, theme, bar_width=bar_w, label_width=align_w, pct_pad=3, show_ratio=True, show_cache=False, show_total=False, token_speed=token_speed, show_speed=False),
        render_context_entry(ctx, display, lang, theme, bar_width=bar_w, label_width=align_w, pct_pad=3, show_ratio=False, show_cache=False, show_total=False, token_speed=token_speed, show_speed=False),
        render_context_entry(ctx, display, lang, theme, bar_width=0, label_width=align_w, pct_pad=3, show_ratio=True, show_cache=False, show_total=False, token_speed=token_speed, show_speed=False),
    ]
    return next((r for r in ctx_candidates if not r or visible_width(r) <= max_w), ctx_candidates[-1])


def _build_telemetry_lines(
    ctx: dict[str, Any],
    pools: list[QuotaPool],
    display: dict[str, Any],
    lang: str,
    theme: Theme,
    sep: str,
    term_width: int,
    max_w: int,
    token_speed: float | None = None,
) -> list[str]:
    bar_w = adaptive_bar_width(term_width)
    show_quota = bool(display.get("showQuota", True))

    active_entries: list[tuple[str, dict[str, Any]]] = []
    if show_quota:
        for pool in pools:
            for lbl, item in ((pool.label_5h, pool.item_5h), (pool.label_7d, pool.item_7d)):
                if item and item.get("remaining_fraction") is not None:
                    active_entries.append((lbl, item))

    ctx_inline = render_context_entry(ctx, display, lang, theme, bar_width=bar_w, token_speed=token_speed)
    quota_inlines = [
        render_quota_entry(lbl, item, display, lang, theme, bar_width=bar_w)
        for lbl, item in active_entries
    ]
    combined = _join([ctx_inline, *quota_inlines], sep)
    if combined and visible_width(combined) <= max_w:
        return [combined]

    # 2-line attempt: aligned Context line + all quota entries on one line
    if active_entries:
        first_lbl, first_item = active_entries[0]
        align_w_single = max(visible_width(t(lang, "context")), visible_width(first_lbl))
        q_first = render_quota_entry(first_lbl, first_item, display, lang, theme, bar_width=bar_w, label_width=align_w_single, pct_pad=3)
        q_rest = [
            render_quota_entry(lbl, item, display, lang, theme, bar_width=bar_w)
            for lbl, item in active_entries[1:]
        ]
        quota_one_line = _join([q_first, *q_rest], sep)
        if quota_one_line and visible_width(quota_one_line) <= max_w:
            ctx_row = _pick_context_row(ctx, display, lang, theme, bar_w, align_w_single, max_w, token_speed=token_speed)
            return [ln for ln in (ctx_row, quota_one_line) if ln]

    # Column-aligned vertical stacking per pool (claude-hud label-align style, CJK-width accurate)
    leading_labels = [t(lang, "context")]
    if show_quota:
        for pool in pools:
            if pool.item_5h and pool.item_5h.get("remaining_fraction") is not None:
                leading_labels.append(pool.label_5h)
            elif pool.item_7d and pool.item_7d.get("remaining_fraction") is not None:
                leading_labels.append(pool.label_7d)
    align_w = max(visible_width(lb) for lb in leading_labels)

    lines: list[str] = []
    ctx_row = _pick_context_row(ctx, display, lang, theme, bar_w, align_w, max_w, token_speed=token_speed)
    if ctx_row:
        lines.append(ctx_row)

    if not show_quota:
        return lines

    for pool in pools:
        q5_aligned = render_quota_entry(pool.label_5h, pool.item_5h, display, lang, theme, bar_width=bar_w, label_width=align_w, pct_pad=3)
        if q5_aligned:
            q7_pair = render_quota_entry(pool.label_7d, pool.item_7d, display, lang, theme, bar_width=bar_w)
            quota_combined = _join([q5_aligned, q7_pair], sep)
        else:
            quota_combined = render_quota_entry(pool.label_7d, pool.item_7d, display, lang, theme, bar_width=bar_w, label_width=align_w, pct_pad=3)
        if quota_combined and visible_width(quota_combined) <= max_w:
            lines.append(quota_combined)
            continue

        for lbl, item in ((pool.label_5h, pool.item_5h), (pool.label_7d, pool.item_7d)):
            if not item or item.get("remaining_fraction") is None:
                continue
            lbl_w = max(align_w, visible_width(lbl))
            row_candidates = [
                render_quota_entry(lbl, item, display, lang, theme, bar_width=bar_w, label_width=lbl_w, pct_pad=3, show_time=True),
                render_quota_entry(lbl, item, display, lang, theme, bar_width=max(4, bar_w - 2), label_width=lbl_w, pct_pad=3, show_time=True),
                render_quota_entry(lbl, item, display, lang, theme, bar_width=0, label_width=lbl_w, pct_pad=3, show_time=True),
                render_quota_entry(lbl, item, display, lang, theme, bar_width=0, label_width=lbl_w, pct_pad=3, show_time=False),
            ]
            chosen = next((r for r in row_candidates if not r or visible_width(r) <= max_w), row_candidates[-1])
            if chosen:
                lines.append(chosen)

    return lines


def render_hud(
    data: dict[str, Any],
    config: dict[str, Any],
    *,
    transcript_summary: TranscriptSummary | None = None,
    git_info_override: GitInfo | None = None,
    use_git_override: bool = False,
    token_speed_override: float | None = None,
    use_speed_override: bool = False,
    now_ts: float | None = None,
) -> list[str]:
    """Render the complete status line as a list of ANSI-colored lines."""
    if now_ts is None:
        now_ts = datetime.now(timezone.utc).timestamp()

    theme = resolve_theme(config)
    lang = str(config.get("language") or "en")
    layout = str(config.get("layout") or "expanded")
    display = config.get("display") or {}
    sep = theme.fg(" │ ", "overlay")

    term_width = int(data.get("terminal_width") or 100)
    max_w = max(28, term_width - 2)

    # 1. Model & effort
    clean_model, effort_key, model_id = parse_model(data)
    orchestrator_roles = resolve_orchestrator_roles(clean_model, model_id, data)
    if not display.get("showModel", True):
        model_badge = ""
    elif orchestrator_roles is not None:
        model_badge = build_orchestrator_badge(*orchestrator_roles, bool(display.get("showEffort", True)), theme)
    else:
        model_badge = build_model_badge(clean_model, effort_key, bool(display.get("showEffort", True)), theme)

    # 2. Project & Git
    ws = data.get("workspace") or {}
    cwd = str(ws.get("current_dir") or data.get("cwd") or ws.get("project_dir") or "")
    dir_name = format_project_path(cwd, int(config.get("pathLevels", 1))) if display.get("showProject", True) else ""

    if not display.get("showGit", True):
        git_info = None
    elif use_git_override:
        git_info = git_info_override
    else:
        git_info = get_git_info(cwd, fallback_branch=str(ws.get("branch") or ""))

    # 3. Transcript activity (tools + subagents + duration)
    need_transcript = bool(
        display.get("showTools", True)
        or display.get("showAgents", True)
        or display.get("showDuration", False)
    )
    summary = (
        transcript_summary
        if transcript_summary is not None
        else (parse_transcript(data, now_ts=now_ts) if need_transcript else TranscriptSummary())
    )

    tools_line = render_tools_line(summary, display, lang, theme, max_w)
    agent_lines = render_agents_lines(summary, display, theme, max_w, now_ts)

    # 4. Conditional status badges
    state_badge = ""
    alert_badges: list[str] = []
    vim_badge = ""
    if display.get("showStatusBadges", True):
        raw_state = str(data.get("agent_state") or "").strip().lower()
        state_key_map = {
            "thinking": "thinking",
            "working": "working",
            "running": "working",
            "streaming": "working",
            "tool_use": "tool",
            "tool": "tool",
        }
        state_key = state_key_map.get(raw_state, "")
        if state_key == "tool" and "◐" in tools_line:
            state_key = ""
        if state_key:
            state_badge = f"{theme.fg('◐', 'warn')} {theme.fg(t(lang, state_key), 'subtext')}"

        if (data.get("sandbox") or {}).get("enabled") is True:
            alert_badges.append(theme.fg(t(lang, "sandbox"), "peach", bold=True))
        if data.get("tool_confirmation_pending") is True:
            alert_badges.append(theme.fg(f"⚠ {t(lang, 'confirm')}", "crit", bold=True))

        vim_mode = str((data.get("vim") or {}).get("mode") or "").strip().upper()
        if vim_mode:
            vim_badge = theme.fg(f"VIM {vim_mode}", "flamingo", bold=True)

    duration_badge = ""
    if display.get("showDuration", False) and summary.session_start_ts > 0:
        dur_str = format_duration(max(0, int(now_ts - summary.session_start_ts)))
        if dur_str:
            duration_badge = theme.fg(dur_str, "subtext")

    title_raw = str(data.get("conversation_title") or data.get("session_title") or "").strip()
    custom_line = str(display.get("customLine") or "").strip()

    # 5. Context & Quota & Token Speed
    ctx = data.get("context_window") or {}
    quota = data.get("quota") or {}
    pools = select_quota_pools(quota, clean_model, model_id, lang, orchestrator_roles=orchestrator_roles)

    if not display.get("showTokenSpeed", True):
        token_speed = None
    elif use_speed_override:
        token_speed = token_speed_override
    else:
        token_speed = estimate_token_speed(data, now_ts=now_ts)

    header_lines: list[str] = []
    if layout == "compact":
        bar_w = adaptive_bar_width(term_width)
        ctx_short = render_context_entry(
            ctx, display, lang, theme, bar_width=bar_w, show_ratio=False, show_cache=False, show_total=False, show_speed=False
        )
        speed_badge = ""
        if display.get("showTokenSpeed", True):
            speed_str = format_token_speed(token_speed)
            if speed_str:
                speed_badge = theme.fg(speed_str, "usage_ok")
        quota_shorts = [
            seg
            for pool in pools
            for lbl, item in ((pool.label_5h, pool.item_5h), (pool.label_7d, pool.item_7d))
            if (seg := render_quota_entry(lbl, item, display, lang, theme, bar_width=0))
        ]
        quota_primaries = [
            seg
            for pool in pools
            if (
                seg := (
                    render_quota_entry(pool.label_5h, pool.item_5h, display, lang, theme, bar_width=0)
                    or render_quota_entry(pool.label_7d, pool.item_7d, display, lang, theme, bar_width=0)
                )
            )
        ]
        proj = build_project_part(dir_name, git_info, theme, include_ab=bool(display.get("showGitAheadBehind", True)))
        compact_candidates = [
            [model_badge, ctx_short, speed_badge, proj, *quota_shorts, state_badge, *alert_badges, vim_badge],
            [model_badge, ctx_short, proj, *quota_shorts, state_badge, *alert_badges, vim_badge],
            [model_badge, ctx_short, proj, *quota_primaries, *alert_badges],
            [model_badge, ctx_short, *quota_primaries, *alert_badges],
            [model_badge, ctx_short, *(quota_primaries[:1]), *alert_badges],
            [model_badge, ctx_short, *alert_badges],
        ]
        chosen_compact = next(
            (ln for segs in compact_candidates if visible_width(ln := _join(segs, sep)) <= max_w),
            _join([model_badge, *alert_badges], sep),
        )
        if chosen_compact:
            header_lines.append(chosen_compact)
    else:
        line1 = _build_header_line(
            model_badge=model_badge,
            dir_name=dir_name,
            git_info=git_info,
            state_badge=state_badge,
            alert_badges=alert_badges,
            vim_badge=vim_badge,
            duration_badge=duration_badge,
            title_raw=title_raw,
            custom_line=custom_line,
            display=display,
            theme=theme,
            sep=sep,
            max_w=max_w,
        )
        telemetry_lines = _build_telemetry_lines(
            ctx=ctx,
            pools=pools,
            display=display,
            lang=lang,
            theme=theme,
            sep=sep,
            term_width=term_width,
            max_w=max_w,
            token_speed=token_speed,
        )
        header_lines = [ln for ln in (line1, *telemetry_lines) if ln]

    activity_lines = [ln for ln in (tools_line, *agent_lines) if ln]
    output: list[str] = list(header_lines)
    if config.get("showSeparators") and header_lines and activity_lines:
        rule_w = min(max_w, max(20, max(visible_width(ln) for ln in header_lines)))
        output.append(theme.fg("─" * rule_w, "overlay"))
    output.extend(activity_lines)

    return [f"{RESET}{ln}" for ln in output]
