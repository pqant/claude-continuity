"""Health checks (PRD §16/§17). Read-only except deletion of
``checkpoint.tmp-*`` older than 1 h (PRD §18: ".tmp cleaned by doctor")
and removal of stale project ``lock`` files whose flock the kernel has
already released (dead PID, old ts - issue #79).

Exit code (CLI): 0 iff no check is not-ok; warnings do not fail.
A half-installed or uninstalled machine must never raise — every check
guards its own read errors.
"""

from __future__ import annotations

import dataclasses
import fcntl
import json
import os
import plistlib
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import __version__, managed, notify, skills
from .install import (CLAUDE_MD_BEGIN, CLAUDE_MD_END, MIN_CLAUDE,
                      ZSHRC_BEGIN, ZSHRC_END, parse_version)
from .lock import pid_alive
from .settings_merge import HOOK_EVENTS, is_ours

TMP_MAX_AGE = 3600.0
LOCK_STALE_AFTER = 120.0

# Recommended rotation prerequisites (issue #27): rotation runs with any
# values; 95 keeps native auto-compact (~249K) behind the custom gate.
ROTATION_ENV_OVERRIDE_PCT = "95"


@dataclasses.dataclass
class Check:
    name: str
    ok: bool
    detail: str
    warning: bool = False

    @property
    def symbol(self) -> str:
        if not self.ok:
            return "✗"
        return "!" if self.warning else "✓"


def tmp_age_cutoff() -> float:
    return time.time() - TMP_MAX_AGE


def _safe_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _daemon_running(host, runner, home: Path, name: str) -> bool:
    """Task 7 daemon-check liveness per host kind: TmuxHost →
    ``tmux has-session`` (the supervisor session ends with the child, so
    this is a complete liveness test); SystemdHost → the unit file
    exists (a stopped unit is recovered by the rc self-heal /
    ``daemon ensure`` — hence warning, not failure, in the check)."""
    hkind = host.kind()
    if hkind == "tmux":
        try:
            r = runner(["tmux", "has-session", "-t", host.session(name)],
                       capture_output=True, timeout=15)
            return r.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False
    if hkind == "systemd":
        return host.unit_path(home, name).is_file()
    return False


def run_doctor(home: Path, runner=subprocess.run,
               which=shutil.which) -> list[Check]:
    home = Path(home)
    store = home / ".claude-continuity"
    out: list[Check] = []

    def add(name, ok, detail, warning=False):
        out.append(Check(name, ok, detail, warning))

    from . import hosting  # local: doctor stays import-light
    macos = hosting.kind() == "macos"

    # 1-3: prerequisites
    add("python", sys.version_info >= (3, 11), sys.version.split()[0])
    add("tmux", which("tmux") is not None, which("tmux") or "not on PATH")
    if macos:
        add("zsh", which("zsh") is not None, which("zsh") or "not on PATH")
    else:
        # Task 7: zsh check replaced by shell (zsh OR bash; the detail
        # names the login shell)
        login = (os.environ.get("SHELL") or "/bin/bash").rsplit("/", 1)[-1]
        found = which("zsh") or which("bash")
        add("shell", found is not None,
            f"{login} ({found})" if found else f"{login} (not on PATH)")
    claude = which("claude")
    if claude is None:
        add("claude", False, "claude CLI not on PATH")
    else:
        try:
            r = runner([claude, "--version"], capture_output=True,
                       text=True, timeout=30)
            v = parse_version(r.stdout or "")
        except (OSError, subprocess.SubprocessError):
            v = None
        if v is None:
            add("claude", False, "cannot parse `claude --version`")
        else:
            detail = f"{v[0]}.{v[1]}.{v[2]}"
            add("claude", v >= MIN_CLAUDE, detail,
                warning=v != (2, 1, 209))
            if v != (2, 1, 209):
                out[-1].detail += " — re-run spikes S9/S10/S12 (HANDOFF §7)"

    # 4-5: app + launcher + symlink
    launcher = store / "app" / "bin" / "cc-continuity"
    pkg_ok = (store / "app" / "cc_continuity" / "__init__.py").is_file()
    add("app", pkg_ok and launcher.is_file()
        and os.access(launcher, os.X_OK), str(launcher))
    link = home / ".local" / "bin" / "cc-continuity"
    link_ok = (link.is_symlink() and launcher.is_file()
               and os.path.realpath(link).startswith(
                   os.path.realpath(str(store / "app")) + os.sep))
    add("symlink", link_ok, str(link))

    # 6: config.json
    cfg_path = store / "config.json"
    cfg = _safe_json(cfg_path)
    cfg_ok = isinstance(cfg, dict) and \
        isinstance(cfg.get("window_tokens"), int)
    add("config", cfg_ok, str(cfg_path))

    # 6b: lane mode visibility (Design 8.5, T7): the EFFECTIVE
    # lanes_enabled and the layer that supplied it (default / global /
    # project:<path> / env / LANES_OFF). Visibility, not health: OFF is
    # ok:True. An invalid-typed value warns; the reader fails CLOSED.
    from . import config  # local: doctor stays import-light
    lane_val, lane_layer = config.lanes_status({}, cwd=Path.cwd())
    if lane_layer.startswith("invalid:"):
        add("lanes", False, "lanes_enabled must be bool; treated as "
            f"false ({lane_layer})", warning=True)
    else:
        add("lanes", True, f"lanes_enabled={lane_val} ({lane_layer})")

    # 6c: lane health (build B6, Design 4.1 + 4.5) - READ-ONLY, and only
    # while the flag is ON (8.2: flag OFF skips the lane checks). "While
    # lanes exist" = at least one meta.json under the data root. Both are
    # warnings, never failures: cleanupPeriodDays is the operator's own CC
    # USER setting (cc-continuity must never flip it, 8.4) and the
    # name-source is claude-mem's env - doctor only READS (4.5).
    if lane_val:
        lanes_exist = False
        try:
            lanes_exist = any(
                sub.is_dir() and (sub / "meta.json").is_file()
                for repo_dir in (store / "lanes").glob("*/")
                for sub in repo_dir.iterdir())
        except OSError:
            pass
        if lanes_exist:
            cc_settings = _safe_json(home / ".claude" / "settings.json")
            days = (cc_settings.get("cleanupPeriodDays")
                    if isinstance(cc_settings, dict) else None)
            if isinstance(days, int) and not isinstance(days, bool) \
                    and days >= 3650:
                add("lanes.transcripts", True,
                    f"cleanupPeriodDays={days}")
            else:
                add("lanes.transcripts", False,
                    f"cleanupPeriodDays={days!r} in ~/.claude/settings.json"
                    " - transcripts can be swept before the 9-12 month "
                    "horizon (Design 4.1); the operator sets 3650, "
                    "cc-continuity never writes it", warning=True)
            mode = os.environ.get("CLAUDE_MEM_PROJECT_NAME_SOURCE", "")
            if mode and mode != "path":
                add("lanes.name-source", False,
                    f"CLAUDE_MEM_PROJECT_NAME_SOURCE={mode!r} - only unset "
                    "or 'path' is safe (Design 4.5): a git-remote flip maps "
                    "every clone into the main bucket", warning=True)
            else:
                add("lanes.name-source", True, mode or "unset (path)")
            # cp-312 (reviewer): visibility for the C101 poison. The lane
            # session's EXIT writes the claude-mem needs-auth entry; the
            # launch/rotator seals purge it, but a stale leftover means a
            # launch path never sealed - warn so it is never invisible.
            from .lane import CLAUDE_MEM_CACHE_MARK
            cache = _safe_json(home / ".claude"
                               / "mcp-needs-auth-cache.json")
            if isinstance(cache, dict) and any(
                    CLAUDE_MEM_CACHE_MARK in str(k).lower()
                    for k in cache):
                add("lanes.cache", False,
                    "~/.claude/mcp-needs-auth-cache.json still carries a "
                    "claude-mem entry (C101): a session closed while "
                    "nothing purged - lane and flag-ON main-chain launches "
                    "clear it (Design 8.4 single exception)", warning=True)
            else:
                add("lanes.cache", True, "mcp-needs-auth-cache clean")

    # 6a: config-sanity (issue #36): the rotation gate order plus window
    #     and endpoint plausibility. Warn-only — the values are the user's
    #     call, but an inverted gate must not pass silently.
    from . import config  # local: doctor stays import-light
    problems = []
    ratios = {}
    for k in ("warn_ratio", "rotate_ratio", "hard_ratio"):
        v = (cfg or {}).get(k, config.DEFAULTS[k])
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            problems.append(f"{k}={v!r} (number expected)")
            v = None
        ratios[k] = v
    if all(v is not None for v in ratios.values()):
        if not (0 < ratios["warn_ratio"] <= ratios["rotate_ratio"]
                <= ratios["hard_ratio"] < 1):
            problems.append(
                "gate order broken: " + " ".join(
                    f"{k}={ratios[k]}" for k in
                    ("warn_ratio", "rotate_ratio", "hard_ratio")))
    win = (cfg or {}).get("window_tokens", config.DEFAULTS["window_tokens"])
    if isinstance(win, bool) or not isinstance(win, int) or win < 32768:
        problems.append(f"window_tokens={win} (>= 32768 expected)")
    ep = (cfg or {}).get("notify_endpoint",
                        config.DEFAULTS["notify_endpoint"])
    if ep and not str(ep).startswith(("http://", "https://")):
        problems.append(f"notify_endpoint={ep} (http(s) scheme expected)")
    add("config-sanity", True,
        "; ".join(problems) if problems else
        "gate order, window and endpoint plausible",
        warning=bool(problems))

    # 6b: curl (P9-P11 — notify needs it; install refuses without it)
    curl = which("curl")
    add("curl", curl is not None, curl or "not on PATH")

    # 6c: notify (P9-D3): configured → one test message, ✓/✗ by the curl
    #     exit; unset → "not configured (disabled)" (never a failure)
    ep = (cfg or {}).get("notify_endpoint")
    if not ((cfg or {}).get("notify_enabled") and ep):
        add("notify", True, "not configured (disabled)")
    else:
        ok = notify.send(str(ep), "📌 cc-continuity test",
                         f"{notify.host()} cc-continuity {__version__}",
                         "default", event="notify-test", wait=True,
                         runner=runner)
        add("notify", ok,
            ep if ok else f"{ep} — test send failed (see errors.log)")

    # 7-8: settings hooks + statusLine
    settings = _safe_json(home / ".claude" / "settings.json")
    if not isinstance(settings, dict):
        add("settings-hooks", False, "settings.json missing/invalid")
        add("statusline", False, "settings.json missing/invalid")
    else:
        hooks = settings.get("hooks", {})
        missing = [e for e in HOOK_EVENTS
                   if not any(is_ours(x) for x in hooks.get(e, []))]
        add("settings-hooks", not missing,
            "all 10 events" if not missing else f"missing: {', '.join(missing)}")
        sl = settings.get("statusLine") or {}
        cmd = str(sl.get("command", ""))
        add("statusline", "cc-continuity" in cmd, cmd or "absent")
    # 8b: rotation prerequisites (issue #27): the settings env must keep
    # native auto-compact behind the rotation gate and pin the window the
    # ratios reference. Warning only - these are the user's values.
    from . import config  # local: doctor stays import-light
    raw_env = settings.get("env") if isinstance(settings, dict) else None
    env = raw_env if isinstance(raw_env, dict) else {}
    want_window = str((cfg or {}).get("window_tokens")
                      or config.DEFAULTS["window_tokens"])
    drift = []
    got = str(env.get("CLAUDE_AUTOCOMPACT_PCT_OVERRIDE", "")).strip()
    if got != ROTATION_ENV_OVERRIDE_PCT:
        drift.append(f"CLAUDE_AUTOCOMPACT_PCT_OVERRIDE={got or 'unset'} "
                     f"(recommended {ROTATION_ENV_OVERRIDE_PCT})")
    got_w = str(env.get("CLAUDE_CODE_MAX_CONTEXT_TOKENS", "")).strip()
    if got_w != want_window:
        drift.append(f"CLAUDE_CODE_MAX_CONTEXT_TOKENS={got_w or 'unset'} "
                     f"(expected {want_window})")
    add("rotation-env", True,
        "; ".join(drift) if drift else
        f"override {ROTATION_ENV_OVERRIDE_PCT}, window {want_window}",
        warning=bool(drift))

    # 9: chained statusline target exists (warning only — the user's own
    # script may live outside this HOME in a half-installed machine)
    chained = (cfg or {}).get("chained_statusline")
    if chained:
        target = Path(chained).expanduser()
        add("chained", True, str(target), warning=not target.exists())

    # 9b: claude-hud added-dirs noise (issue #85, warning only): HUD
    # 0.15.4+ renders every workspace.added_dirs entry after the project
    # path, so our legitimate ~/.claude-continuity entry appears as a
    # '+.claude-continuity' segment. The fix lives in the third-party HUD
    # config, so this check only prints the hint.
    hud_cfg_path = home / ".claude" / "plugins" / "claude-hud" / "config.json"
    if chained and ("claude-hud" in str(chained) or hud_cfg_path.is_file()):
        hud_cfg = _safe_json(hud_cfg_path)
        hud_display = hud_cfg.get("display", {}) if isinstance(hud_cfg, dict) else {}
        if hud_display.get("showAddedDirs") is False:
            add("hud-added-dirs", True, "showAddedDirs false")
        else:
            perms = settings.get("permissions", {}) \
                if isinstance(settings, dict) else {}
            dirs = perms.get("additionalDirectories", []) \
                if isinstance(perms, dict) else []
            ours = any(
                str(Path(str(d)).expanduser()) ==
                str(home / ".claude-continuity") for d in dirs)
            if not ours:
                add("hud-added-dirs", True, "our dir not registered")
            else:
                add("hud-added-dirs", True,
                    "claude-hud renders +.claude-continuity from our "
                    "additionalDirectories; set "
                    '{"display": {"showAddedDirs": false}} in '
                    "~/.claude/plugins/claude-hud/config.json",
                    warning=True)

    # 10: CLAUDE.md block
    claude_md = home / ".claude" / "CLAUDE.md"
    md_text = claude_md.read_text(encoding="utf-8") if claude_md.is_file() \
        else ""
    add("claude-md",
        managed.block_present(md_text, CLAUDE_MD_BEGIN, CLAUDE_MD_END),
        str(claude_md))

    # 11: shell rc block — macOS: .zshrc (symlink-aware); non-macOS:
    # the manifest-recorded rc file (Task 6), symlink-aware too
    if macos:
        zshrc = home / ".zshrc"
        target = zshrc.resolve() if zshrc.is_symlink() else zshrc
        ztext = target.read_text(encoding="utf-8") if target.is_file() \
            else ""
        add("zshrc", managed.block_present(ztext, ZSHRC_BEGIN, ZSHRC_END),
            str(target))
    else:
        # Task 7: zshrc check replaced by rc-block (Review Focus 2 —
        # the detail says exactly how to repair it)
        rc = hosting.rc_file_for(home)
        target = rc.resolve() if rc.is_symlink() else rc
        rtext = target.read_text(encoding="utf-8") if target.is_file() \
            else ""
        rc_ok = managed.block_present(rtext, ZSHRC_BEGIN, ZSHRC_END)
        add("rc-block", rc_ok,
            str(target) if rc_ok
            else f"{target} — block missing — re-run: cc-continuity install")

    # 12: skills
    sdir = home / ".claude" / "skills"
    missing_s = [n for n in skills.skill_names()
                 if not (sdir / n / "SKILL.md").is_file()]
    n_skills = len(skills.skill_names())
    add("skills", not missing_s,
        f"{n_skills}/{n_skills}" if not missing_s
        else f"missing: {', '.join(missing_s)}")

    # 13: window vs observed context_window_size (warning only)
    env = (settings or {}).get("env") or {}
    cfg_tokens = env.get("CLAUDE_CODE_MAX_CONTEXT_TOKENS")
    observed = None
    for f in (store / "runtime").glob("*.json"):
        m = _safe_json(f)
        if isinstance(m, dict) and isinstance(m.get("context_window_size"), int):
            observed = max(observed or 0, m["context_window_size"])
    if cfg_tokens and observed:
        try:
            mismatch = int(cfg_tokens) != observed
        except ValueError:
            mismatch = True
        add("window", not mismatch,
            f"config {cfg_tokens} vs observed {observed}",
            warning=mismatch)

    # 14: stale locks - clean up leftover last-holder files of dead runs.
    # The flock is the authority: an old ts + dead PID + kernel-released
    # flock means nobody can still be holding it (a crashed holder's flock
    # died with the process), so the retained diagnostic file is pure
    # residue and doctor removes it (same cleanup precedent as tmp-residue).
    # If the flock is STILL held (inherited-fd edge case) the file survives
    # and the check warns instead - deleting it would lie about the state.
    removed, held = [], []
    for lf in (store / "projects").glob("*/lock"):
        info = _safe_json(lf)
        if not isinstance(info, dict):
            continue
        ts, pid = info.get("ts"), info.get("pid")
        if (isinstance(ts, (int, float)) and not isinstance(ts, bool)
                and time.time() - ts > LOCK_STALE_AFTER
                and isinstance(pid, int) and not pid_alive(pid)):
            try:
                fd = os.open(lf, os.O_RDWR)
            except OSError:
                continue
            try:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    held.append(lf.parent.name)
                else:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                    try:
                        lf.unlink()
                    except FileNotFoundError:
                        pass
                    removed.append(lf.parent.name)
            finally:
                os.close(fd)
    detail = "none"
    if removed:
        detail = "removed " + ", ".join(removed)
    if held:
        detail += ("; " if removed else "") + "held: " + ", ".join(held)
    add("stale-locks", True, detail, warning=bool(removed or held))

    # 15: tmp residue — delete > 1 h, warn about the rest
    deleted, recent = [], []
    for t in store.rglob("checkpoint.tmp-*"):
        if not t.is_dir():
            continue
        try:
            old = time.time() - t.stat().st_mtime > TMP_MAX_AGE
        except OSError:
            continue
        if old:
            shutil.rmtree(t, ignore_errors=True)
            deleted.append(t.name)
        else:
            recent.append(t.name)
    add("tmp-residue", True,
        "none" if not (deleted or recent)
        else f"deleted {deleted} recent {recent}",
        warning=bool(deleted or recent))

    # 16: errors.log tail (warning)
    el = store / "logs" / "errors.log"
    if el.is_file():
        lines = el.read_text(encoding="utf-8", errors="replace").splitlines()
        if lines:
            add("errors-log", True, "…".join(lines[-3:]), warning=True)
        else:
            add("errors-log", True, "empty")
    else:
        add("errors-log", True, "no errors.log")

    # 17: store permissions (warning)
    if store.is_dir():
        mode = os.stat(store).st_mode & 0o777
        add("store-perms", True, oct(mode), warning=mode != 0o700)

    # 18: daemon hosting — macOS (P10-D2): plist present + launchd-
    #     loaded + baked binary still exists (P10-P8 R5); non-macOS
    #     (Task 7): wsl info + daemon state + Windows autostart. Never
    #     raises (half-installed machine rule).
    if macos:
        if not (cfg or {}).get("watchdog_enabled", False):
            add("watchdog", True, "disabled (watchdog_enabled: false)")
        else:
            from . import watchdogd  # local: doctor stays import-light
            plist = watchdogd.plist_path(home)
            plist_ok = plist.is_file()
            binary_ok = True
            if plist_ok:
                try:
                    pl = plistlib.loads(plist.read_bytes())
                    binary = str(pl["ProgramArguments"][0])
                    binary_ok = os.path.isfile(binary)
                except (OSError, ValueError, KeyError, IndexError,
                        plistlib.InvalidFileException):
                    binary_ok = False
            loaded = watchdogd.status_plist(home, runner=runner) is not None
            if plist_ok and loaded and binary_ok:
                add("watchdog", True, "loaded (launchd KeepAlive)")
            elif not plist_ok:
                add("watchdog", False,
                    "enabled but not installed — cc-continuity watchdog "
                    "install")
            elif not binary_ok:
                add("watchdog", False,
                    "plist binary missing — cc-continuity watchdog install")
            else:
                add("watchdog", False,
                    "plist present but not loaded — cc-continuity watchdog "
                    "start")
    else:
        # Task 7 (non-macOS): wsl info + daemon state + Windows autostart
        install_info = (cfg or {}).get("install") or {}
        platform = install_info.get("platform") or hosting.kind()
        if platform in ("wsl1", "wsl2"):
            add("wsl", True,
                "wsl1 — systemd host unavailable, using tmux host"
                if platform == "wsl1" else "wsl2 (+systemd)")
        host = hosting.select_host(runner=runner)
        rt = store / "runtime"
        names = sorted(
            f.name[len("daemon-"):-len(".json")]
            for f in rt.glob("daemon-*.json") if f.is_file())
        if not names:
            add("daemon", True, "none installed")
        else:
            parts, down = [], []
            for n in names:
                running = _daemon_running(host, runner, home, n)
                parts.append(f"{n}: {host.kind()} "
                             f"{'running' if running else 'not running'}")
                if not running:
                    down.append(n)
            detail = "; ".join(parts)
            if down:
                detail += (" — rc self-heal on next shell or "
                           "cc-continuity daemon ensure "
                           + ", ".join(down))
            add("daemon", True, detail, warning=bool(down))
        if platform in ("wsl1", "wsl2"):
            exe = which("schtasks.exe")
            if exe is None:
                add("autostart", True,
                    "not verifiable (Windows interop off)")
            else:
                try:
                    r = runner(["schtasks.exe", "/query", "/tn",
                                "cc-continuity-ensure"],
                               capture_output=True, timeout=15)
                    task_ok = r.returncode == 0
                except (OSError, subprocess.SubprocessError):
                    task_ok = False
                if task_ok:
                    add("autostart", True,
                        "cc-continuity-ensure task present")
                else:
                    distro = os.environ.get("WSL_DISTRO_NAME") \
                        or "<distro>"
                    add("autostart", True,
                        "task missing — schtasks /Create /TN "
                        "cc-continuity-ensure /SC ONLOGON /TR "
                        f'"wsl.exe -d {distro} cc-continuity daemon ensure"',
                        warning=True)

    return out


def render(checks: list[Check]) -> str:
    return "\n".join(f"{c.symbol} {c.name} — {c.detail}" for c in checks)
