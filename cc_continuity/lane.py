"""Lane capsules (lane-isolation spec Design 1-13, round-14-ek-11 canon).

A lane is one article capsule: a local git clone of the article repo with a
DIRECTORY-default-deny sparse-checkout (the article-1 read seal, K2/C82/C87)
plus a data root that receives every article-state write (Design 9) and its
own work repo (Design 10). The clone never holds article notes; the data
root never holds code.

Everything here is opt-in. Each CLI entry passes the ``lanes_enabled`` gate
(Design 8.2): with the flag OFF every ``lane`` subcommand prints the single
refusal line and nothing else happens - the binaries stay byte-identical to
the pre-lane build. The hook path (added later) additionally requires the
dir-is-lane test below (Design 8.3, one stat call).

Slices: this module lands ``lane add`` core + ``lane list``; settings and
routing artifacts, env freeze, suspend/resume, sync, hooks and the targeted
needs-auth purge follow as separate commits per the build plan.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import atomic, config, paths, project


class LaneError(Exception):
    """User-facing lane failure: the CLI prints the message, exits 1."""


#: Design 8.2 Gate 1 - the single refusal line (spec text, byte-exact).
DISABLED_MSG = ("lane mode is disabled; set lanes_enabled=true in "
                ".claude/continuity.json")

#: Design 1 (round-14-ek-7 C95): the listing `lane add` creates in the data
#: root; `work/` is additionally git-init-ed per Design 10.
DATA_ROOT_DIRS = ("artifacts", "automem", "transcripts", "env", "backups",
                  "notes", "local_mem", "work")

#: Design 2 (round-14-ek-5 C87 whole set, measured clean on git 2.56.1,
#: appendix R23): directory-default-deny - `memory/` and `docs/local_mem/`
#: are excluded as DIRECTORIES and only the 4 ARAC BILGISI files are
#: re-included by name, so notes the main chain commits LATER are excluded
#: automatically (C81/C82; `docs/weekly-reports/` per the approved C93
#: classification). Byte-identical to the pilot A/B clone (P1-P9 PASS).
SPARSE_PATTERN = [
    "/*",
    "!/memory/*",
    "/memory/llm-test-mandatory.md",
    "/memory/paperforge-pipeline-runger.md",
    "/memory/paperforge-red-blocks-mandatory.md",
    "/memory/user-info.md",
    "!/docs/local_mem/",
    "!/experiments/",
    "!/output/",
    "!/graphify-out/",
    "!/paper.*",
    "!/docs/asama3-*",
    "!/docs/weekly-reports/",
]

#: meta.json records both lists so `lane sync` re-applies the same set (C87).
SPARSE_ALLOWLIST = [
    "memory/llm-test-mandatory.md",
    "memory/paperforge-pipeline-runger.md",
    "memory/paperforge-red-blocks-mandatory.md",
    "memory/user-info.md",
]
SPARSE_DENYLIST = [
    "memory/* (except allowlist)",
    "docs/local_mem/",
    "experiments/",
    "output/",
    "graphify-out/",
    "paper.*",
    "docs/asama3-*",
    "docs/weekly-reports/",
]

#: Design 2: lane artifacts stay git-invisible so the clone's porcelain
#: stays stable (C71/C75). The pilot's extra `venv` line belonged to the
#: retired venv-symlink plan (C59) and is NOT re-created.
_EXCLUDE_LINES = (".claude/", "CLAUDE.local.md")

#: Design 1 (round-14 revision of C35): ≤ 22 chars (the `connector-` prefix
#: is 10 and claude-mem truncates at 32, C67); ENDS IN A LETTER, never a
#: digit (a trailing `-NN` parses as a session number, C65/C68).
_MAX_SLUG = 22
_SLUG_RE = re.compile(r"[a-z]|[a-z][a-z0-9-]*[a-z]")


# ------------------------------------------------------------------ paths


def lanes_clone_root() -> Path:
    """``~/.cc-lanes`` (CC_CONTINUITY_LANES_ROOT overrides; the data-root
    side lives under paths.continuity_home() and honors CC_CONTINUITY_HOME)."""
    override = os.environ.get("CC_CONTINUITY_LANES_ROOT")
    if override:
        return Path(override).expanduser().resolve()
    return Path.home() / ".cc-lanes"


def clone_dir(repo: str, slug: str) -> Path:
    """``~/.cc-lanes/<repo>/<repo>-<slug>`` - SINGLE hyphen (C65/C66: the
    claude-mem bucket takes this directory name verbatim, so HUD, the cc-
    continuity slug and the claude-mem bucket are the SAME string)."""
    return lanes_clone_root() / repo / f"{repo}-{slug}"


def lane_data_root(repo: str, slug: str) -> Path:
    """``~/.claude-continuity/lanes/<repo>/<slug>/`` (Design 1)."""
    return paths.continuity_home() / "lanes" / repo / slug


def validate_slug(slug: str) -> str:
    if (not isinstance(slug, str) or len(slug) > _MAX_SLUG
            or _SLUG_RE.fullmatch(slug) is None):
        raise LaneError(
            f"invalid lane slug {slug!r}: lowercase [a-z0-9-], at most "
            f"{_MAX_SLUG} chars, must start AND end with a letter "
            f"(a trailing '-NN' reads as a session number; retries take "
            f"the form '<slug>-retry-<letter>')")
    return slug


def lane_meta(cwd: str | Path) -> dict | None:
    """Dir-is-lane test (Design 8.3): a directory counts as a lane ONLY if
    it is a clone under ``~/.cc-lanes/<repo>/`` AND its data root carries a
    ``meta.json``. One stat on the cheap side first - no network, no git
    call; the main checkout included, every non-lane dir returns None and
    hooks behave EXACTLY as today."""
    p = Path(cwd).expanduser()
    try:
        p = p.resolve()
    except OSError:
        return None
    try:
        rel = p.relative_to(lanes_clone_root())
    except ValueError:
        return None
    if len(rel.parts) < 2:
        return None
    repo, clone_name = rel.parts[0], rel.parts[1]
    if not clone_name.startswith(f"{repo}-"):
        return None
    slug = clone_name[len(repo) + 1:]
    meta = _read_meta(lane_data_root(repo, slug) / "meta.json")
    return meta


def _read_meta(path: Path) -> dict | None:
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return meta if isinstance(meta, dict) else None


# ------------------------------------------------------------------- add


def _git(runner, *args: str, cwd: str | Path) -> str:
    r = runner(["git", *args], cwd=str(cwd), capture_output=True, text=True)
    if getattr(r, "returncode", 0) != 0:
        detail = (getattr(r, "stderr", "") or getattr(r, "stdout", "") or "").strip()
        raise LaneError(f"git {' '.join(args)} failed (cwd={cwd}): {detail}")
    return (getattr(r, "stdout", "") or "").strip()


def lane_add(cwd: str | Path, slug: str, base: str | None = None, *,
             runner=subprocess.run) -> dict:
    """`lane add` core (Design 1/2/5.1/10): slug guard -> ``git clone
    --local --no-checkout`` -> sparse-checkout default-deny -> ``checkout -b
    lane/<slug> <base-sha>`` -> data root dirs + ``work/`` git init ->
    meta.json. A failed add never leaves a half-made capsule behind (only
    THIS call's directories are removed). The settings/routing artifacts
    (Design 3/9/13) and the env freeze (Design 5.2) attach in follow-up
    commits.

    ``base`` defaults to HEAD of the source repo; the clone is pinned to the
    recorded sha (Design 5.1 - NO auto-sync)."""
    slug = validate_slug(slug)
    root = project.resolve_root(cwd)
    repo = Path(root).name
    cl = clone_dir(repo, slug)
    dr = lane_data_root(repo, slug)
    # "no reuse across attempts" (C35): never touch an existing capsule or a
    # half-known data root - the operator mints a retry name.
    if cl.exists() or dr.exists():
        raise LaneError(
            f"lane '{slug}' already exists (clone {cl}, data root {dr}); "
            f"slugs are never reused across attempts - mint a fresh name "
            f"such as '{slug}-retry-<letter>'")
    if base is None:
        base = _git(runner, "rev-parse", "HEAD", cwd=root)
    base = base.strip()
    if re.fullmatch(r"[0-9a-f]{7,40}", base) is None:
        raise LaneError(f"base sha {base!r} is not a hex commit id")

    made_clone = made_dr = False
    try:
        cl.parent.mkdir(parents=True, exist_ok=True)
        r = runner(["git", "clone", "--local", "--no-checkout", str(root),
                    str(cl)], capture_output=True, text=True)
        if getattr(r, "returncode", 0) != 0:
            detail = (getattr(r, "stderr", "") or getattr(r, "stdout", "") or "").strip()
            raise LaneError(f"git clone --local failed: {detail}")
        made_clone = True
        # non-cone include-semantics + skip-worktree per C78/C79
        _git(runner, "sparse-checkout", "set", "--no-cone", *SPARSE_PATTERN,
             cwd=cl)
        _git(runner, "checkout", "-b", f"lane/{slug}", base, cwd=cl)
        _append_exclude(cl)
        dr.mkdir(parents=True, exist_ok=True)
        made_dr = True
        for d in DATA_ROOT_DIRS:
            (dr / d).mkdir(parents=True, exist_ok=True)
        # Design 10: the article's own text/code/data/notes version in their
        # own repo (CLAUDE.local.md routes every work git command to -C it).
        _git(runner, "-c", "init.defaultBranch=main", "init", str(dr / "work"),
             cwd=dr)
        meta = {
            "slug": slug,
            "repo": repo,
            "clone_path": str(cl),
            "data_root": str(dr),
            "cc_project_key": project.project_key_for_root(cl),
            "base_sha": base,
            "branch": f"lane/{slug}",
            "created_utc": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            "sparse_pattern": list(SPARSE_PATTERN),
            "sparse_allowlist": list(SPARSE_ALLOWLIST),
            "sparse_denylist": list(SPARSE_DENYLIST),
            "session_id": None,
            "settings": "<clone>/.claude/settings.local.json",
            "lane_add": "cc-continuity lane add (Design 1/2/5.1/10)",
            "syncs": [],
        }
        atomic.atomic_write_json(dr / "meta.json", meta)
        return meta
    except BaseException:
        # never leave a half-made capsule behind - but ONLY this call's dirs;
        # pre-existing user data was refused above, never reached here.
        if made_clone:
            shutil.rmtree(cl, ignore_errors=True)
        if made_dr:
            shutil.rmtree(dr, ignore_errors=True)
        raise


def _append_exclude(clone: Path) -> None:
    """Design 2: append the lane artifact lines to the CLONE's own
    ``.git/info/exclude`` (the shared ~/.gitignore is never touched)."""
    p = clone / ".git" / "info" / "exclude"
    p.parent.mkdir(parents=True, exist_ok=True)
    have = p.read_text(encoding="utf-8").splitlines() if p.is_file() else []
    add = [line for line in _EXCLUDE_LINES if line not in have]
    if add:
        with p.open("a", encoding="utf-8") as f:
            for line in add:
                f.write(line + "\n")


# ------------------------------------------------------------------- cli


def cmd_lane(args) -> int:
    """Entry for `cc-continuity lane ...` (Design 8.2 gate first)."""
    try:
        cfg = config.load_config(cwd=Path.cwd())
    except config.ConfigError as exc:
        print(f"lane: {exc}", file=sys.stderr)
        return 2
    if not config.lanes_enabled(cfg):
        print(DISABLED_MSG)
        return 1
    action = getattr(args, "lane_action", None)
    try:
        if action == "add":
            meta = lane_add(Path.cwd(), args.slug, base=args.base)
        elif action == "list":
            return _cmd_list(cfg)
        else:
            print("lane: expected 'add' or 'list'", file=sys.stderr)
            return 2
    except LaneError as exc:
        print(f"lane: {exc}", file=sys.stderr)
        return 1
    print(f"lane '{meta['slug']}' created at {meta['clone_path']} "
          f"(base {meta['base_sha'][:8]}, data root {meta['data_root']})")
    return 0


def _cmd_list(cfg) -> int:
    """`lane list`: the EFFECTIVE flag value + its layer (Design 8.5
    VISIBILITY), then one row per lane whose meta.json exists (dir-is-lane)."""
    _, layer = config.lanes_status(cfg, cwd=Path.cwd())
    print(f"lanes_enabled: true (layer: {layer})")
    repo = Path(project.resolve_root(Path.cwd())).name
    base = paths.continuity_home() / "lanes" / repo
    rows = []
    if base.is_dir():
        for child in sorted(base.iterdir()):
            meta = _read_meta(child / "meta.json")
            if meta is not None:
                rows.append(meta)
    if not rows:
        print(f"no lanes for {repo}")
        return 0
    for m in rows:
        print(f"{str(m.get('slug', '?')):<22s} base={str(m.get('base_sha', ''))[:8]} "
              f"branch={m.get('branch', '?')} "
              f"session={m.get('session_id') or '-'} "
              f"created={m.get('created_utc', '?')}")
    return 0
