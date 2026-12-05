"""Configuration (PRD §15): defaults ← global config.json ← project override.

Merge order (later wins): built-in defaults, then
``<home>/config.json``, then the project file ``.claude/continuity.json``.
The project file is searched from ``cwd`` up to the git root (inclusive);
outside a git repo only ``cwd`` itself is consulted, so an unrelated ancestor
directory can never disable/override a project.

``CC_CONTINUITY=0`` in the environment disables everything, regardless of files.

``window_tokens`` default chain (PRD §7): if no config file sets it, the
``CLAUDE_CODE_MAX_CONTEXT_TOKENS`` environment value is used; else 262144.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from . import paths


class ConfigError(RuntimeError):
    """A config file exists but cannot be parsed/validated."""


# PRD §15, verbatim.
DEFAULTS: dict = {
    "enabled": True,
    "window_tokens": 262144,
    "warn_ratio": 0.55,
    "rotate_ratio": 0.62,
    "hard_ratio": 0.72,
    "full_auto": True,
    "settle_ms": 1500,
    "boundary_command_regex": (
        r"(pytest|cargo (test|build)|npm (run )?(test|build|lint)"
        r"|go (test|build|vet)|make\b|tsc\b|ruff|mypy)"
    ),
    "git_snapshot": True,
    "snapshot_retention": 20,
    "handoff_max_words": 5000,
    "inline_handoff_max_chars": 12000,
    "notify_command": None,
    "notify_endpoint": "",
    "notify_enabled": False,
    "unattended": False,
    "statusline_ansi": True,
    # Per-turn timestamp pane switch (issue #43). Listed here so
    # `configure --show` (issue #49) always reports the effective value;
    # turn_clock() has always treated a missing key as False, so this is
    # value-identical for every existing code path.
    "turn_clock": False,
    # Progress display (Phase 12): 0 = statusline shimmer (default, today's
    # look), 1 = separate tmux pane (true 50 ms), 2 = statusline
    # "breathing". Missing/invalid values degrade to 0 via progress_mode().
    "progress_type": 0,
    "watchdog_enabled": False,
    "watchdog_health_url": "",
    "watchdog_interval_s": 300,
    "watchdog_stale_minutes": 45,
    "watchdog_max_nudges": 3,
    "watchdog_nudge_text": "Continue.",
    # The DGX model is a single shared resource. When True, at most ONE
    # session may be nudged per tick: the most-recently-active eligible one
    # (max last_ledger_ts — the same "most recently active" the digest relay
    # targets). Older eligible sessions stay dormant so many sessions cannot
    # be revived at once and overload the model. False (default) = legacy
    # behavior, every eligible session may be nudged.
    "watchdog_nudge_only_most_recent": False,
    # Phase 22 frozen-turn escalation: a FROZEN pane with the turn in flight
    # (turn_active) is escalated (ESC force-cancel + frozen-form nudge +
    # generation probe) once it has been frozen this many minutes (consecutive
    # unchanged full ticks × interval). A frozen pane WITHOUT a turn (a
    # picker, a legitimate user wait) gets a single ESC + push at FROZEN and
    # never a nudge.
    "watchdog_frozen_nudge_minutes": 20,
    # Phase 22: the curl timeout for the generation probe's
    # /v1/chat/completions call (the 5-token "ping" completion). A healthy
    # box answers in well under a second; a HUNG vLLM generation (vLLM
    # frozen, /health still 200) never answers, so the timeout IS the
    # detection. Must cover a slow-but-healthy generation, not just the
    # healthy median.
    "watchdog_gen_probe_timeout_s": 180,
    # On a failed health probe the daemon runs this shell command (with
    # the user's own rights) to repair connectivity, then re-probes.
    # Empty string (default) disables the step; set a command in
    # config.json to opt in.
    "watchdog_network_recovery_cmd": "",
    # Power-plug endpoint (Phase 13): a Kasa-compatible smart plug on
    # the LLM box's power path, driven over the legacy Kasa LAN
    # protocol. Empty string (default) degrades state/on/off/cycle to
    # ok:False; set the plug's LAN IP in config.json to opt in.
    # power_plug_port is the PLUG's TCP port (not the local endpoint's,
    # which is fixed 127.0.0.1:9999).
    "power_plug_ip": "",
    "power_plug_port": 9999,
    # Seconds the relay stays off during a cycle (DGX off-detection margin).
    "power_cycle_off_s": 8,
    # Phase 13 auto-recovery (design 7899): the watchdog power-cycles the
    # DGX after this much sustained DOWN (10 min covers box boot + model
    # load); at most one successful cycle per cooldown window (30 min).
    "power_cycle_after_s": 600,
    "power_cycle_cooldown_s": 1800,
    # Phase 13 digest relay: the watchdog log piped into the most
    # recently-active Claude Code session. At most one pane injection per
    # this window (notable entries are always file-logged regardless).
    "watchdog_digest_push_cap_s": 300,
    "redact_patterns": [
        r"(?i)(api[_-]?key|token|secret|password)\s*[=:]\s*\S+",
        r"sk-[A-Za-z0-9]{20,}",
        r"ghp_[A-Za-z0-9]{30,}",
    ],
    # Extra user patterns appended to redact_patterns (opt-in, e.g. a
    # personal domain or ntfy topic). The public defaults stay generic.
    "redact_patterns_extra": [],
    "log_level": "info",
    # Phase 30.1: project keys whose SessionEnd pushes are ALWAYS
    # suppressed — declared noise sources. A third-party app that
    # re-spawns `claude` in a dedicated dir (a menu-bar monitor's probe
    # dir) IS its own project; name that project here and its session
    # end pushes go nowhere from the FIRST end, without waiting for the
    # behavioral churn guard (which would still let 2 through). The
    # ledger entry is still appended (audit data).
    "session_end_push_suppress_projects": [],
    # Lane mode (article capsules, spec 2026-12-02-lane-isolation Design 8):
    # PROJECT-scoped opt-in - the key belongs ONLY in project
    # .claude/continuity.json files (the main checkout + each lane clone),
    # NEVER in the global config.json (8.1b). Fail-closed typed reader
    # lanes_enabled() (turn_clock template below, NOT blink_enabled which
    # fails open); kill chain LANES_OFF file / CC_CONTINUITY_LANES=0
    # (8.2, C76). Flag OFF = byte-identical to today's behavior: no lane
    # code path is entered anywhere (hooks, doctor, launch).
    "lanes_enabled": False,
}


def _git_root(start: Path) -> Path | None:
    """Git toplevel containing ``start``, or None if not in a repo."""
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=start,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return Path(out.stdout.strip())


def _project_config_path(cwd: Path) -> Path | None:
    """The .claude/continuity.json that applies to ``cwd``, if any."""
    try:
        cwd = cwd.resolve()
    except OSError:
        cwd = Path(os.path.abspath(cwd))
    stop: Path | None = _git_root(cwd)
    if stop is None:
        candidates = [cwd]
    else:
        candidates = []
        cur = cwd
        while True:
            candidates.append(cur)
            if cur == stop:
                break
            cur = cur.parent
    for d in candidates:
        p = d / ".claude" / "continuity.json"
        if p.is_file():
            return p
    return None


def _read_json_object(path: Path) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            obj = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        raise ConfigError(f"invalid config file {path}: {e}") from e
    if not isinstance(obj, dict):
        raise ConfigError(f"config file must be a JSON object: {path}")
    return obj


def load_config(cwd: str | Path | None = None) -> dict:
    """Merged config for ``cwd`` (defaults: the process working directory)."""
    if cwd is None:
        cwd = Path.cwd()
    cwd = Path(cwd)

    cfg = dict(DEFAULTS)
    window_explicit = False

    global_path = paths.config_path()
    if global_path.is_file():
        g = _read_json_object(global_path)
        cfg.update(g)
        window_explicit = "window_tokens" in g

    project_path = _project_config_path(cwd)
    if project_path is not None:
        p = _read_json_object(project_path)
        cfg.update(p)
        window_explicit = window_explicit or "window_tokens" in p

    if not window_explicit:
        # PRD §7: default window is CLAUDE_CODE_MAX_CONTEXT_TOKENS, else 262144.
        env = os.environ.get("CLAUDE_CODE_MAX_CONTEXT_TOKENS", "").strip()
        if env.isdigit():
            cfg["window_tokens"] = int(env)

    return cfg


def is_enabled(cfg: dict) -> bool:
    """Effective enable flag: config ``enabled`` AND ``CC_CONTINUITY != "0"``."""
    if not cfg.get("enabled", True):
        return False
    return os.environ.get("CC_CONTINUITY", "1").strip() != "0"


def progress_mode(cfg: dict) -> int:
    """Validated progress display mode (Phase 12).

    ``progress_type``: 0 = statusline shimmer (default / current look),
    1 = separate tmux pane (true 50 ms), 2 = statusline "breathing".
    A missing key or any invalid value (non-int, out of range) degrades to
    0, so an existing install renders byte-identically to today.
    """
    v = cfg.get("progress_type", 0)
    return v if v in (0, 1, 2) else 0


def blink_enabled(cfg: dict) -> bool:
    """Whether the waiting blink is on (issue #11).

    ``blink``: explicit false disables the tab/window blink entirely and
    restores today's behavior. A missing key or any non-bool value
    degrades to True (on whenever the tmux pane animator runs).
    """
    v = cfg.get("blink", True)
    return v if isinstance(v, bool) else True


def turn_clock(cfg: dict) -> bool:
    """Whether the pane shows per-turn timestamps (issue #43).

    Opt-in: a missing key or any non-bool value keeps it off.
    """
    v = cfg.get("turn_clock", False)
    return v if isinstance(v, bool) else False


def lanes_enabled(cfg: dict) -> bool:
    """Whether lane mode (article capsules) is ON for this project.

    Opt-in, PROJECT-scoped only (Design 8.1b): the key belongs in the
    project ``.claude/continuity.json`` files, never in the global
    config.json. Fail-CLOSED typed reader - the turn_clock template
    above, NOT blink_enabled (which fails open): True ONLY for a real
    bool True reached through the kill-switch chain of lanes_status();
    "true"/1/null/any other value -> False (T4). With the flag OFF every
    lane code path is skipped and cc-continuity behaves byte-identically
    to today (Design 8 principle; the CC_CONTINUITY=0 outer gate of
    is_enabled() always wins first).
    """
    return lanes_status(cfg)[0]


def lanes_status(cfg: dict,
                 cwd: str | Path | None = None) -> tuple[bool, str]:
    """Effective lane flag + the LAYER that supplied it (Design 8.2/8.5).

    Precedence (C76): ``CC_CONTINUITY=0`` (kills everything; the caller
    checks it via is_enabled()) > ``<root>/LANES_OFF`` file >
    ``CC_CONTINUITY_LANES=0`` env > project ``.claude/continuity.json``
    > global config.json > DEFAULTS. The LANES_OFF stat happens on EVERY
    call: hooks of running sessions inherit the launching claude's
    process env from launch time, so only the file switch can reach them
    - at their next call (T5). Layers: "LANES_OFF" / "env" /
    "project:<path>" / "global" / "default"; a non-bool value where it
    is set yields "invalid:<layer>" with False so doctor can warn
    ("lanes_enabled must be bool; treated as false", T7).
    """
    if (paths.continuity_home() / "LANES_OFF").is_file():
        return False, "LANES_OFF"
    if os.environ.get("CC_CONTINUITY_LANES", "").strip() == "0":
        return False, "env"
    layers: list[tuple[str, dict]] = []
    g = paths.config_path()
    if g.is_file():
        try:
            layers.append(("global", _read_json_object(g)))
        except ConfigError:
            pass  # load_config raises; this visibility probe must not
    p = _project_config_path(Path(cwd) if cwd is not None else Path.cwd())
    if p is not None:
        try:
            layers.append((f"project:{p}", _read_json_object(p)))
        except ConfigError:
            pass
    v = cfg.get("lanes_enabled", False)
    value = v if isinstance(v, bool) else False
    layer = "default"
    for name, raw in layers:  # global first, project last: project wins
        if "lanes_enabled" in raw:
            rv = raw["lanes_enabled"]
            if isinstance(rv, bool):
                value, layer = rv, name
            else:
                value, layer = False, f"invalid:{name}"
    return value, layer


def drop_global_lane_flag(cfg: dict) -> dict:
    """8.1b persistence seal (0.3.91): strip ``lanes_enabled`` from any
    dict about to be saved as the global config.json (installer save,
    configure save, uninstall save). The key belongs only in project
    ``.claude/continuity.json`` files; the installer used to materialize
    the DEFAULTS entry into the global file. Read paths keep tolerating a
    stale key on disk (lanes_status still reports the "global" layer for
    visibility, and doctor flags it); every save drops it.
    """
    cfg.pop("lanes_enabled", None)
    return cfg


def blink_reply(cfg: dict) -> bool:
    """Whether a finished turn blinks the tab until the user focuses it
    (reply-ready blink, feature request 2026-11-07).

    ``blink_reply``: explicit false disables the turn-end blink only
    (needs-human and selection prompts keep blinking). A missing key or
    any non-bool value degrades to True. Unattended runs
    (``unattended: true``) never write the reply marker regardless.
    """
    v = cfg.get("blink_reply", True)
    return v if isinstance(v, bool) else True


def blink_reply_attention(cfg: dict) -> bool:
    """Whether the reply-ready blink also bounces the iTerm2 Dock (issue #60).

    ``blink_reply_attention``: explicit false keeps the turn-end blink
    tab-only; needs-human and blocked waits keep bouncing the Dock either
    way. A missing key or any non-bool value degrades to True (user
    ruling 2026-11-12: try it on by default, flip the key if it feels
    noisy).
    """
    v = cfg.get("blink_reply_attention", True)
    return v if isinstance(v, bool) else True


def blink_reply_settle(cfg: dict) -> float:
    """Seconds a finished turn stays quiet before the reply blink arms.

    ``blink_reply_settle``: default 5 s (user ruling 2026-11-08: shipped
    at 15 s on 2026-11-07, shortened after live acceptance felt slow).
    The Stop hook always marks reply_ready; the blink gate hides a
    younger marker, and any ledger activity after it (an
    auto-continuation: background task wake, cron fire, tool run)
    consumes it silently, so a session that wakes itself never blinks.
    ``0`` disables the delay. Clamped to [0, 120]; a missing key or
    invalid value (non-numeric, bool) degrades to the default.
    """
    v = cfg.get("blink_reply_settle", 5.0)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return 5.0
    return min(max(float(v), 0.0), 120.0)


def blink_interval(cfg: dict) -> float:
    """Seconds per blink phase (issue #11).

    ``blink_interval``: default 0.5 s. Values are clamped to [0.1, 5.0].
    A missing key or any invalid value (non-numeric, bool) degrades to
    0.5, so a bad edit can never freeze or hammer the animator.
    """
    v = cfg.get("blink_interval", 0.5)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return 0.5
    return min(max(float(v), 0.1), 5.0)


def blink_no_color(cfg: dict) -> bool:
    """Whether the blink uses the red fallback (issue #11).

    ``blink_no_color``: true switches the OFF phase from black to red
    for profiles without a tab color of their own. A missing key or any
    non-bool value degrades to False (black OFF phase).
    """
    v = cfg.get("blink_no_color", False)
    return v if isinstance(v, bool) else False


def session_end_push_suppress(cfg: dict) -> frozenset:
    """Validated Phase 30.1 declared-noise project keys.

    ``session_end_push_suppress_projects``: project keys whose
    SessionEnd pushes are always suppressed. A missing key or any
    invalid value (non-list, non-string entries) degrades to an empty
    set, so an existing install behaves byte-identically to today.
    """
    v = cfg.get("session_end_push_suppress_projects")
    if not isinstance(v, (list, tuple)):
        return frozenset()
    return frozenset(p for p in v if isinstance(p, str) and p)


def redact_patterns(cfg: dict) -> list:
    """Merged redaction patterns: ``redact_patterns`` +
    ``redact_patterns_extra``. A missing key falls back to the
    defaults; a non-list value or a list with no usable string
    patterns also falls back to the defaults — an empty pattern
    set would mean no redaction at all, so it is never allowed.
    Individual non-string entries are dropped.
    """
    base = cfg.get("redact_patterns")
    if not isinstance(base, (list, tuple)):
        base = DEFAULTS["redact_patterns"]
    base = [p for p in base if isinstance(p, str) and p]
    if not base:
        base = DEFAULTS["redact_patterns"]
    extra = cfg.get("redact_patterns_extra") or []
    if not isinstance(extra, (list, tuple)):
        extra = []
    return base + [p for p in extra if isinstance(p, str) and p]
