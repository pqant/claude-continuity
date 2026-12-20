"""`cc-continuity launch` — the zsh wrapper backend (PRD §6.4, Appendix D).

``plan_launch`` is pure and exhaustively tested; ``run_launch`` (Task 7)
executes the plan, spawning tmux/claude through overridable binaries
(``CC_CONTINUITY_TMUX_BIN`` / ``CC_CONTINUITY_CLAUDE_BIN`` — the Phase-6
fake-tmux pattern) and exporting ``CC_CONTINUITY_NAME`` (S8/F11).

Name prediction: ``next_counter_for`` reads the project counter without
locking — the AUTHORITATIVE increment happens under lock in SessionStart
(``next_counter(requested=…)``). Two concurrent launches in the same
project may predict the same NNN; SessionStart then assigns the second
the next free counter (documented in LIMITATIONS.md, Phase 9).
"""

from __future__ import annotations

import dataclasses
import json
import os
import secrets
from pathlib import Path

from . import naming, paths, project

PASS_SUBCOMMANDS = frozenset({
    "agents", "auth", "auto-mode", "doctor", "gateway", "install", "mcp",
    "plugin", "plugins", "project", "setup-token", "ultrareview",
})
PASS_FLAGS = frozenset({
    "-p", "--print", "--version", "-v", "--help", "-h", "--bg",
    "--background", "--bare",
})
NAME_FLAGS = frozenset({"-n", "--name", "-r", "--resume", "-c", "--continue"})
_NAME_PREFIXES = ("--name=", "--resume=", "--continue=")


@dataclasses.dataclass(frozen=True)
class LaunchPlan:
    mode: str               # "passthrough" | "tmux" | "direct" | "detached"
    claude_args: tuple      # original argv (+ ("-n", name) when computed)
    name: str | None        # computed logical name (None in passthrough/
    #                        # user-supplied-name cases)
    tmux_session: str | None  # modes "tmux"/"detached": "cc-<slug>-<rand4>"
    reason: str


def next_counter_for(cwd: Path) -> int:
    """The NNN the next session in this project will get (prediction only)."""
    root = project.resolve_root(cwd)
    key = project.project_key_for_root(root)
    pfile = paths.project_dir(key) / "project.json"
    try:
        rec = json.loads(pfile.read_text(encoding="utf-8"))
        return int(rec.get("counter", 0)) + 1
    except (OSError, ValueError, TypeError):
        return 1


def _first_positional(argv: list[str]) -> str | None:
    for a in argv:
        if not a.startswith("-"):
            return a
    return None


def plan_launch(argv, *, cwd, in_tmux, interactive,
                disabled: bool = False, no_tmux: bool = False,
                rand=lambda: secrets.token_hex(2)) -> LaunchPlan:
    """Decide how `claude <argv>` should be executed (P7-D9)."""
    argv = tuple(argv)
    if disabled:
        return LaunchPlan("passthrough", argv, None, None,
                          "cc-continuity disabled")
    if no_tmux:
        return LaunchPlan("passthrough", argv, None, None,
                          "CC_CONTINUITY_NO_TMUX set")
    if any(a in PASS_FLAGS for a in argv):
        return LaunchPlan("passthrough", argv, None, None, "pass-through flag")
    pos = _first_positional(argv)
    if pos in PASS_SUBCOMMANDS:
        return LaunchPlan("passthrough", argv, None, None,
                          f"subcommand {pos}")
    if not interactive:
        # Non-TTY launch (background job, script, IDE): the session must
        # still land in a tmux PANE, or $TMUX_PANE is unset and auto-
        # rotation + the animated progress pane are dead for its whole
        # lifetime. "detached" creates the session without attaching;
        # inside tmux already there is nothing to do (direct).
        mode = "direct" if in_tmux else "detached"
    else:
        mode = "direct" if in_tmux else "tmux"
    slug = naming.slug_for_dir(cwd)
    has_name = (any(a in NAME_FLAGS for a in argv)
                or any(a.startswith(_NAME_PREFIXES) for a in argv))
    if has_name:
        return LaunchPlan(
            mode, argv, None,
            f"cc-{slug}-{rand()}" if mode in ("tmux", "detached") else None,
            "user-supplied name/resume flag")
    name = naming.logical_name(slug, next_counter_for(Path(cwd)))
    return LaunchPlan(
        mode, argv + ("-n", name), name,
        f"cc-{slug}-{rand()}" if mode in ("tmux", "detached") else None,
        f"auto name {name}")


# ------------------------------------------------------------- execution

import shlex
import shutil
import subprocess
import sys

from . import config

ENV_PREFIX_PARTS = ("ANTHROPIC", "CLAUDE")  # env var name prefixes to bake in
# Per-session identifiers CC sets in every child it spawns (hooks, Bash
# tool). A `cc-continuity launch` run INSIDE a live CC session sees them in
# os.environ; they must NEVER reach the pane command: a claude that
# inherits the parent's CLAUDE_CODE_SESSION_ID writes its transcript under
# the PARENT's id (the session never gets its own jsonl; pilot audit
# 2026-12-05: 111/271 main-chain sessions missing), and
# CLAUDE_CODE_CHILD_SESSION=1 makes it behave as a child session (no MCP
# spawn, pilot C103). They are never baked and explicitly `env -u` unset in
# the pane, which also neutralizes a stale value inherited from the tmux
# server environment (every pane inherits the server's captured env).
ENV_PREFIX_STRIP = ("CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_CHILD_SESSION")


def _env_prefix(name: str | None) -> list[str]:
    """`env -u KEY … KEY=VAL …` args for the tmux command (P7-D9b).

    A long-running tmux server hands its STALE env to new sessions; baking
    the current process's ANTHROPIC_*/CLAUDE_* vars into the command makes
    the pane independent of the server's age. The per-session identifiers
    in ENV_PREFIX_STRIP are the exception: they describe the CALLING
    session, so they are unset in the pane instead of baked (per-session
    strip, pilot decision (a)).
    """
    pairs: list[str] = []
    for k in ENV_PREFIX_STRIP:
        pairs += ["-u", k]
    if name:
        pairs.append(f"CC_CONTINUITY_NAME={shlex.quote(name)}")
    for k, v in os.environ.items():
        if k in ENV_PREFIX_STRIP:
            continue
        if v and any(k == p or k.startswith(p + "_")
                     for p in ENV_PREFIX_PARTS) and k != "CC_CONTINUITY_NAME":
            pairs.append(f"{k}={shlex.quote(v)}")
    return pairs


def _tmux_bin() -> str:
    return os.environ.get("CC_CONTINUITY_TMUX_BIN") or "tmux"


def _claude_bin() -> str:
    return os.environ.get("CC_CONTINUITY_CLAUDE_BIN") or "claude"


def _exec_claude(claude_bin: str, args: tuple, name: str | None) -> int:
    env = dict(os.environ)
    if name:
        env["CC_CONTINUITY_NAME"] = name
    os.execvpe(claude_bin, [claude_bin, *args], env)
    return 1  # unreachable


def _lane_launch_seal(cfg, cwd: Path) -> None:
    """Design 8.4 SINGLE exception (build B5, cp-312 extension): before a
    launch INTO A LANE dir OR onto the MAIN CHECKOUT of a flag-ON project,
    clear only the claude-mem entry of CC's
    ``~/.claude/mcp-needs-auth-cache.json`` - a stale entry makes every
    later session skip the server spawn entirely (C101; marking is
    intermittent per C104). The reviewer rule (cp-312): the lane session's
    EXIT is what writes the poison, and the return to the main session
    launches on the MAIN checkout - sealing only the lane dir hid the bug whenever the
    operator pre-sealed by hand. With no claude-mem key the purge is a
    byte-identical no-op, so Design 8.6 (flag-ON main checkout matches the
    lane-less build) holds. The operator's ``echo '{}' >`` CACHE SEAL stays
    valid for manual panes; this is the tool-side equivalent WITHOUT the
    wholesale wipe (other servers' OAuth registrations are carried over,
    C103). Gate first (T1: flag OFF never imports the lane module, other
    projects never act); any failure NEVER blocks the launch (the pane
    opens, the operator sees the seal line only when something was actually
    cleared)."""
    try:
        # CC_CONTINUITY=0 kills everything (Design 8.2 kill-chain head).
        # The project layer is resolved for the TARGET dir (the operator's
        # process cwd is wherever the launch was typed, not the capsule).
        if not config.is_enabled(cfg) or \
                not config.lanes_status(cfg, cwd=str(cwd))[0]:
            return
        from . import lane  # lazy: T1 - flag OFF never imports the module
        res = lane.purge_needs_auth_cache()
        if res.get("removed"):
            print("cc-continuity: cleared claude-mem from "
                  "mcp-needs-auth-cache.json (Design 8.4 single exception)",
                  file=sys.stderr)
    except Exception:
        pass  # the seal is protection, never a launch blocker


def run_launch(argv: list[str], *, cwd: str | Path | None = None,
               unattended: bool = False) -> int:
    """Execute the launch plan (PRD §6.4, Appendix D). Returns exit code.

    ``unattended`` (P9-D6): from ``launch --unattended``. Effective =
    flag OR ``config.json["unattended"]`` (P9-P7 — a rotation is a
    /clear in the same process, so the project setting carries the whole
    chain). When effective, spawned (tmux/direct/detached) sessions run
    claude with ``--dangerously-skip-permissions``; passthrough is never
    modified (it is the user's own explicit claude invocation).

    Non-TTY launches (no TTY on stdin/stdout) resolve to mode
    ``"detached"``: a tmux session is created and claude runs in its pane,
    but nothing is attached — so EVERY launch path (interactive terminal,
    background job, script) ends with the session inside a tmux pane.
    """
    cwd = Path(cwd) if cwd is not None else Path.cwd()
    cfg = config.load_config(cwd=cwd)
    _lane_launch_seal(cfg, cwd)
    plan = plan_launch(
        list(argv), cwd=cwd,
        in_tmux=bool(os.environ.get("TMUX")),
        interactive=(os.environ.get("CC_CONTINUITY_FORCE_INTERACTIVE") == "1"
                     or (sys.stdin.isatty() and sys.stdout.isatty())),
        disabled=not config.is_enabled(cfg),
        no_tmux=bool(os.environ.get("CC_CONTINUITY_NO_TMUX")),
    )
    claude_args = plan.claude_args
    if plan.mode in ("tmux", "direct", "detached") and (
            unattended or bool(cfg.get("unattended", False))):
        claude_args = claude_args + ("--dangerously-skip-permissions",)
    tmux_bin = _tmux_bin()
    claude_bin = _claude_bin()
    if plan.mode in ("passthrough", "direct"):
        return _exec_claude(claude_bin, claude_args, plan.name)
    # tmux / detached mode
    if shutil.which(tmux_bin) is None:
        print("cc-continuity: tmux not found — falling back to direct launch",
              file=sys.stderr)
        return _exec_claude(claude_bin, claude_args, plan.name)
    prefix = _env_prefix(plan.name)
    cmd = " ".join(
        ["env", *prefix, "command", claude_bin,
         *[shlex.quote(a) for a in claude_args]])
    r = subprocess.run(
        [tmux_bin, "new-session", "-d", "-s", plan.tmux_session,
         "-c", str(cwd), cmd],
        capture_output=True, text=True)
    if r.returncode != 0:
        print(f"cc-continuity: tmux new-session failed: "
              f"{r.stderr.strip() or r.stdout.strip()}", file=sys.stderr)
        return 1
    if plan.mode == "detached":
        # No TTY to attach to (background job/script): the session lives in
        # the detached tmux session; the pane (and thus $TMUX_PANE,
        # auto-rotation and the animated progress pane) exists either way.
        print(f"cc-continuity: running in detached tmux session "
              f"{plan.tmux_session} (attach with: "
              f"tmux attach -t {plan.tmux_session})", file=sys.stderr)
        return 0
    a = subprocess.run([tmux_bin, "attach-session", "-t", plan.tmux_session])
    if a.returncode != 0:
        print(f"cc-continuity: session started; attach with: "
              f"tmux attach -t {plan.tmux_session}", file=sys.stderr)
        return 0
    return a.returncode
