"""Lane capsules (lane-isolation spec Design 1-13, round-14-ek-11 canon).

A lane is one workstream capsule: a local git clone of the source repo with
a DIRECTORY-default-deny sparse-checkout (the read seal, K2/C82/C87) plus a
data root that receives every task-state write (Design 9) and its own work
repo (Design 10). The clone never holds task notes; the data root never
holds code.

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

#: Design 2 (C87 whole set; 0.3.96 public-trace purge): the sealed path set
#: is PROJECT knowledge, not shipped code. Directory-default-deny: deny
#: entries are excluded as DIRECTORIES (the memory entry keeps its
#: except-allowlist form) and only the named keep files are re-included, so
#: notes the main chain commits LATER are excluded automatically (C81/C82).
#: The source repo's project flag may REPLACE any dimension via
#: ``lane_seal_deny`` / ``lane_seal_keep`` / ``lane_bash_allow`` /
#: ``lane_skill_off``; the shipped default below is deliberately generic and
#: must stay free of any private project's layout or toolchain.
_DEFAULT_SEAL_DENY = [
    "memory/* (except allowlist)",
    "docs/local_mem/",
    "notes/",
    "drafts/",
    "data/",
    "output/",
    "results/",
    "reports/",
]
_DEFAULT_SEAL_KEEP: list[str] = []
_DEFAULT_BASH_ALLOW: list[str] = []
_DEFAULT_SKILL_OFF: list[str] = []


def _str_list(value) -> list[str] | None:
    """Fail-closed typed reader: a list of non-empty strings, else None."""
    if isinstance(value, list) and all(isinstance(v, str) and v
                                       for v in value):
        return list(value)
    return None


def _lane_seal(root: str | Path) -> dict:
    """Effective seal of a source repo (0.3.96): each project-flag key
    replaces exactly its own dimension, anything missing or malformed keeps
    the generic shipped default."""
    flag = _read_meta(Path(root) / ".claude" / "continuity.json") or {}

    def pick(key: str, default: list[str]) -> list[str]:
        got = _str_list(flag.get(key))
        return got if got is not None else list(default)

    return {"deny": pick("lane_seal_deny", _DEFAULT_SEAL_DENY),
            "keep": pick("lane_seal_keep", _DEFAULT_SEAL_KEEP),
            "bash_allow": pick("lane_bash_allow", _DEFAULT_BASH_ALLOW),
            "skill_off": pick("lane_skill_off", _DEFAULT_SKILL_OFF)}


def _build_sparse_pattern(deny: list[str], keep: list[str]) -> list[str]:
    """git sparse-checkout (no-cone) pattern for a seal (C87 form): the
    whole tree is denied, deny entries come back as excluded directories
    (the memory entry keeps its glob), keep entries return as files."""
    pattern = ["/*"]
    for d in deny:
        pattern.append("!/" + d.split(" ")[0])
    for k in keep:
        pattern.append("/" + k)
    return pattern

#: Design 2: lane artifacts stay git-invisible so the clone's porcelain
#: stays stable (C71/C75). The pilot's extra `venv` line belonged to the
#: retired venv-symlink plan (C59) and is NOT re-created.
_EXCLUDE_LINES = (".claude/", "CLAUDE.local.md")

#: Design 1 (round-14 revision of C35): ≤ 22 chars (the `<repo>-` prefix
#: plus a long repo name can still hit claude-mem's 32-char truncation,
#: C67); ENDS IN A LETTER, never a digit (a trailing `-NN` parses as a
#: session number, C65/C68).
_MAX_SLUG = 22
_SLUG_RE = re.compile(r"[a-z]|[a-z][a-z0-9-]*[a-z]")

# ---- Design 3 lane settings = PERMANENT FILE (the P1-P9 pilot template) --
# The six claude-mem SEARCH tools are denied until the PreToolUse hook ships
# (item 12b/K9); work_state_read/write stay allowed (item 12, C12). The pip
# denies per C43. `cat`/`cp`/`mv`/`ln -s` are OUT of the allow set (round-
# 14-ek-7 C96): any use surfaces as a permission prompt = VISIBLE GATE.
_CLAUDE_MEM_SEARCH_DENY = [
    "mcp__plugin_claude-mem_mcp-search__search",
    "mcp__plugin_claude-mem_mcp-search__timeline",
    "mcp__plugin_claude-mem_mcp-search__get_observations",
    "mcp__plugin_claude-mem_mcp-search__get_tool_uses",
    "mcp__plugin_claude-mem_mcp-search__dumb_search",
    "mcp__plugin_claude-mem_mcp-search__important_workflow",
]
_PIP_DENY = [
    "Bash(pip *)", "Bash(pip3 *)", "Bash(python3 -m pip *)",
    "Bash(./venv/bin/python -m pip *)",
]
_MCP_ALLOW = [
    "mcp__cloudcli-browser__browser_*",
    "mcp__plugin_claude-mem_mcp-search__work_state_read",
    "mcp__plugin_claude-mem_mcp-search__work_state_write",
    "mcp__tavily__tavily_*",
]
_EDIT_ALLOWED_DIRS = ("artifacts", "automem", "notes", "local_mem", "work")

#: Design 9/G3 + round-14-ek-11 routing note, byte-identical to the pilot
#: lane-a CLAUDE.local.md (the ek-11-corrected form: session dump as a
#: plain-file instruction, NO skills directory EVER created - any
#: directory-form skills entry marks the mcp-needs-auth cache, C102/C104).
_LOCAL_MD = """# Lane capsule routing (lane {slug}, base-sha {base8})
- This clone is READ-ONLY for tracked files. All workstream writing goes to the data root {dr}/:
  - task notes and STATE-*/HANDOFF-* files -> {dr}/notes/ (NEVER memory/ or docs/local_mem/ here)
  - session dump (lane-save): whenever a session summary/dump is asked for (the former compact-save skill), write the FULL session dump as a new markdown file {dr}/local_mem/{{TIMESTAMP}}.md (YYYYMMDD-HHMMSS naming) BEFORE the context is trimmed; this lane has NO skills directory - this routing line is the only mechanism (round 14-ek-11); NEVER write docs/local_mem/ here
  - task text + experiment code + data -> {dr}/work/ (its own git repo); EVERY git command for that repo must carry `-C {dr}/work`
- Pipeline runs must pass `--output-dir {dr}/artifacts`.
- The Qdrant corpus is a SHARED tool: never run `index_corpus*` (corpus indexing) from inside the lane - corpus writes belong to the main chain.
- Do not read sealed paths from git history with `git show` / `git log -p` (parent-project state lives there; reading it is out of scope).
"""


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
    # reviewer (cp-312 fix 3): a live claude squatting the capsule paths is
    # shared state - refuse before anything is created.
    hits = live_claude_pids([cl, dr], runner=runner)
    if hits:
        raise LaneError(
            f"lane '{slug}': live claude process(es) "
            f"{', '.join(str(p) for p in hits)} are inside the capsule - "
            "close them first (two sessions on one capsule share one "
            "transcript)")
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
        # non-cone include-semantics + skip-worktree per C78/C79; the seal
        # is project knowledge (0.3.96): flag replaces, default is generic
        seal = _lane_seal(root)
        pattern = _build_sparse_pattern(seal["deny"], seal["keep"])
        _git(runner, "sparse-checkout", "set", "--no-cone", *pattern,
             cwd=cl)
        _git(runner, "checkout", "-b", f"lane/{slug}", base, cwd=cl)
        _append_exclude(cl)
        dr.mkdir(parents=True, exist_ok=True)
        made_dr = True
        for d in DATA_ROOT_DIRS:
            (dr / d).mkdir(parents=True, exist_ok=True)
        # Design 10: the workstream's own text/code/data/notes version in
        # their own repo (CLAUDE.local.md routes every work git command to
        # -C it).
        _git(runner, "-c", "init.defaultBranch=main", "init", str(dr / "work"),
             cwd=dr)
        # Design 3/9/13 artifacts + the project-scoped flag file (8.1b)
        _write_lane_settings(repo, root, cl, dr, slug, seal)
        _write_lane_local_md(cl, dr, slug, base)
        _write_clone_flag(cl)
        meta = {
            "slug": slug,
            "repo": repo,
            "source_repo": str(root),
            "clone_path": str(cl),
            "data_root": str(dr),
            "cc_project_key": project.project_key_for_root(cl),
            "base_sha": base,
            "branch": f"lane/{slug}",
            "created_utc": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            "sparse_pattern": list(pattern),
            "sparse_allowlist": list(seal["keep"]),
            "sparse_denylist": list(seal["deny"]),
            "session_id": None,
            "settings": "<clone>/.claude/settings.local.json",
            "lane_add": "cc-continuity lane add (Design 1/2/3/5.1/9/10/13)",
            "syncs": [],
        }
        atomic.atomic_write_json(dr / "meta.json", meta)
        # item 13b TWO-WAY: every existing lane gains the new lane's Read
        # denies now (the new lane already carries theirs).
        _update_sibling_settings(repo, slug)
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


# ------------------------------------------- settings / routing artifacts


def _iter_lane_metas(repo: str) -> list[dict]:
    """Every meta.json under the data-root tree of one repo (sorted)."""
    base = paths.continuity_home() / "lanes" / repo
    metas = []
    if base.is_dir():
        for child in sorted(base.iterdir()):
            meta = _read_meta(child / "meta.json")
            if meta is not None:
                metas.append(meta)
    return metas


def _cc_projects_name(abs_root: Path) -> str:
    """The CC transcripts dir name for a root (``/a/b`` -> ``-a-b``; a
    dotted segment keeps a dash too, never the dot). Measured on the pinned
    2.1.209: CC itself writes the capsule's transcripts into the double-dash
    form (``...--cc-lanes-...``) - CC maps BOTH '/' and '.' to '-'. The dot
    used to be dropped here, so every canonical lookup (suspend copy, resume
    ladder, SessionEnd fallback) read a PHANTOM single-dash dir that only
    our own copies ever filled (cp-316 BULGU 3; same rule as
    watchdog.transcript_slug, verified; measured evidence in the acceptance
    log accept-C-20261206)."""
    return str(abs_root).replace("/", "-").replace(".", "-")


def _lane_read_denies(repo: str, slug: str) -> list[str]:
    """Per-sibling Read denies (item 13b): the FOUR dirs a sibling owns -
    clone + data root + cc-continuity project bucket + the sibling's CC
    transcripts dir (Design 13b counted four; the cp-316 review caught the
    code carrying only three). Written with the pilot's byte-exact
    double-slash absolute form."""
    cl = clone_dir(repo, slug)
    dr = lane_data_root(repo, slug)
    return [
        f"Read(//{cl}/**)",
        f"Read(//{dr}/**)",
        f"Read(//{paths.projects_dir()}/{project.project_key_for_root(cl)}/**)",
        f"Read(//{Path.home() / '.claude' / 'projects' / _cc_projects_name(cl)}/**)",
    ]


def _settings_obj(repo: str, main_root: Path, clone: Path, dr: Path,
                  sibling_slugs: list[str],
                  seal: dict | None = None) -> dict:
    """The Design 3 permission file. The deny list is deterministic: fixed
    base denies, then every sibling's Read quartet (sorted), then the
    claude-mem search six (K9) and the pip four (C43). Project-specific
    extras (work scripts, skill-off list) come ONLY from the seal (0.3.96):
    the shipped template carries no private toolchain."""
    if seal is None:
        seal = {"deny": list(_DEFAULT_SEAL_DENY),
                "keep": list(_DEFAULT_SEAL_KEEP),
                "bash_allow": list(_DEFAULT_BASH_ALLOW),
                "skill_off": list(_DEFAULT_SKILL_OFF)}
    denies = [
        f"Edit(//{clone}/**)",                      # the capsule itself
        f"Edit(//{main_root}/**)",                  # the main checkout
        f"Read(//{main_root}/**)",                  # item 13: read seal
        f"Read(//{Path.home() / '.claude' / 'projects' / _cc_projects_name(main_root)}/**)",
        f"Read(//{paths.projects_dir()}/{project.project_key_for_root(main_root)}/**)",
    ]
    for s in sorted(sibling_slugs):
        denies += _lane_read_denies(repo, s)
    denies += _CLAUDE_MEM_SEARCH_DENY + _PIP_DENY
    allows = [f"Edit(//{dr}/{d}/**)" for d in _EDIT_ALLOWED_DIRS]
    allows += [
        "Bash(git status *)", "Bash(git diff *)", "Bash(git log *)",
        "Bash(git ls-files *)",
        f"Bash(git -C {dr}/work *)",                # work-repo add/commit
        "Bash(ls *)", "Bash(mkdir *)", "Bash(du *)", "Bash(tail *)",
        "Bash(ps *)", "Bash(sleep *)", "Bash(python3 *)",
        "Bash(./venv/bin/python *)", "Bash(./venv/bin/pytest *)",
        "Bash(shasum *)",
    ]
    for s in seal["bash_allow"]:
        allows.append(f"Bash({s} *)")
        allows.append(f"Bash(bash {s} *)")
    allows += _MCP_ALLOW
    return {
        "permissions": {
            "deny": denies,
            "allow": allows,
            "additionalDirectories": [str(dr / d) for d in _EDIT_ALLOWED_DIRS],
        },
        # G1/C72: skills that would re-expose parent-project context are
        # switched off per project via lane_skill_off (0.3.96)
        "skillOverrides": {s: "off" for s in seal["skill_off"]},
        # MUST be explicit (Design 3): survives any future CC memory rule
        "autoMemoryDirectory": str(dr / "automem"),
    }


def _write_settings_file(clone: Path, obj: dict) -> None:
    # pilot parity: 2-space indent, NO trailing newline
    d = clone / ".claude"
    d.mkdir(parents=True, exist_ok=True)
    atomic.atomic_write_text(d / "settings.local.json",
                             json.dumps(obj, indent=2, ensure_ascii=False))


def _write_lane_settings(repo: str, main_root: Path, clone: Path, dr: Path,
                         slug: str, seal: dict) -> None:
    """The new capsule carries the Read denies of every EXISTING lane
    (called before its own meta.json lands, so its own quartet is
    excluded)."""
    siblings = [m["slug"] for m in _iter_lane_metas(repo)
                if isinstance(m.get("slug"), str) and m["slug"] != slug]
    _write_settings_file(clone, _settings_obj(repo, main_root, clone, dr,
                                              siblings, seal))


def _update_sibling_settings(repo: str, new_slug: str | None = None) -> None:
    """item 13b TWO-WAY half 2: every existing tool-created lane gains the
    new lane's denies (rebuild from the same deterministic template).
    ``new_slug=None`` (after ``lane delete``) rebuilds from the REMAINING
    metas only - the dead lane's quartet disappears. Hand-made capsules
    (pilot A/B: no source_repo in meta) are NEVER rewritten."""
    metas = _iter_lane_metas(repo)
    all_slugs = sorted({m["slug"] for m in metas
                        if isinstance(m.get("slug"), str)}
                       | ({new_slug} if new_slug else set()))
    for m in metas:
        s = m.get("slug")
        if not isinstance(s, str) or s == new_slug or not m.get("source_repo"):
            continue
        cl = Path(m.get("clone_path") or clone_dir(repo, s))
        dr = Path(m.get("data_root") or lane_data_root(repo, s))
        _write_settings_file(
            cl, _settings_obj(repo, Path(m["source_repo"]), cl, dr,
                              [x for x in all_slugs if x != s],
                              _lane_seal(Path(m["source_repo"]))))


def _write_lane_local_md(clone: Path, dr: Path, slug: str, base: str) -> None:
    """Design 9/G3 + ek-11: the plain-file routing note (loads from cwd,
    C75). NO skills directory is ever created (C102/C104)."""
    (clone / "CLAUDE.local.md").write_text(
        _LOCAL_MD.format(slug=slug, base8=base[:8], dr=dr), encoding="utf-8")


def _write_clone_flag(clone: Path) -> None:
    """Design 8.1b: the clone is one of the TWO files that may carry the
    flag (never the global config.json). Pilot parity: indent 2, no trailing
    newline."""
    d = clone / ".claude"
    d.mkdir(parents=True, exist_ok=True)
    atomic.atomic_write_text(d / "continuity.json",
                             json.dumps({"lanes_enabled": True}, indent=2))


# ------------------------------------------- lifecycle: suspend/resume/sync


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def live_claude_pids(roots, *, runner=subprocess.run) -> list[int]:
    """PIDs of live ``claude`` processes whose CWD sits under any of
    ``roots`` - the pilot quiescence method (pilot log step 0(a): pgrep
    claude + lsof cwd). Reviewer rule (cp-312 fix 3): one lane opened twice
    means two CC processes writing ONE jsonl, which breaks the resume-to-
    last-prompt promise, so ``lane add`` and ``lane resume`` refuse while a
    process squats the capsule. Fail-OPEN when pgrep/lsof are unavailable
    (a machine without the tools must not lock the operator out)."""
    norms = [os.path.normpath(str(r)) for r in roots]
    try:
        r = runner(["pgrep", "claude"], capture_output=True, text=True)
    except OSError:
        return []
    pids = [t for t in (getattr(r, "stdout", "") or "").split()
            if t.isdigit()]
    if not pids:
        return []
    try:
        r = runner(["lsof", "-a", "-d", "cwd", "-p", ",".join(pids)],
                   capture_output=True, text=True)
    except OSError:
        return []
    hits = set()
    for line in (getattr(r, "stdout", "") or "").splitlines():
        parts = line.split(None, 8)  # 9 fields; NAME keeps its spaces
        if len(parts) < 9 or parts[3] != "cwd":
            continue
        cwd = os.path.normpath(parts[8])
        if any(cwd == n or cwd.startswith(n + os.sep) for n in norms):
            hits.add(int(parts[1]))
    return sorted(hits)


def _scan_slug(slug: str) -> list[tuple[str, dict]]:
    """Every ``(repo, meta)`` whose data root carries this slug (issue
    #123): slug -> lane is a globally stored fact, meta.json keeps repo,
    clone_path and data_root."""
    base = paths.continuity_home() / "lanes"
    out: list[tuple[str, dict]] = []
    try:
        repo_dirs = sorted(p for p in base.iterdir() if p.is_dir())
    except OSError:
        return out
    for rp in repo_dirs:
        meta = _read_meta(rp / slug / "meta.json")
        if meta is not None and meta.get("slug") == slug:
            out.append((rp.name, meta))
    return out


def _capsule_repo(cwd: str | Path) -> str | None:
    """Repo name when ``cwd`` sits inside a capsule (the internal-cd target
    of issue #123); None for anything outside ``~/.cc-lanes/<repo>/``."""
    p = Path(cwd).expanduser()
    try:
        rel = p.resolve().relative_to(lanes_clone_root())
    except (OSError, ValueError):
        return None
    if len(rel.parts) < 2 or not rel.parts[1].startswith(rel.parts[0] + "-"):
        return None
    return rel.parts[0]


def resolve_lane(cwd: str | Path, slug: str,
                 repo_hint: str | None = None) -> tuple[str, dict, str]:
    """THE single slug resolver (issue #123): ``--repo`` hint -> capsule
    cwd -> cwd-derived repo -> global scan. Returns ``(repo, meta, mode)``
    with mode in ``repo|capsule|cwd|scan`` so the CLI can show where it
    ran. Every lane command runs the SAME body through this one gate -
    mandatory internal cd, never a second foreign-cwd code path. Zero scan
    matches keeps the CURRENT error message (proposal 4)."""
    slug = validate_slug(slug)
    if isinstance(repo_hint, str) and repo_hint:
        repo = repo_hint
        meta = _read_meta(lane_data_root(repo, slug) / "meta.json")
        if meta is None or meta.get("slug") != slug:
            raise LaneError(f"no lane '{slug}' for repo '{repo}' "
                            f"(run 'cc-continuity lane add {slug}' first)")
        return repo, meta, "repo"
    cap = _capsule_repo(cwd)
    if cap is not None:
        meta = _read_meta(lane_data_root(cap, slug) / "meta.json")
        if meta is not None and meta.get("slug") == slug:
            return cap, meta, "capsule"
    repo = Path(project.resolve_root(cwd)).name
    meta = _read_meta(lane_data_root(repo, slug) / "meta.json")
    if meta is not None and meta.get("slug") == slug:
        return repo, meta, "cwd"
    matches = _scan_slug(slug)
    if len(matches) == 1:
        return matches[0][0], matches[0][1], "scan"
    if len(matches) > 1:
        repos = ", ".join(sorted(r for r, _ in matches))
        raise LaneError(f"lane '{slug}' exists in more than one repo "
                        f"({repos}) - run inside the repo or pass "
                        f"--repo <name>")
    raise LaneError(f"no lane '{slug}' for repo '{repo}' "
                    f"(run 'cc-continuity lane add {slug}' first)")


def _require_meta(cwd: str | Path, slug: str,
                  repo_hint: str | None = None) -> tuple[str, dict]:
    repo, meta, _ = resolve_lane(cwd, slug, repo_hint)
    return repo, meta


def _lane_home(slug: str | None,
               repo_arg: str | None) -> Path | None:
    """The directory whose project flag governs a resolvable lane (source
    repo when reachable, else the capsule) - issue #123: standing outside
    the source repo, the gate is re-evaluated at the lane's own home, the
    place the command internally cd-s to. None when nothing resolves."""
    if isinstance(repo_arg, str) and repo_arg:
        if slug:
            m = _read_meta(lane_data_root(repo_arg, slug) / "meta.json")
            metas = [m] if m is not None and m.get("slug") == slug else []
        else:
            metas = _iter_lane_metas(repo_arg)
    else:
        metas = [m for _, m in _scan_slug(slug or "")]
    if not metas:
        return None
    src = metas[0].get("source_repo")
    if isinstance(src, str) and Path(src).is_dir():
        return Path(src)
    cl = metas[0].get("clone_path")
    return Path(cl) if isinstance(cl, str) and cl else None


def _last_session_id(meta: dict) -> str | None:
    """Last ``session_id`` from the capsule's cc-continuity project.json
    (the sessions[] record carries it, CODE-QUOTE C55)."""
    key = meta.get("cc_project_key")
    if not isinstance(key, str) or not key:
        return None
    rec = _read_meta(paths.project_dir(key) / "project.json")
    if not rec:
        return None
    for s in reversed(rec.get("sessions") or []):
        if isinstance(s, dict) and isinstance(s.get("session_id"), str) \
                and s["session_id"]:
            return s["session_id"]
    return None


def _canonical_transcript(meta: dict, sid: str) -> Path:
    """CC's own transcript location for the capsule (ladder 4.3(4))."""
    clone = Path(meta.get("clone_path") or "")
    return (Path.home() / ".claude" / "projects"
            / _cc_projects_name(clone) / f"{sid}.jsonl")


def _copy_transcript(meta: dict, sid: str) -> Path:
    return Path(meta["data_root"]) / "transcripts" / f"{sid}.jsonl"


def lane_suspend(cwd: str | Path, slug: str, session: str | None = None, *,
                 repo: str | None = None) -> dict:
    """Design 4.4 clean-close bookkeeping. The checkpoint/handoff itself is
    driven IN the lane pane (the cc-continuity protocol); the tool side:
    (b) sync CANONICAL -> COPY BEFORE parking, record the last session_id
    into meta.json, verify the 4.2 copy. SUSPEND != ARCHIVE - everything
    stays in place."""
    repo, meta = _require_meta(cwd, slug, repo)
    sid = session or meta.get("session_id") or _last_session_id(meta)
    if not isinstance(sid, str) or not sid:
        raise LaneError(f"lane '{slug}': no session id to suspend "
                        f"(no meta.session_id, no sessions[] record, no "
                        f"--session)")
    canon = _canonical_transcript(meta, sid)
    copy = _copy_transcript(meta, sid)
    copied = copy.is_file()
    if canon.is_file():
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(canon, copy)  # (b) canonical -> copy, always fresh
        copied = True
    meta["session_id"] = sid
    atomic.atomic_write_json(Path(meta["data_root"]) / "meta.json", meta)
    return {"session_id": sid, "copied": copied and canon.is_file(),
            "copy_present": copied}


def lane_resume(cwd: str | Path, slug: str, session: str | None = None, *,
                runner=subprocess.run, repo: str | None = None) -> int:
    """Design 4.3 ladder, ending ALWAYS by ID (cp-309 rule): name-source
    seal (4.5) -> last session_id (meta or project.json C55) -> canonical
    transcript, else the data-root copy restored to the EXACT original path
    as the single holder (C64) -> resume from the capsule THROUGH
    ``launch.run_launch`` (BULGU 2, cp-316: a bare subprocess.run skipped
    the tmux placement, env strip, launch seal and HUD). ``runner`` is the
    injectable probe for the live-claude check only.
    All transcripts gone: say so EXPLICITLY and continue from the
    cc-continuity handoff (4.3(5)) - exit 3."""
    repo, meta = _require_meta(cwd, slug, repo)
    # reviewer (cp-312 fix 3): the acceptance scenario "lane C openikken
    # ikinci lane resume reddedilmeli" - a live claude inside the capsule
    # means the lane is ALREADY open; a second one writes the same jsonl.
    hits = live_claude_pids([meta.get("clone_path") or "",
                             meta.get("data_root") or ""], runner=runner)
    if hits:
        raise LaneError(
            f"lane '{slug}': live claude process(es) "
            f"{', '.join(str(p) for p in hits)} are inside the capsule - "
            "the lane is open already (two sessions on one transcript "
            "lose the last prompt)")
    # 4.5: THE sole pillar - the clone's origin points at the main repo
    # (PROBE C60); a flip of the name source to git-remote would map every
    # clone into the main bucket. Re-check on every resume.
    mode = os.environ.get("CLAUDE_MEM_PROJECT_NAME_SOURCE", "")
    if mode and mode != "path":
        raise LaneError(
            "CLAUDE_MEM_PROJECT_NAME_SOURCE="
            f"{mode!r} - only unset or 'path' is safe (Design 4.5): a "
            "git-remote flip maps every clone into the main bucket")
    sid = session or meta.get("session_id") or _last_session_id(meta)
    if not isinstance(sid, str) or not sid:
        print("lane resume: no session id and no transcript copy - continue "
              "from the cc-continuity handoff (Design 4.3 step 5)")
        return 3
    canon = _canonical_transcript(meta, sid)
    copy = _copy_transcript(meta, sid)
    if not canon.is_file():
        if not copy.is_file():
            print(f"lane resume: no canonical transcript and no data-root "
                  f"copy for {sid} - continue from the cc-continuity "
                  f"handoff (Design 4.3 step 5)")
            return 3
        canon.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(copy, canon)  # restore to the EXACT original path
    # BULGU 2 (cp-316 review): the user-typed `lane resume` must spawn like
    # every other launch - tmux/detached placement, _env_prefix strip,
    # _lane_launch_seal purge and the HUD name come through run_launch.
    # Lazy import keeps the cycle dead (launch imports lane lazily itself).
    from . import launch as launch_mod
    return launch_mod.run_launch(["--resume", sid],
                                 cwd=str(meta["clone_path"]))


def lane_sync(cwd: str | Path, slug: str, *, runner=subprocess.run,
              repo: str | None = None) -> dict:
    """Design 5.1: NO auto-sync - explicit only. fetch + ``merge --ff-only``
    onto origin/<source-HEAD> (the capsule must carry no clone-side commits;
    a non-ff refusal is the honest stop), then re-apply the recorded sparse
    set (C87) and record old->new sha + date into meta.json."""
    repo, meta = _require_meta(cwd, slug, repo)
    clone = Path(meta["clone_path"])
    src = meta.get("source_repo")
    if not isinstance(src, str) or not Path(src).is_dir():
        raise LaneError(f"lane '{slug}': source repo {src!r} is not "
                        f"reachable; cannot sync")
    branch = _git(runner, "symbolic-ref", "--short", "HEAD", cwd=src)
    _git(runner, "fetch", "origin", cwd=clone)
    old = _git(runner, "rev-parse", "HEAD", cwd=clone)
    _git(runner, "merge", "--ff-only", f"origin/{branch}", cwd=clone)
    _git(runner, "sparse-checkout", "reapply", cwd=clone)
    new = _git(runner, "rev-parse", "HEAD", cwd=clone)
    syncs = meta.get("syncs")
    if not isinstance(syncs, list):
        syncs = []
    syncs.append({"utc": _now(), "old_sha": old, "new_sha": new,
                  "kind": "tool-sync",
                  "note": f"fetch+merge --ff-only origin/{branch}; "
                          f"sparse re-applied (C87)"})
    meta["syncs"] = syncs
    atomic.atomic_write_json(Path(meta["data_root"]) / "meta.json", meta)
    return {"old": old, "new": new}


# ------------------------------------------------------------- hook seams
# Reached ONLY from cc_continuity/hooks/* behind config.lanes_enabled() +
# the dir-is-lane test (T1: with the flag OFF this module is never even
# imported by a hook). Both functions stay side-effect-cheap and raise
# nothing the hook wrapper cannot swallow - a hook must never break a
# Claude Code session (PRD §9 contract).

#: The six claude-mem search tools of the pilot deny set (K9). They return
#: to the allow set only through the item-12c seal below: a lane session may
#: search ITS OWN bucket, nothing else (the parent bucket is the main
#: checkout's content and lanes never read it).
CLAUDE_MEM_SEARCH_TOOLS = frozenset({
    "mcp__plugin_claude-mem_mcp-search__search",
    "mcp__plugin_claude-mem_mcp-search__timeline",
    "mcp__plugin_claude-mem_mcp-search__get_observations",
    "mcp__plugin_claude-mem_mcp-search__get_tool_uses",
    "mcp__plugin_claude-mem_mcp-search__dumb_search",
    "mcp__plugin_claude-mem_mcp-search__important_workflow",
})


# ------------------------------------------------------------------ push

_PROJECT_FLAG_REL = ".claude/continuity.json"


def _default_confirm(question: str) -> bool:
    """The operator gate on a real terminal: one explicit yes/no."""
    try:
        answer = input(question)
    except EOFError:
        return False
    return answer.strip().lower() in ("y", "yes")


def lane_push(cwd: str | Path, slug: str, *, runner=subprocess.run,
              confirm=_default_confirm, repo: str | None = None) -> dict:
    """``lane push`` (issue #122): the reviewed hand-off from a lane into the
    source repo, the three manual steps as one command with the human gate
    kept INSIDE the automation. ORDER: (4) refuse while the main checkout is
    dirty beyond the pre-declared local exclude (the tool's own project flag
    file) BEFORE anything else runs - the source is the shared base for all
    lanes and the main checkout's live work; (1) fetch the clone's
    ``lane/<slug>``
    (the branch lives only in the clone) and show the scoped
    ``merge-base..lane`` diff plus the commit list; (2) ask one yes/no - not
    even asked when there is nothing to hand off; (3) merge only on yes, on
    conflict list the files and ``merge --abort`` so main stays byte-identical
    (the dirty gate above makes the abort a complete restore). The lane
    branch is never consumed."""
    repo, meta = _require_meta(cwd, slug, repo)
    cl = Path(meta.get("clone_path") or clone_dir(repo, slug))
    root = Path(meta.get("source_repo") or project.resolve_root(cwd))
    branch = str(meta.get("branch") or f"lane/{slug}")
    # (4) dirty-main gate first: nothing runs against an uncommitted base
    status = _git(runner, "status", "--porcelain", "--untracked-files=all",
                  cwd=root)
    offenders = [ln for ln in status.splitlines()
                 if ln.strip() and ln[3:].strip() != _PROJECT_FLAG_REL]
    if offenders:
        names = ", ".join(ln[3:].split(" -> ")[0] for ln in offenders[:5])
        raise LaneError(
            f"lane '{slug}': the main checkout {root} is dirty "
            f"({len(offenders)} uncommitted/untracked file(s): {names}; "
            f"the tool's own {_PROJECT_FLAG_REL} is excluded) - commit or "
            "stash in the main checkout first (the source is the shared "
            "base for all lanes)")
    # (1) the lane branch is clone-only: pull it into FETCH_HEAD, then show
    # exactly what would enter the source repo
    _git(runner, "fetch", str(cl), f"refs/heads/{branch}", cwd=root)
    head = _git(runner, "rev-parse", "FETCH_HEAD", cwd=root)
    base = _git(runner, "merge-base", "HEAD", head, cwd=root)
    commits = int(_git(runner, "rev-list", "--count", f"{base}..{head}",
                       cwd=root))
    if commits == 0:
        return {"action": "nothing", "commits": 0, "repo": repo,
                "branch": branch}
    print(_git(runner, "log", "--oneline", f"{base}..{head}", cwd=root))
    print(_git(runner, "diff", base, head, cwd=root))
    # (2) the single explicit confirmation
    if not confirm(f"Merge {commits} commit(s) from lane '{slug}' into "
                   f"{repo}'s current branch? [yes/no] "):
        return {"action": "declined", "commits": commits, "repo": repo,
                "branch": branch}
    # (3) merge only on yes
    r = runner(["git", "merge", "--no-edit", "FETCH_HEAD"], cwd=str(root),
               capture_output=True, text=True)
    if getattr(r, "returncode", 0) != 0:
        detail = (getattr(r, "stderr", "") or getattr(r, "stdout", "")
                  or "").strip()
        conflicts = ""
        if (root / ".git" / "MERGE_HEAD").exists():
            conflicts = _git(runner, "diff", "--name-only",
                             "--diff-filter=U", cwd=root)
            a = runner(["git", "merge", "--abort"], cwd=str(root),
                       capture_output=True, text=True)
            if getattr(a, "returncode", 0) != 0:
                raise LaneError(
                    f"lane '{slug}': merge conflicted and the abort itself "
                    f"FAILED - manual intervention required in {root}: "
                    f"{detail}")
        if conflicts:
            raise LaneError(
                f"lane '{slug}': merge conflicts with the main checkout in: "
                f"{', '.join(conflicts.splitlines())} - main was restored "
                "untouched; resolve by hand in the main checkout, then run "
                "lane push again")
        raise LaneError(f"lane '{slug}': git merge FETCH_HEAD failed: "
                        f"{detail}")
    return {"action": "merged", "commits": commits, "repo": repo,
            "branch": branch}


def lane_delete(cwd: str | Path, slug: str, *, force: bool = False,
                runner=subprocess.run, repo: str | None = None) -> dict:
    """``lane delete`` (issue #125): one-command full removal for test and
    throwaway lanes. Guard ORDER: live claude on the capsule first (never
    removed, not even with --force - same quiescence rule as add/resume),
    then a dirty clone (uncommitted or untracked, ignored files excluded by
    ``status --porcelain``) which refuses unless --force. Removes the clone
    - which OWNS the local branch: ``lane/<slug>`` was checked out inside
    the clone only and never pushed to the source - then the data root with
    ``artifacts/``, and rebuilds the two-way Read denies of the surviving
    lanes. Returns the audit record (paths + branch) for the CLI print."""
    repo, meta = _require_meta(cwd, slug, repo)
    cl = Path(meta.get("clone_path") or clone_dir(repo, slug))
    dr = Path(meta.get("data_root") or lane_data_root(repo, slug))
    hits = live_claude_pids([cl, dr], runner=runner)
    if hits:
        raise LaneError(
            f"lane '{slug}': live claude process(es) "
            f"{', '.join(str(p) for p in hits)} are inside the capsule - "
            "close the session first (delete never removes a live capsule)")
    status = _git(runner, "status", "--porcelain", cwd=cl)
    if status and not force:
        raise LaneError(
            f"lane '{slug}' is dirty ({len(status.splitlines())} "
            "uncommitted/untracked file(s) in the clone) - delete refused; "
            "commit or discard the work, or pass --force to remove the "
            "lane anyway (lane delete is the fast path for throwaway lanes)")
    shutil.rmtree(cl, ignore_errors=True)
    shutil.rmtree(dr, ignore_errors=True)
    _update_sibling_settings(repo)
    return {"slug": slug,
            "branch": str(meta.get("branch") or f"lane/{slug}"),
            "removed": [str(cl), str(dr)]}


def lane_bucket(meta: dict) -> str | None:
    """The claude-mem bucket = THE CLONE DIR NAME (Design 1, C65/C66: HUD,
    cc-continuity slug and claude-mem bucket are one and the same string)."""
    name = Path(meta.get("clone_path") or "").name
    if name:
        return name
    repo, slug = meta.get("repo"), meta.get("slug")
    if isinstance(repo, str) and isinstance(slug, str) and repo and slug:
        return f"{repo}-{slug}"
    return None


def lane_session_end_copy(meta: dict, sid: str,
                          src: str | Path | None = None) -> dict:
    """Design 4.2 (test T3): at EVERY session close the RAW `.jsonl` is
    copied to ``<data-root>/transcripts/<sid>.jsonl`` - md/html exports are
    UNUSABLE for resume (5MB cap, C55). ``src`` (the payload's
    ``transcript_path``) wins when it names an EXISTING file; otherwise CC's
    own canonical location for the capsule is the source (the payload path
    can name a file that was already swept - the copy must not silently
    no-op then). Atomic: tmp file + replace, so a half-written copy can
    never masquerade as a full transcript (C64 single-holder rule). Missing
    source = reported, never raised."""
    copy = _copy_transcript(meta, sid)
    if not isinstance(sid, str) or not sid:
        return {"copied": False, "to": str(copy)}
    candidates = []
    if isinstance(src, (str, Path)) and str(src):
        candidates.append(Path(src))
    candidates.append(_canonical_transcript(meta, sid))
    source = next((c for c in candidates if c.is_file()), None)
    if source is None:
        return {"copied": False, "to": str(copy)}
    copy.parent.mkdir(parents=True, exist_ok=True)
    tmp = copy.with_name(copy.name + ".tmp")
    try:
        shutil.copyfile(source, tmp)
        os.replace(tmp, copy)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    # #124: automatic bookkeeping (Design 4.4) - after a SUCCESSFUL copy the
    # closing session id is recorded into meta.json exactly as lane_suspend
    # writes it, making suspend fully optional: the 4.3 ladder's first rung
    # (meta.session_id) is in place before the next `lane resume`.
    meta["session_id"] = sid
    atomic.atomic_write_json(Path(meta["data_root"]) / "meta.json", meta)
    return {"copied": True, "to": str(copy),
            "size": copy.stat().st_size}


#: Design 8.4 SINGLE EXCEPTION to the "never touch anything global" rule:
#: CC 2.1.209's user-level ``~/.claude/mcp-needs-auth-cache.json``. A
#: claude-mem entry there makes EVERY later session skip the server spawn
#: (C101, appendix R28) and the marking is intermittent (C104), so a lane
#: launch pre-clears ONLY the claude-mem key - a wholesale ``{}`` wipe is
#: FORBIDDEN (it would delete other MCP servers' legitimate OAuth
#: registrations, C103's one-file-one-server rule).
MCP_NEEDS_AUTH_CACHE_RELPATH = Path(".claude") / "mcp-needs-auth-cache.json"
CLAUDE_MEM_CACHE_MARK = "claude-mem"


def needs_auth_cache_path() -> Path:
    return Path.home() / MCP_NEEDS_AUTH_CACHE_RELPATH


def purge_needs_auth_cache(cache: Path | None = None) -> dict:
    """Remove ONLY the claude-mem entries from the needs-auth cache
    (observed key form ``plugin:claude-mem:mcp-search``, C103). Missing
    file = nothing to do, never created. Unreadable / non-object content is
    LEFT UNTOUCHED - cc-continuity does not guess at CC's file. When no
    claude-mem key exists the file is not rewritten at all (byte-identical
    no-op). Atomic tmp+replace; other servers' entries are carried over
    verbatim."""
    path = needs_auth_cache_path() if cache is None else Path(cache)
    if not path.is_file():
        return {"purged": False, "removed": [], "kept": []}
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"purged": False, "removed": [], "kept": [],
                "note": "cache unreadable - left untouched"}
    if not isinstance(obj, dict):
        return {"purged": False, "removed": [], "kept": [],
                "note": "cache is not an object - left untouched"}
    removed = sorted(k for k in obj if CLAUDE_MEM_CACHE_MARK in k.lower())
    if not removed:
        return {"purged": False, "removed": [], "kept": sorted(obj)}
    remaining = {k: v for k, v in obj.items()
                 if CLAUDE_MEM_CACHE_MARK not in k.lower()}
    tmp = path.with_name(path.name + ".cc-tmp")
    try:
        tmp.write_text(json.dumps(remaining, separators=(",", ":")),
                       encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    return {"purged": True, "removed": removed, "kept": sorted(remaining)}


def wait_then_purge(ppid: int, *, poll_s: float = 1.0,
                    timeout_s: float = 30.0, purge=None) -> bool:
    """Body of the lane-exit purge worker (cp-316 cache-poison fix, run by
    the detached child spawned at a lane SessionEnd): poll the CC pid the
    hook passed (``os.getppid()`` in the hook process) until it is GONE,
    then purge the claude-mem needs-auth entry ONCE. Purging while CC still
    lives would erase a mark CC is about to write - the marks land at
    session END. Timeout (CC never died) leaves the entry ALONE: the flag-ON
    main-launch purge stays the backstop. Pure enough to test: inject
    ``purge``. Returns True only when the purge ran."""
    import time as _time
    if purge is None:
        purge = purge_needs_auth_cache
    if not isinstance(ppid, int) or ppid <= 0:
        purge()  # nothing to wait on (never a real getppid value)
        return True
    deadline = _time.monotonic() + timeout_s
    while _time.monotonic() < deadline:
        try:
            os.kill(ppid, 0)  # 0 = existence probe, sends nothing
        except ProcessLookupError:
            purge()
            return True
        except PermissionError:
            pass  # exists under another owner - still alive, keep waiting
        _time.sleep(poll_s)
    return False


def lane_pre_tool_guard(meta: dict, tool_name: object,
                        tool_input: dict) -> dict | None:
    """Item 12c (test T8): inside a lane dir a claude-mem SEARCH call is
    rejected unless it is scoped to the lane's own bucket - ``project``
    missing, a wrong bucket or a non-string value all deny (K9 seal). The
    PreToolUse deny shape matches the rotation gate (systemMessage carries
    the visible explanation, not a red error; the model acts on the brief
    reason). Non-search tools return None untouched."""
    if not isinstance(tool_name, str) or tool_name not in CLAUDE_MEM_SEARCH_TOOLS:
        return None
    bucket = lane_bucket(meta)
    project = tool_input.get("project") if isinstance(tool_input, dict) else None
    if isinstance(project, str) and bucket and project == bucket:
        return None
    found = repr(project) if project is not None else "missing"
    reason = (f"lane seal (item 12c): claude-mem search tool "
              f"'{tool_name.rsplit('__', 1)[-1]}' must pass "
              f"project={bucket!r} (got {found}) - a lane session searches "
              f"only its own bucket")
    return {"systemMessage": reason,
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason}}


# ------------------------------------------------------------------- cli


def cmd_lane(args) -> int:
    """Entry for `cc-continuity lane ...` (Design 8.2 gate first)."""
    try:
        cfg = config.load_config(cwd=Path.cwd())
    except config.ConfigError as exc:
        print(f"lane: {exc}", file=sys.stderr)
        return 2
    action = getattr(args, "lane_action", None)
    slug = getattr(args, "slug", None)
    repo_arg = getattr(args, "repo", None)
    #: issue #123: these run through the single resolver, so standing in an
    #: unrelated dir the GATE is re-evaluated at the lane's own home (the
    #: project flag of the source repo) - same place the internal cd goes.
    #: Unknown slug: nothing resolves, the disabled refusal stands. `add`
    #: is EXCLUDED on purpose: it creates from cwd, never from afar.
    _RESOLVE_ACTIONS = ("suspend", "resume", "sync", "delete", "push")
    if not config.lanes_enabled(cfg):
        home = None
        if action in _RESOLVE_ACTIONS and slug:
            home = _lane_home(slug, repo_arg)
        elif action == "list" and repo_arg:
            home = _lane_home(None, repo_arg)
        gate_ok = False
        if home is not None:
            try:
                gate_ok = config.lanes_enabled(
                    config.load_config(cwd=home))
            except config.ConfigError:
                pass
        if not gate_ok:
            print(DISABLED_MSG)
            return 1
    try:
        if action == "add":
            meta = lane_add(Path.cwd(), args.slug, base=args.base)
            print(f"lane '{meta['slug']}' created at {meta['clone_path']} "
                  f"(base {meta['base_sha'][:8]}, data root "
                  f"{meta['data_root']})")
            return 0
        if action == "list":
            return _cmd_list(cfg, repo=repo_arg)
        if action in _RESOLVE_ACTIONS:
            # the where-line (proposal 2): tell the user where it ran when
            # the resolution left the current directory. The core re-runs
            # the SAME resolver right after; this pre-call only decides
            # whether to print, it does not fork a second code path.
            repo_r, meta_r, mode = resolve_lane(Path.cwd(), slug, repo_arg)
            if mode != "cwd":
                print(f"lane '{slug}': repo '{repo_r}', capsule "
                      f"{meta_r.get('clone_path')} "
                      f"(resolved from {Path.cwd()})")
        if action == "suspend":
            r = lane_suspend(Path.cwd(), args.slug, session=args.session,
                             repo=repo_arg)
            state = "ok" if r["copy_present"] else (
                "MISSING - the SessionEnd hook writes the 4.2 copy")
            print(f"lane '{args.slug}' suspended: session {r['session_id']} "
                  f"recorded; transcript copy {state}")
            return 0
        if action == "resume":
            return lane_resume(Path.cwd(), args.slug, session=args.session,
                               repo=repo_arg)
        if action == "sync":
            r = lane_sync(Path.cwd(), args.slug, repo=repo_arg)
            print(f"lane '{args.slug}' synced: {r['old'][:8]} -> "
                  f"{r['new'][:8]} (sparse re-applied)")
            return 0
        if action == "delete":
            r = lane_delete(Path.cwd(), args.slug, force=args.force,
                            repo=repo_arg)
            print(f"lane '{r['slug']}' deleted: removed "
                  f"{', '.join(r['removed'])} (branch {r['branch']} was "
                  "local to the clone)")
            return 0
        if action == "push":
            r = lane_push(Path.cwd(), args.slug, repo=repo_arg)
            if r["action"] == "merged":
                print(f"lane '{args.slug}' pushed: merged {r['commits']} "
                      f"commit(s) into {r['repo']} (lane branch kept)")
            elif r["action"] == "declined":
                print(f"lane '{args.slug}' push declined - nothing changed "
                      "(lane commits kept for a later push)")
            else:
                print(f"lane '{args.slug}': nothing to push (no lane "
                      "commits ahead of the main checkout)")
            return 0
        print("lane: expected add|list|suspend|resume|sync|delete|push",
              file=sys.stderr)
        return 2
    except LaneError as exc:
        print(f"lane: {exc}", file=sys.stderr)
        return 1


def _cmd_list(cfg, repo: str | None = None) -> int:
    """`lane list`: the EFFECTIVE flag value + its layer (Design 8.5
    VISIBILITY), then one row per lane whose meta.json exists (dir-is-lane).
    ``--repo`` (issue #123) lists a named repo's lanes from anywhere; without
    it the cwd-derived repo behaves exactly as today."""
    _, layer = config.lanes_status(cfg, cwd=Path.cwd())
    print(f"lanes_enabled: true (layer: {layer})")
    if repo:
        print(f"lanes of repo '{repo}' (from {Path.cwd()}):")
    else:
        repo = Path(project.resolve_root(Path.cwd())).name
    rows = _iter_lane_metas(repo)
    if not rows:
        print(f"no lanes for {repo}")
        return 0
    for m in rows:
        print(f"{str(m.get('slug', '?')):<22s} base={str(m.get('base_sha', ''))[:8]} "
              f"branch={m.get('branch', '?')} "
              f"session={m.get('session_id') or '-'} "
              f"created={m.get('created_utc', '?')}")
    return 0
