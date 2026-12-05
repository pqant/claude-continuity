"""Installer / uninstaller (PRD §17, P7-D1…P7-D12).

``install``: prerequisite checks; copy the app to
``~/.claude-continuity/app/`` + symlink ``~/.local/bin/cc-continuity``;
merge (never replace) ``~/.claude/settings.json`` (hooks, statusLine
chain, env, permissions - home-relative form per S12) with a timestamped
backup; managed block in ``~/.claude/CLAUDE.md`` (Appendix A); the seven
user skills; managed block in ``~/.zshrc`` (Appendix D, symlink-aware);
write ``config.json`` (defaults + window + chained_statusline + manifest).
Idempotent: entries are identifiable by the substring ``cc-continuity``.

``uninstall``: manifest-driven inverse - removes exactly our entries and
blocks, restores the chained status line, keeps
``~/.claude-continuity/projects`` unless ``--purge``. Byte-for-byte
restoration of unmodified user files is a Gate 7 criterion.

Only this module may touch ``~/.claude/settings.json``,
``~/.claude/CLAUDE.md`` and ``~/.zshrc`` (PRD §0.6).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import __version__, atomic, config, managed, skills
from .settings_merge import (ENV_KEYS, ENV_OVERRIDE_KEY, ENV_OVERRIDE_VALUE,
                             HOOK_EVENTS, detect_format, dump_settings,
                             is_ours, merge_settings, our_hook_entry,
                             unmerge_settings)

MIN_CLAUDE = (2, 1, 209)  # Phase 0 verified floor (VERIFICATION.md)

# ---------------------------------------------------------------- constants

CLAUDE_MD_BEGIN = "<!-- cc-continuity:begin -->"
CLAUDE_MD_END = "<!-- cc-continuity:end -->"
CLAUDE_MD_CONTENT = """\
## Session continuity (automatic, applies to every project)
This machine runs cc-continuity. Long work is continued across sessions automatically.
- If you receive a CONTINUITY message asking for a handoff: finish only the step you are in
  (complete the edit, run its test if quick), start nothing new, then write the handoff to the
  exact path given, using the exact template headings. Then end your turn.
- If a tool call is denied with a CONTINUITY reason: write the handoff immediately.
- If your conversation starts with "CONTINUITY RESUME" or a CONTINUITY bootstrap block:
  read the handoff fully, respect the VALIDATION result (diagnose mismatches before changing
  anything), never redo "Completed This Session", start from "Next Atomic Action".
  First line of your reply: "Continuing from cp-<NNN> (<new session name>).";
  before any tool call, then print the navigator panel from the handoff
  (Done/Next + spec ticks) as your first visible output; echo the handoff's
  Transcript: line as the panel's last line formatted as **Transcript:**
  plus the file:// URI wrapped in single backticks (URI byte-verbatim and
  clickable), when present.
- Never edit files under ~/.claude-continuity except the handoff.draft.md you are told to write.
- If you are truly blocked on a human - a destructive or irreversible
  operation, an ambiguous requirement, or the same fix failing 3 times in
  a row - run `cc-continuity signal needs-human "<short reason>"` and end
  your turn: a push goes to the user's phone and they remote in and reply
  in this session. Do not guess in those three cases.
- When the session's goal is complete, run `cc-continuity signal done
  "<one-line summary>"` to send the completion push.
"""

ZSHRC_BEGIN = "# >>> cc-continuity >>>"
ZSHRC_END = "# <<< cc-continuity <<<"
ZSHRC_CONTENT = """\
claude() {
  # bypass only for explicit opt-out; everything else goes through
  # cc-continuity launch, which decides: pass-through (-p/--print/--version/
  # --help/known subcommands), tmux session (TTY), or DETACHED tmux session
  # (non-TTY/background job - the session still gets a tmux pane, so
  # auto-rotation and the animated progress pane always work)
  if [[ "${CC_CONTINUITY:-1}" == 0 || -n "$CC_CONTINUITY_NO_TMUX" ]]; then
    command claude "$@"; return
  fi
  cc-continuity launch -- "$@"   # in $PWD: `command claude -n <slug>-NNN "$@"`
                                 # in a new tmux session "cc-<slug>-<rand4>"
                                 # (no -n added if user passed -n/--name/-r/--resume/-c/--continue)
}
"""

#: The shebang pins the ABSOLUTE interpreter install ran under.
#: `#!/usr/bin/env python3` looked portable but broke the Phase 10
#: LaunchAgent: launchd's minimal PATH has no homebrew, so `env python3`
#: resolved to the system Python (3.9), which cannot parse `dict | None`
#: (TypeError at import → the watchdog crash-looped and never probed).
LAUNCHER_STUB = f'''#!{sys.executable}
"""cc-continuity launcher (written by `cc-continuity install`)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cc_continuity.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
'''


class InstallError(RuntimeError):
    """Prerequisite or pre-flight failure; no user file was modified."""


class UninstallError(RuntimeError):
    """Uninstall cannot proceed safely (unreadable/corrupt state)."""


# ------------------------------------------------------------- primitives


def _ts() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def parse_version(text: str) -> tuple[int, int, int] | None:
    m = re.match(r"(\d+)\.(\d+)\.(\d+)", text or "")
    return tuple(int(x) for x in m.groups()) if m else None


def validate_endpoint(url: str) -> str:
    """P9-P10: the endpoint must be a full http(s):// URL. Returns the
    stripped URL; raises ``InstallError`` otherwise."""
    url = (url or "").strip()
    if url.lower().startswith(("http://", "https://")):
        return url
    raise InstallError(
        f"invalid ntfy endpoint {url!r} - expected a full http(s):// URL "
        "(e.g. https://ntfy.sh/<topic>) or 'off'")


def resolve_ntfy(explicit: str | None, *, is_tty: bool,
                 prompt=input) -> str | None:
    """P9-D2: the notify endpoint at install time.

    ``explicit`` (the --ntfy flag) wins: ``off``/empty → disabled
    (``""``), else validated. Without the flag, a TTY prompts
    ``ntfy endpoint? (e.g. https://ntfy.sh/<topic> - Enter = off)``;
    Enter → disabled, non-empty → validated. Non-TTY without the flag →
    ``None`` (existing config value untouched).
    """
    if explicit is not None:
        explicit = explicit.strip()
        if explicit.lower() == "off" or explicit == "":
            return ""
        return validate_endpoint(explicit)
    if not is_tty:
        return None
    answer = (prompt("ntfy endpoint? (e.g. https://ntfy.sh/<topic> "
                     "- Enter = off) ") or "").strip()
    return "" if not answer else validate_endpoint(answer)


def rc_target(home: Path, shell: str | None = None) -> Path:
    """The login-shell rc file for the non-macOS install (spec §7.4).

    ``shell`` defaults to ``$SHELL`` (unset → bash, the rc_file_for
    fallback convention). bash → ``~/.bashrc``, zsh → ``~/.zshrc``;
    any other login shell is refused with the exact fix.
    """
    shell = shell if shell is not None else os.environ.get("SHELL")
    name = (shell or "/bin/bash").rsplit("/", 1)[-1]
    if name == "zsh":
        return Path(home) / ".zshrc"
    if name == "bash":
        return Path(home) / ".bashrc"
    raise InstallError(
        f"login shell {name} is not supported - install zsh "
        "(sudo apt install zsh && sudo chsh -s /bin/zsh) or switch to "
        "bash (sudo chsh -s /bin/bash)")


def check_prerequisites(home: Path,
                        runner=subprocess.run) -> list[str]:
    """Return human-readable missing items; [] means all prerequisites OK.

    Platform-gated (Task 6): macOS keeps the exact existing checks
    (zsh required); non-macOS accepts zsh OR bash, and the python
    message carries the Ubuntu fix hint.
    """
    from . import hosting  # lazy: hosting imports this module (T4 note)
    missing = []
    if sys.version_info < (3, 11):
        msg = f"python >= 3.11 (found {sys.version.split()[0]})"
        if hosting.kind() != "macos":
            msg += (" - on Ubuntu 22.04 install python3.11+ (deadsnakes) "
                    "or use Ubuntu 24.04, then run: "
                    "python3.11 -m cc_continuity.cli install")
        missing.append(msg)
    if shutil.which("tmux") is None:
        missing.append("tmux on PATH")
    if hosting.kind() == "macos":
        if shutil.which("zsh") is None:
            missing.append("zsh on PATH")
    elif shutil.which("zsh") is None and shutil.which("bash") is None:
        missing.append("zsh or bash on PATH")
    if shutil.which("curl") is None:
        missing.append("curl on PATH")
    claude = shutil.which("claude")
    if claude is None:
        missing.append("claude CLI on PATH")
    else:
        try:
            out = runner([claude, "--version"], capture_output=True,
                         text=True, timeout=30)
            v = parse_version(out.stdout or "")
        except (OSError, subprocess.SubprocessError):
            v = None
        if v is None:
            missing.append("claude CLI (cannot parse `claude --version`)")
        elif v < MIN_CLAUDE:
            missing.append(f"claude >= 2.1.209 (found {v[0]}.{v[1]}.{v[2]})")
    return missing


def copy_app(app_root: Path) -> Path:
    """Copy the package into ``app_root`` + write the launcher stub.

    Returns the launcher path (``app_root/bin/cc-continuity``).
    """
    app_root = Path(app_root)
    pkg_src = Path(__file__).resolve().parent
    pkg_dst = app_root / "cc_continuity"
    if pkg_src == pkg_dst.resolve():
        # Bare `cc-continuity install` run from the installed app dir: the
        # source IS the destination - rmtree+copytree would delete the live
        # app (self-destruct). Refuse; install from the dev tree instead.
        raise InstallError(
            "refusing to install from the installed app dir "
            f"({pkg_src}) - run install from the dev tree")
    if pkg_dst.exists():
        shutil.rmtree(pkg_dst)
    shutil.copytree(pkg_src, pkg_dst,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    bin_dir = app_root / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    launcher = bin_dir / "cc-continuity"
    launcher.write_text(LAUNCHER_STUB, encoding="utf-8")
    os.chmod(launcher, 0o755)
    return launcher


def make_symlink(link: Path, target: Path) -> None:
    """Create/refresh the symlink; never clobbers a non-symlink file."""
    link, target = Path(link), Path(target)
    link.parent.mkdir(parents=True, exist_ok=True)
    if link.is_symlink():
        if os.path.realpath(link) != os.path.realpath(target):
            link.unlink()
            link.symlink_to(target)
        return
    if link.exists():
        raise InstallError(
            f"refusing to replace existing non-symlink file: {link}")
    link.symlink_to(target)


# ----------------------------------------------------------------- install


def _carry_over_manifest(manifest: dict, prev: dict, win: int) -> None:
    """Reinstall (F-G7-2): carry the user-original values the previous
    install recorded for the fields THIS merge saw as unchanged.

    ``merge_settings`` only records what the current merge changed, so a
    second install over an already-merged file would record "nothing
    changed" (status_line_changed=False, env_prev = our own values,
    empty allow/dirs lists) and uninstall could no longer restore the
    user's originals - breaking the Gate 7 byte-for-byte criterion.
    A field is carried over only when the new merge saw our own value
    there (i.e. the user did not edit it between installs); a fresh user
    edit always wins over the old manifest.
    """
    if not manifest.get("status_line_changed") and \
            prev.get("status_line_changed"):
        manifest["status_line_changed"] = True
        manifest["previous_status_line"] = prev.get("previous_status_line")
    ours = {"CLAUDE_CODE_MAX_CONTEXT_TOKENS": str(win),
            ENV_OVERRIDE_KEY: ENV_OVERRIDE_VALUE}
    prev_env = prev.get("env_prev") or {}
    env_prev = manifest.get("env_prev") or {}
    for key, our_value in ours.items():
        if env_prev.get(key) == our_value and key in prev_env:
            env_prev[key] = prev_env[key]
    for field in ("allow_added", "dirs_added"):
        old = list(prev.get(field) or [])
        manifest[field] = old + [x for x in (manifest.get(field) or [])
                                 if x not in old]


def install(home: Path, *, window: int | None = None,
            ntfy: str | None = None, runner=subprocess.run) -> dict:
    """Run the full install (PRD §17 steps 1–7 minus doctor/usage text).

    ``home`` is the user's HOME (the CLI passes ``Path.home()``).
    Returns the install manifest (also stored in ``config.json["install"]``).
    Raises ``InstallError`` before any user file is modified when a
    prerequisite is missing or a file is unreadable.

    ``ntfy``: resolved notify endpoint (``resolve_ntfy``) -
    ``None`` leaves the existing value untouched, ``''`` disables.
    """
    home = Path(home)
    missing = check_prerequisites(home, runner=runner)
    if missing:
        raise InstallError("missing prerequisites: " + "; ".join(missing))

    store = home / ".claude-continuity"
    store.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(store, 0o700)  # PRD 19: private store (doctor: store-perms)
    except OSError:
        pass
    app_root = store / "app"
    launcher = copy_app(app_root)
    bin_link = home / ".local" / "bin" / "cc-continuity"
    make_symlink(bin_link, launcher)
    manifest: dict = {
        "version": __version__,
        "installed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "launcher": str(launcher),
    }

    # 1) settings.json (PRD §17.3): backup, then merge-never-replace
    claude_dir = home / ".claude"
    claude_dir.mkdir(exist_ok=True)
    settings_path = claude_dir / "settings.json"
    if settings_path.is_file():
        raw = settings_path.read_bytes()
        try:
            existing = json.loads(raw)
        except ValueError as e:
            raise InstallError(f"invalid JSON in {settings_path}: {e}") from e
        if not isinstance(existing, dict):
            raise InstallError(
                f"settings.json must be a JSON object: {settings_path}")
        bak = settings_path.with_name(f"settings.json.bak-{_ts()}")
        n = 1
        while bak.exists():  # two installs in the same second
            n += 1
            bak = settings_path.with_name(f"settings.json.bak-{_ts()}-{n}")
        shutil.copy2(settings_path, bak)
        manifest["settings_backup"] = str(bak)
        manifest["settings_format"] = detect_format(raw)
        manifest["settings_created"] = False
    else:
        existing, manifest["settings_created"] = {}, True
    win = int(window) if window is not None else 262144
    # settings commands use the ~/.local/bin path (P7-D3); the manifest
    # records the app launcher itself
    merged, sm = merge_settings(existing, launcher=str(bin_link), window=win)
    atomic.atomic_write_text(
        settings_path, dump_settings(merged, manifest.get("settings_format")))
    manifest.update(sm)

    # 2) ~/.claude/CLAUDE.md managed block (PRD §17.4, Appendix A)
    claude_md = claude_dir / "CLAUDE.md"
    created_md = not claude_md.exists()
    prev_text = claude_md.read_text(encoding="utf-8") if claude_md.is_file() \
        else ""
    atomic.atomic_write_text(
        claude_md,
        managed.upsert_block(prev_text, CLAUDE_MD_BEGIN, CLAUDE_MD_END,
                             CLAUDE_MD_CONTENT.rstrip("\n")))
    manifest["claude_md_created"] = created_md

    # 3) user skills (PRD §17.5)
    skills.install_skills(claude_dir / "skills")

    # 4) login-shell rc managed block (PRD §17.6, Appendix D) -
    #    symlink-aware; macOS: .zshrc (existing logic, unchanged);
    #    non-macOS: rc_target (bash/zsh) + rc_file manifest key
    from . import hosting  # lazy: hosting imports this module (T4 note)
    if hosting.kind() == "macos":
        zshrc = home / ".zshrc"
        is_link = zshrc.is_symlink()
        target = zshrc.resolve() if is_link else zshrc
        created_z = not zshrc.exists() and not is_link
        ztext = target.read_text(encoding="utf-8") if target.is_file() else ""
        atomic.atomic_write_text(
            target,
            managed.upsert_block(ztext, ZSHRC_BEGIN, ZSHRC_END,
                                 ZSHRC_CONTENT.rstrip("\n")))
        manifest["zshrc"] = {"symlink": is_link, "resolved": str(target),
                             "created": created_z}
    else:
        rc_link = rc_target(home)
        is_link = rc_link.is_symlink()
        target = rc_link.resolve() if is_link else rc_link
        created_rc = not rc_link.exists() and not is_link
        rtext = target.read_text(encoding="utf-8") if target.is_file() else ""
        atomic.atomic_write_text(
            target,
            managed.upsert_block(rtext, ZSHRC_BEGIN, ZSHRC_END,
                                 ZSHRC_CONTENT.rstrip("\n")))
        manifest["rc_file"] = str(target)
        manifest["platform"] = hosting.kind()
        manifest["rc_created"] = created_rc

    # 5) config.json (PRD §17.2/§15 + P7-D8/D12)
    cfg_path = store / "config.json"
    cfg = dict(config.DEFAULTS)
    if cfg_path.is_file():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg.update(loaded)
        except (ValueError, OSError):
            pass  # corrupt user config: start from defaults; doctor flags it
    if window is not None:
        cfg["window_tokens"] = int(window)
    if ntfy is not None:
        cfg["notify_endpoint"] = ntfy
        cfg["notify_enabled"] = bool(ntfy)
    prev_manifest = cfg.get("install")
    if isinstance(prev_manifest, dict) and prev_manifest:
        _carry_over_manifest(manifest, prev_manifest, win)
    chained = (manifest.get("previous_status_line") or {}).get("command")
    if chained:
        cfg["chained_statusline"] = chained
    cfg["install"] = manifest
    # 8.1b persistence seal (0.3.91): the global config never carries the
    # lane flag, not even the materialized DEFAULTS entry.
    config.drop_global_lane_flag(cfg)
    atomic.atomic_write_json(cfg_path, cfg)
    return manifest


# ------------------------------------------------------------- dry-run plan


def plan_install(home: Path, *, window: int | None = None,
                 ntfy: str | None = None,
                 runner=subprocess.run) -> list[str]:
    """Render the managed-change plan without writing anything (issue #41).

    Walks ``install`` step for step - same prerequisite checks, same
    abort conditions (each raises ``InstallError`` with the exact message
    a real run would die on), but read-only throughout. Returns one line
    per managed target: ``<path>  <status>: <detail>`` with indented
    ``+`` bullets for what a merge would add. The CLI owns the banner.
    """
    home = Path(home)
    missing = check_prerequisites(home, runner=runner)
    if missing:
        raise InstallError("missing prerequisites: " + "; ".join(missing))

    lines: list[str] = []
    store = home / ".claude-continuity"

    # app copy + launcher stub (same self-destruct guard as copy_app)
    pkg_src = Path(__file__).resolve().parent
    pkg_dst = store / "app" / "cc_continuity"
    if pkg_src == pkg_dst.resolve():
        raise InstallError(
            "refusing to install from the installed app dir "
            f"({pkg_src}) - run install from the dev tree")
    lines.append(f"{pkg_dst}  replace: package copy of {pkg_src} "
                 "(replaced on every install)")
    lines.append(f"{store / 'app' / 'bin' / 'cc-continuity'}  write: "
                 "launcher stub, mode 0755")

    # ~/.local/bin symlink (same refuse rule as make_symlink)
    bin_link = home / ".local" / "bin" / "cc-continuity"
    launcher = store / "app" / "bin" / "cc-continuity"
    if bin_link.is_symlink():
        if os.path.realpath(bin_link) == os.path.realpath(launcher):
            lines.append(f"{bin_link}  unchanged: already -> {launcher}")
        else:
            lines.append(f"{bin_link}  replace: symlink retargeted -> "
                         f"{launcher}")
    elif bin_link.exists():
        raise InstallError(
            f"refusing to replace existing non-symlink file: {bin_link}")
    else:
        lines.append(f"{bin_link}  create: symlink -> {launcher}")

    # settings.json (merge-never-replace diffed against the current file)
    claude_dir = home / ".claude"
    settings_path = claude_dir / "settings.json"
    win = int(window) if window is not None else 262144
    sm: dict | None = None
    if settings_path.is_file():
        raw = settings_path.read_bytes()
        try:
            existing = json.loads(raw)
        except ValueError as e:
            raise InstallError(f"invalid JSON in {settings_path}: {e}") from e
        if not isinstance(existing, dict):
            raise InstallError(
                f"settings.json must be a JSON object: {settings_path}")
        merged, sm = merge_settings(existing, launcher=str(bin_link),
                                    window=win)
        if merged == existing:
            lines.append(f"{settings_path}  unchanged: our entries already "
                         "in place")
        else:
            lines.append(f"{settings_path}  update: merge-never-replace "
                         "(backup settings.json.bak-<timestamp> first)")
            n_ev = sum(1 for ev in HOOK_EVENTS
                       if [e for e in (existing.get("hooks") or {})
                           .get(ev, []) if isinstance(e, dict) and is_ours(e)]
                       != [our_hook_entry(ev, str(bin_link))])
            if n_ev:
                lines.append(f"  + hooks: {n_ev} event(s) -> "
                             f"'{bin_link} hook <event>'")
            if sm["status_line_changed"]:
                prev = (sm.get("previous_status_line") or {}).get("command")
                lines.append(f"  + statusLine: chain user command {prev}")
            env_vals = {ENV_KEYS[0]: str(win),
                        ENV_OVERRIDE_KEY: ENV_OVERRIDE_VALUE}
            added = [f"{k}={env_vals[k]}" for k, old in sm["env_prev"].items()
                     if old is None]
            if added:
                lines.append("  + env: " + ", ".join(added))
            if sm["allow_added"]:
                lines.append("  + permissions.allow: "
                             + ", ".join(sm["allow_added"]))
            if sm["dirs_added"]:
                lines.append("  + permissions.additionalDirectories: "
                             + ", ".join(sm["dirs_added"]))
    else:
        lines.append(f"{settings_path}  create: new file (hooks, statusLine, "
                     "env, permissions)")

    # ~/.claude/CLAUDE.md managed block
    claude_md = claude_dir / "CLAUDE.md"
    if claude_md.is_file():
        prev_md = claude_md.read_text(encoding="utf-8")
        new_md = managed.upsert_block(
            prev_md, CLAUDE_MD_BEGIN, CLAUDE_MD_END,
            CLAUDE_MD_CONTENT.rstrip("\n"))
        status = "update" if new_md != prev_md else "unchanged"
        lines.append(f"{claude_md}  {status}: managed continuity block")
    else:
        lines.append(f"{claude_md}  create: managed continuity block")

    # user skills
    skills_dir = claude_dir / "skills"
    stale = [f for f in skills.skill_files(skills_dir)
             if not f.is_file()
             or f.read_text(encoding="utf-8") != skills.skill_text(
                 f.parent.name)]
    total = len(skills.skill_names())
    if stale:
        lines.append(f"{skills_dir}  update: write {len(stale)} of {total} "
                     "SKILL.md files")
    else:
        lines.append(f"{skills_dir}  unchanged: all {total} SKILL.md files "
                     "current")

    # login-shell rc managed block (symlink-aware, same target as install)
    from . import hosting  # lazy: hosting imports this module (T4 note)
    if hosting.kind() == "macos":
        zshrc = home / ".zshrc"
        is_link = zshrc.is_symlink()
        rc_path = zshrc.resolve() if is_link else zshrc
    else:
        rc_link = rc_target(home)  # unsupported login shell: same abort
        is_link = rc_link.is_symlink()
        rc_path = rc_link.resolve() if is_link else rc_link
    if rc_path.is_file():
        rtext = rc_path.read_text(encoding="utf-8")
        new_rc = managed.upsert_block(rtext, ZSHRC_BEGIN, ZSHRC_END,
                                      ZSHRC_CONTENT.rstrip("\n"))
        status = "update" if new_rc != rtext else "unchanged"
        lines.append(f"{rc_path}  {status}: managed launcher block"
                     + (" (symlink-aware)" if is_link else ""))
    else:
        lines.append(f"{rc_path}  create: managed launcher block"
                     + (" (via symlink)" if is_link else ""))

    # config.json (user-visible keys only; the installer manifest is
    # restamped by any real run and is not reported as a user change)
    cfg_path = store / "config.json"
    cfg: dict = {}
    if cfg_path.is_file():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg = loaded
        except (ValueError, OSError):
            pass  # corrupt config: install tolerates, doctor flags
    diffs: list[str] = []
    if window is not None and cfg.get("window_tokens") != win:
        diffs.append(f"window_tokens={win}")
    if ntfy is not None:
        if cfg.get("notify_endpoint") != ntfy:
            diffs.append(f"notify_endpoint={ntfy or '(off)'}")
        if cfg.get("notify_enabled") != bool(ntfy):
            diffs.append(f"notify_enabled={bool(ntfy)}")
    chained = ((sm or {}).get("previous_status_line") or {}).get("command")
    if chained and cfg.get("chained_statusline") != chained:
        diffs.append(f"chained_statusline={chained}")
    if not cfg_path.is_file():
        lines.append(f"{cfg_path}  create: defaults"
                     + (", " + ", ".join(diffs) if diffs else ""))
    elif diffs:
        lines.append(f"{cfg_path}  update: " + ", ".join(diffs))
    else:
        lines.append(f"{cfg_path}  unchanged: user keys current "
                     "(installer manifest restamped)")
    return lines


# ------------------------------------------- generic-hook migration (issue #7)

# The three user-level generic curls (spec B6) are matched by signature,
# replaced IN PLACE (never reordered), and the file is backed up once with
# install()'s timestamped pattern. NOT wired into install() - a one-time,
# user-approved migration owned by its own entry point.
_GENERIC_SIGNATURES: tuple[tuple[str, str], ...] = (
    ("Claude is waiting for your approval", "notification"),
    ("Claude is waiting for you", "notification"),
    ("Claude is done", "stop"),
)


def migrate_generic_hooks(home: Path, *,
                          now: str | None = None) -> dict:
    """Rewrite the three generic ntfy curl hook commands to the
    ``cc-continuity notify`` CLI (spec G6/B6). One timestamped backup
    (skipped entirely when nothing changes - idempotent second run returns
    ``replaced == 0`` and no backup). Unknown hooks and everything else
    (order, other keys) are untouched. Returns
    ``{"backed_up": str | None, "replaced": int}``."""
    settings_path = Path(home) / ".claude" / "settings.json"
    result = {"backed_up": None, "replaced": 0}
    if not settings_path.is_file():
        return result
    data = json.loads(settings_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise InstallError(
            f"settings.json must be a JSON object: {settings_path}")
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return result
    # Same canonical path install() symlinks (P7-D3); derived from home so
    # no personal path ever enters the public source.
    base = Path(home) / ".local" / "bin" / "cc-continuity"
    for event_entries in hooks.values():
        if not isinstance(event_entries, list):
            continue
        for group in event_entries:
            if not isinstance(group, dict):
                continue
            inner = group.get("hooks")
            if not isinstance(inner, list):
                continue
            for entry in inner:
                if not isinstance(entry, dict):
                    continue
                command = entry.get("command")
                if not isinstance(command, str):
                    continue
                for signature, event in _GENERIC_SIGNATURES:
                    replacement = f"{base} notify {event}"
                    if signature in command and \
                            command != replacement:
                        entry["command"] = replacement
                        result["replaced"] += 1
                        break
    if result["replaced"] == 0:
        return result
    bak = settings_path.with_name(
        f"settings.json.bak-{now or _ts()}")
    n = 1
    while bak.exists():  # two migrations in the same second
        n += 1
        bak = settings_path.with_name(f"settings.json.bak-{_ts()}-{n}")
    shutil.copy2(settings_path, bak)
    result["backed_up"] = str(bak)
    settings_path.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8")
    return result


# -------------------------------------------------------------- uninstall


def uninstall(home: Path, *, purge: bool = False) -> None:
    """Inverse of ``install`` (PRD §17). Manifest-driven when the manifest
    exists; otherwise falls back to removing only identifiable entries
    (substring ``cc-continuity`` / marker blocks).

    Order: settings.json → CLAUDE.md → zshrc → skills → symlink → app →
    config.json → (optional) purge. ``projects/`` and ``logs/`` survive
    unless ``purge``. Raises ``UninstallError`` before modifying anything
    when state is unreadable.
    """
    home = Path(home)
    store = home / ".claude-continuity"
    cfg_path = store / "config.json"
    cfg: dict = {}
    if cfg_path.is_file():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
        except (ValueError, OSError) as e:
            raise UninstallError(f"unreadable {cfg_path}: {e}") from e
        if not isinstance(loaded, dict):
            raise UninstallError(f"config.json must be a JSON object: {cfg_path}")
        cfg = loaded
    manifest = cfg.get("install") or {}

    # 1) settings.json
    settings_path = home / ".claude" / "settings.json"
    if settings_path.is_file():
        raw = settings_path.read_bytes()
        try:
            existing = json.loads(raw)
        except ValueError as e:
            raise UninstallError(
                f"invalid JSON in {settings_path}: {e}") from e
        if not isinstance(existing, dict):
            raise UninstallError(
                f"settings.json must be a JSON object: {settings_path}")
        new = unmerge_settings(existing, manifest)
        if manifest.get("settings_created") and not new:
            # the installer created this file and the unmerge emptied it:
            # remove it instead of leaving a bare "{}" behind
            settings_path.unlink()
        else:
            atomic.atomic_write_text(
                settings_path,
                dump_settings(new, manifest.get("settings_format")
                              or detect_format(raw)))

    # 2) ~/.claude/CLAUDE.md
    claude_md = home / ".claude" / "CLAUDE.md"
    if claude_md.is_file():
        new_text = managed.remove_block(
            claude_md.read_text(encoding="utf-8"),
            CLAUDE_MD_BEGIN, CLAUDE_MD_END)
        if manifest.get("claude_md_created") and not new_text.strip():
            claude_md.unlink()
        else:
            atomic.atomic_write_text(claude_md, new_text)

    # 3) login-shell rc (resolved target; a file the installer CREATED is
    #    removed when the block leaves it empty)
    from . import hosting  # lazy: hosting imports this module (T4 note)
    if hosting.kind() == "macos":
        zinfo = manifest.get("zshrc") or {}
        zshrc = home / ".zshrc"
        if zinfo.get("resolved"):
            target = Path(zinfo["resolved"])
        else:
            target = zshrc.resolve() if zshrc.is_symlink() else zshrc
        if not target.is_file():  # stale manifest path -> current resolution
            target = zshrc.resolve() if zshrc.is_symlink() else zshrc
        if target.is_file():
            new_text = managed.remove_block(
                target.read_text(encoding="utf-8"), ZSHRC_BEGIN, ZSHRC_END)
            if zinfo.get("created") and not new_text.strip():
                target.unlink()
                if zshrc.is_symlink():
                    zshrc.unlink()
            else:
                atomic.atomic_write_text(target, new_text)
    else:
        # manifest["rc_file"] (the resolved target) wins; rc_target is
        # only consulted when the manifest has no record (and would
        # raise for a login shell changed to an unsupported one since)
        rc_link: Path | None = None
        rinfo = manifest.get("rc_file")
        if rinfo:
            target = Path(rinfo)
        else:  # no manifest (or pre-rc_file install): current resolution
            rc_link = rc_target(home)
            target = rc_link.resolve() if rc_link.is_symlink() else rc_link
        if not target.is_file():  # stale manifest path -> current resolution
            if rc_link is None:
                rc_link = rc_target(home)
            target = rc_link.resolve() if rc_link.is_symlink() else rc_link
        if target.is_file():
            new_text = managed.remove_block(
                target.read_text(encoding="utf-8"), ZSHRC_BEGIN, ZSHRC_END)
            if manifest.get("rc_created") and not new_text.strip():
                target.unlink()
                if rc_link is not None and rc_link.is_symlink():
                    rc_link.unlink()
            else:
                atomic.atomic_write_text(target, new_text)

    # 4) skills
    skills.uninstall_skills(home / ".claude" / "skills")

    # 5) ~/.local/bin symlink - only when it points into our app/
    #    (realpath on BOTH sides: a symlinked component in the home path,
    #     e.g. macOS /tmp -> /private/tmp, would otherwise mismatch - F-G7-1)
    link = home / ".local" / "bin" / "cc-continuity"
    if link.is_symlink() and os.path.realpath(link).startswith(
            os.path.realpath(str(store / "app")) + os.sep):
        link.unlink()

    # 6) app copy
    app = store / "app"
    if app.is_dir():
        shutil.rmtree(app)

    # 7) config.json: drop installer keys (keep user keys); the lane flag
    # is never a global key either way (8.1b persistence seal, 0.3.91).
    cfg.pop("install", None)
    cfg.pop("chained_statusline", None)
    config.drop_global_lane_flag(cfg)
    if cfg_path.is_file():
        if cfg:
            atomic.atomic_write_json(cfg_path, cfg)
        else:
            cfg_path.unlink()

    # 8) optional purge
    if purge and store.exists():
        shutil.rmtree(store)
