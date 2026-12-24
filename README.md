# cc-continuity

[![Forks](https://img.shields.io/github/forks/pqant/claude-continuity?label=FORKS&logo=github&labelColor=%23333333&color=%23ff8c00)](https://github.com/pqant/claude-continuity/forks)
[![Stars](https://img.shields.io/github/stars/pqant/claude-continuity?label=STARS&logo=github&labelColor=%23333333&color=%234c1)](https://github.com/pqant/claude-continuity/stargazers)
[![Issues](https://img.shields.io/github/issues/pqant/claude-continuity?label=ISSUES&logo=github&labelColor=%23333333&color=%23007ec6)](https://github.com/pqant/claude-continuity/issues)
[![Last commit](https://img.shields.io/github/last-commit/pqant/claude-continuity?label=LAST%20COMMIT&logo=github&labelColor=%23333333&color=%23e0559a)](https://github.com/pqant/claude-continuity/commits/main)
[![Code of conduct](https://img.shields.io/badge/CODE%20OF%20CONDUCT-ENFORCED-%239146ff?logo=contributorcovenant&labelColor=%23333333)](CODE_OF_CONDUCT.md)
[![Contributions](https://img.shields.io/badge/CONTRIBUTIONS-WELCOME-%23e0559a?logo=git&labelColor=%23333333)](CONTRIBUTING.md)
[![Security](https://img.shields.io/badge/SECURITY-POLICY-%234c1?logo=github&labelColor=%23333333)](SECURITY.md)

[![PyPI](https://img.shields.io/pypi/v/cc-continuity?label=PYPI&logo=pypi&logoColor=white&labelColor=%23333333&color=%23007ec6)](https://pypi.org/project/cc-continuity/)
[![Downloads](https://img.shields.io/pypi/dm/cc-continuity?label=DOWNLOADS&logo=pypi&logoColor=white&labelColor=%23333333&color=%23007ec6)](https://pypi.org/project/cc-continuity/)
[![License](https://img.shields.io/github/license/pqant/claude-continuity?label=LICENSE&logo=github&labelColor=%23333333&color=%234c1)](LICENSE)
[![CI](https://github.com/pqant/claude-continuity/actions/workflows/ci.yml/badge.svg)](https://github.com/pqant/claude-continuity/actions/workflows/ci.yml)
[![Python versions](https://img.shields.io/pypi/pyversions/cc-continuity?label=PYTHON&logo=python&logoColor=white&labelColor=%23333333&color=%233776ab)](https://pypi.org/project/cc-continuity/)
[![Good first issues](https://img.shields.io/github/issues/pqant/claude-continuity/good%20first%20issue?label=GOOD%20FIRST%20ISSUES&logo=github&labelColor=%23333333&color=%237057ff)](https://github.com/pqant/claude-continuity/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22)

Zero-touch session rotation and supervision for Claude Code.

**Why it exists.** Long sessions die when the context window fills up, and local LLMs make it worse: their window is fixed and small, and the built-in compaction (`/compact`, auto-compact) is a lossy one-shot summary. With a small model it silently drops decisions, rejected approaches and the exact stopping point, and every compaction then summarizes a summary, so the drift compounds. cc-continuity exists to give long work room to breathe inside the window: at a safe threshold it rotates the session with a structured, validated handoff instead of a lossy summary.

The goal is to let an agent drive a planned project end-to-end, from 0 to done, with a human involved only when the agent is truly blocked. This repository is the proof of concept: it was developed with cc-continuity itself, and the full development history is in this git log.

cc-continuity watches the context ratio and, when it crosses a threshold, rotates the session with no user action:

1. the agent finishes the current step,
2. cc-continuity makes it write a validated handoff,
3. the git tree is snapshotted non-invasively (`refs/continuity/*` refs:
   no commits, no tags, no branches touched),
4. the context is cleared and the session renamed,
5. a continuation prompt is injected and the successor session starts
   with `Continuing from cp-<NNN> (<slug>-<NNN+1>).`

An optional **watchdog** daemon keeps long unattended runs recoverable
when the model server (for example a local vLLM box) dies or freezes, and
optional **ntfy** pushes let you watch from your phone.

## What's new

The five most recent updates, newest first. Each line links to its
commit, so you can see what changed lately without digging through the
log:

- **2026-12-24**: Watchdog: the smart plug is watched too. With `power_plug_ip` set, every tick TCP-probes the plug's own port and pushes the new `plug_down` / `plug_up` events on the reachability edges (once per transition, never per tick): a failed auto power-cycle used to be log-only, so a plug off the network degraded the DGX recovery chain silently; six tests written first ([commit](https://github.com/pqant/claude-continuity/commit/fe32c34)).
- **2026-12-20**: Lanes: the seal is now project-driven. The repo's own `.claude/continuity.json` may carry `lane_seal_deny` / `lane_seal_keep` / `lane_bash_allow` / `lane_skill_off`, each key that is present replacing only its own dimension of what `lane add` writes into the capsule (sparse-checkout deny and keep lists, Bash allows, skill overrides) while a missing or malformed key keeps the shipped default, fail-closed; the shipped default is now a generic directory set instead of any particular project's layout, existing capsules keep the lists recorded in their `meta.json`, and `lane sync` keeps re-applying them, with three tests written first ([commit](https://github.com/pqant/claude-continuity/commit/f1a8e0c)).
- **2026-12-07**: Lanes: `lane suspend/resume/sync/push/delete <slug>` resolve their slug from any working directory (issue #123). slug -> lane is a globally stored fact, so when the current directory's repo does not own the slug the command finds it in the global lane store, cd-s internally onto that capsule and runs the exact same code path there, printing the resolved repo and capsule; a slug shared by two repos refuses with both listed and the new `--repo <name>` picks one (also on `lane list`), the unknown-slug error stays unchanged, the opt-in gate is re-evaluated at the lane's own source repo, and `lane add` still creates only from inside its repo, with twelve tests (ten written first against the failing resolver) ([commit](https://github.com/pqant/claude-continuity/commit/6d1e8f2)).
- **2026-12-07**: Lanes: `lane push <slug>` is the reviewed hand-off from a lane to the source repo (issue #122). The command shows the scoped `merge-base..lane/<slug>` diff and commit list, asks one explicit yes/no, and merges only on yes; it refuses while the main checkout is dirty beyond pre-declared local excludes, aborts a conflicting merge so the checkout stays byte-identical, and never consumes the lane branch, with six tests written first ([commit](https://github.com/pqant/claude-continuity/commit/52adc05)).
- **2026-12-07**: Lanes: `lane delete <slug>` removes a test or throwaway lane in one command (issue #125). It refuses while a live session sits inside the capsule and while the clone is dirty (pass `--force` to discard the work), then removes the clone with its clone-local branch and the data root including `artifacts/`, rebuilds the surviving lanes' Read denies, and prints exactly what was removed, with six tests written first ([commit](https://github.com/pqant/claude-continuity/commit/1030d6e)).
- **2026-12-07**: Lanes: `lane suspend` is now fully optional (issue #124). Closing a lane session records the session id into the capsule's `meta.json` right after the transcript copy, exactly as suspend writes it, so `lane resume` after a normal close reopens the last session by id without a prior suspend; suspend remains available as the explicit checkpoint, a close without a successful copy records nothing, and the flag-off behavior stays byte-identical, with four tests written first ([commit](https://github.com/pqant/claude-continuity/commit/af9b0f5)).
- **2026-12-06**: Lane flag cleanup: the installer no longer materializes `lanes_enabled` into the global config file. The install-time write seeded the built-in defaults into `~/.claude-continuity/config.json`, which put `"lanes_enabled": false` on disk there and contradicted the documented promise that the flag lives only in project `.claude/continuity.json` files; every global config save (install, configure, uninstall) now drops the key, so a stale entry left behind by 0.3.90 is cleaned on the next save, and a stale global key is still honored as a read layer until it is dropped, with five tests written first ([commit](https://github.com/pqant/claude-continuity/commit/4e95bc3)).
- **2026-12-06**: Lanes: opt-in workstream capsules for a single repo, with new `lane add/list/suspend/resume/sync` commands. A lane pairs a local git clone pinned to a base commit with a directory-default-deny sparse checkout (the code side) and a data root that receives every workstream-state write (notes, artifacts, transcript copies, memories), so several workstream tasks run in parallel on one repo without touching the main checkout or each other's memory buckets. The feature opens only through the fail-closed, project-scoped `lanes_enabled` flag and carries two kill switches; with the flag off the behavior is byte-identical to the pre-lane build ([commit](https://github.com/pqant/claude-continuity/commit/caa2352)).
- **2026-12-01**: Housekeeping: the What's new entries that still linked their pre-maintenance commit hashes now resolve to their canonical commits ([commit](https://github.com/pqant/claude-continuity/commit/eab4053)).
- **2026-11-30**: Split merged headers now hand off completely flush, and the session header got the approved variant A redesign (issues #118 #119). The first sticky-header fix left a roughly 10 px sliver (previous block tail plus gap) at each session boundary because the shared block spacing and the header's remaining bottom margin still opened below the sticky clamp; the split rule now zeroes every header margin and drops the last content block's bottom margin, and the merge sidecar bootstrap injects both rules so pre-fix pages are repaired without re-exporting their HTML. The header itself is now a neutral theme-token surface (title `--fg` on `--bg`) that reads consistently in light, dark and auto themes with accent colour reserved for the identity marks (thick top border and left band), it gains a 2 px gap below in the non-split flow, a click-to-collapse chevron with `aria-expanded` (no persistence, every session starts expanded) and a muted "N block" count badge filled as each sidecar mounts, with unit tests written first and live proofs in a real Chrome asserting the pane top is always covered by a header across a real 111-session merged fixture and the chevron, aria and badge behaviour end to end ([flush fix](https://github.com/pqant/claude-continuity/commit/1e5ad60), [redesign](https://github.com/pqant/claude-continuity/commit/964048a)).
- **2026-11-30**: No more half-clipped text at session boundaries in the split merged view (issue #118). The sticky session header kept the 30 px top margin shared with the non-split view, and a sticky element is confined to its own section, so the incoming header arrived 30 px late and the trailing block of the previous session stayed painted at the top of the pane (measured 25 to 31 px window); the split rule now stacks headers flush (`margin:0 0 8px`) with the boundary separation carried by each header's accent top border and opaque tint, the non-split view keeps its roomy spacing because nothing is sticky there, and pages exported before the fix are repaired by a late `ccStickyFix` style injection carried in the merge sidecar instead of re-exporting their HTML, with two tests written first and a live proof in a real Chrome scanning every scroll step of a real two-session split fixture and asserting the pane top is always covered by a session header ([commit](https://github.com/pqant/claude-continuity/commit/8387009)).
## How it works

The whole flow in one picture: the automatic session loop, the optional
watchdog, and the opt-in notifications:

<img src="docs/diagrams/flow.light.anime.en.gif#gh-light-mode-only" width="800" alt="cc-continuity flow">
<img src="docs/diagrams/flow.dark.anime.en.gif#gh-dark-mode-only" width="800" alt="cc-continuity flow">

The live look of the status line itself, every frame drawn by the real
renderer: the context-usage segment sweeping, then the rotation handoff
moments and the fresh successor session.

![Animated cc-continuity status line: the context-usage percentage segment with a shimmer sweep, then the rotation moments HANDOFF! and ROTATING as a fresh session takes over](docs/assets/cc40-statusline-rotation.gif)

## Demo

A full recorded run: `install` → five chained sessions → four context
rotations → a completed task, captured end to end. It is a long,
video-style GIF, so it is offered as a download rather than embedded
in the page:

- [demo-high-res.gif](https://github.com/pqant/claude-continuity/releases/download/v0.1.1/demo-high-res.gif) - 896x1920, 20 fps (~20 MB)
- [demo-low-res.gif](https://github.com/pqant/claude-continuity/releases/download/v0.1.1/demo-low-res.gif) - 700x1500, 12 fps (~12 MB)

The demo itself is recorded by
[`tools/demo_gif.sh`](tools/demo_gif.sh) (it needs a local-model
endpoint in `ANTHROPIC_*` env); the cut list and the pipeline that
turned the recording into the GIFs are in
[`tools/demo_segments.txt`](tools/demo_segments.txt) and
[`tools/gif_from_video.sh`](tools/gif_from_video.sh).

## Requirements

- macOS, or Windows 10/11 with WSL (see **Windows (via WSL)**)
- Python ≥ 3.11 (standard library only at runtime)
- tmux and curl on PATH; zsh on macOS (bash is fine on WSL)
- Claude Code ≥ 2.1.209

To verify your setup: `cc-continuity doctor` checks the Claude Code
version, and the WSL e2e script
([`tools/e2e_wsl.sh`](tools/e2e_wsl.sh)) exercises the rotation/hook
path end to end.

## Windows (via WSL)

cc-continuity runs inside a Windows Subsystem for Linux distro: the
Linux side is unchanged: same rotation, same watchdog, same ntfy
pushes, and only the daemon hosting differs. Where macOS uses
launchd, the distro uses a detached tmux session (default) or systemd
user units (WSL 2 with systemd enabled), plus one optional Windows
logon task so the daemons come back when the WSL VM restarts.

- **WSL 2 recommended; WSL 1 works too** (minus the systemd option).
- **Ubuntu 24.04 recommended**; Ubuntu 22.04 works with `python3.11`
  from deadsnakes.
- **Native Windows is out of scope**; the distro is the runtime.

Full guide (requirements, install, watchdog, autostart,
troubleshooting): [`docs/WINDOWS.md`](docs/WINDOWS.md). An end-to-end
test for the WSL install lives in [`tools/e2e_wsl.sh`](tools/e2e_wsl.sh).

## Quick start

From Git:

```bash
git clone https://github.com/pqant/claude-continuity
cd claude-continuity
python3 -m cc_continuity.cli install --window 262144
exec zsh                 # reload the shell (claude() wrapper)
cc-continuity doctor     # everything should be green
```

From PyPI (recommended: `pipx`, the standard way to install Python CLIs):

```bash
pipx install cc-continuity          # or: uv tool install cc-continuity
cc-continuity install
exec zsh
cc-continuity doctor
```

Plain `pip install cc-continuity` also works inside a venv or when
embedding it as a library; `pipx`/`uv tool` put the CLI on PATH without
touching your Python environment.

On Windows (WSL) the same steps run inside the distro (bash as the
login shell); the full WSL guide is [`docs/WINDOWS.md`](docs/WINDOWS.md).

The installer touches (all as identifiable managed blocks, all reversible
via `cc-continuity uninstall`): hooks + status line in
`~/.claude/settings.json`, a managed block in `~/.claude/CLAUDE.md`, the
`claude()` wrapper in `~/.zshrc`, seven `/continuity-*` skills, the
`cc-continuity` launcher on PATH, and the app copy in
`~/.claude-continuity/app/`. A timestamped backup of
`settings.json` is written before any merge.

## Daily use

```bash
cd ~/anything
claude                 # auto-tmux, session named <project>-001
```

Watch the status line: the context ratio climbs (default thresholds
**55% warn → 62% rotate → 72% hard ceiling**). Rotation is zero-touch
(quick-start list above). After a crash, sleep, or reboot: just run
`claude` in the project and say "continue".

Chaining a third-party status line such as [claude-hud](https://github.com/)?
cc-continuity registers `~/.claude-continuity` as an additional directory,
and claude-hud 0.15.4+ renders every additional directory inline after the
project name, so you see an extra `+.claude-continuity` segment. Hide it by
setting `{"display": {"showAddedDirs": false}}` in
`~/.claude/plugins/claude-hud/config.json`; `cc-continuity doctor` prints
that exact hint when it detects the combination (issue #85).

In-session commands: `/continuity-status`, `/continuity-checkpoint`,
`/continuity-rotate`, `/continuity-off` / `/continuity-on`,
`/continuity-history`. Full CLI reference: `docs/USAGE.md`.

## Configuration

Global: `~/.claude-continuity/config.json`, start from
`config.example.json` (all keys, placeholder values). Per-project
override: `.claude/continuity.json` (e.g. `{"enabled": false}` to opt one
project out). `CC_CONTINUITY=0` disables everything for one launch.

## Notifications (ntfy, opt-in)

cc-continuity can push lifecycle events to any ntfy-compatible server, so
you can watch long unattended runs from your phone:

```bash
cc-continuity configure --ntfy https://ntfy.sh/your-topic   # or at install: --ntfy <url>
cc-continuity configure --ntfy off
```

`cc-continuity doctor` sends a test message to verify the endpoint.

| Event | Title | Meaning |
|---|---|---|
| start | `▶ session started` | a session registered itself (first hook or resume claim) |
| warn | `⚠ context warning` | ratio crossed the warning threshold |
| pending | `◆ rotation pending` | ratio crossed the hard threshold; rotates at turn end |
| verified | `✓ handoff written & verified` | checkpoint finalized, sha256 verified |
| complete | `🔄 rotation complete` | the successor session is running |
| resumed | `↻ resumed` | successor consumed the checkpoint |
| blocked | `🛑 BLOCKED, waiting for you` | agent hit a needs-human point (urgent) |
| done | `✅ task complete` | agent finished the task you gave it |
| error | `✗ … failed` | a lifecycle step failed (urgent) |
| end | `■ session ended` | SessionEnd (rotation, /clear, or close) |

**Privacy:** a push is a title + a body of at most 200 characters
containing only the project slug, session number, context ratio, a short
reason/summary you control, and the hostname. No file contents, no
prompts, no secrets; recorded text is secret-redacted on the way out.
Messages only ever go to the endpoint YOU configure, and only when
`notify_enabled` is on.

## Unattended mode (opt-in)

> **⚠️ Loud warning:** `launch --unattended` (or
> `config.json: "unattended": true` for a whole project) spawns the
> session with `claude --dangerously-skip-permissions`: the agent edits
> files and runs commands **without per-action approval**. Use it only
> on machines/projects you trust with that. The `needs-human` mechanism
> (below) is a signal the agent sends, not a permission boundary: it
> enforces and blocks nothing. The default mode is unchanged; nothing
> skips permissions unless you opt in.

```bash
claude --unattended            # via the zsh wrapper (one launch)
cc-continuity launch --unattended
cc-continuity configure --unattended    # project setting (whole chain)
```

Because a rotation is a `/clear` inside the same process, one flag (or
one project setting) carries the entire rotation chain: every successor
session stays unattended.

## When it blocks on you

The agent signals you when it cannot safely continue (a
destructive/irreversible operation, an ambiguous requirement, the same
fix failing three times):

```bash
cc-continuity signal needs-human "<short reason>"
```

That pushes an **urgent** notification and marks the status line
`⛔ BLOCKED` (machine-side truth, visible on any later attach). Remote
in to the pane, reply in the session; the block clears on your next
prompt. On completion the agent runs:

```bash
cc-continuity signal done "<one-line summary>"
```

## Watchdog (opt-in)

A daemon that keeps long runs recoverable (launchd on macOS; a tmux
session or systemd user unit on WSL): a health probe for
your model server (2-fail debounce), per-session liveness classification,
a bounded nudge state machine (the session is told WHY its turn stopped),
an exit-hang killer, frozen-turn escalation, and optional auto
power-cycle of the box + a log digest relayed into the active session.
Off by default; the health URL is yours to supply. Details:
`docs/WATCHDOG.md`.

## Lanes (opt-in)

**Opt-in.** Lanes change nothing until you set `"lanes_enabled": true` in that
project's `.claude/continuity.json`. The flag is project-scoped and fail-closed
(only a real boolean `true` opens the feature). The tool never persists the
flag into the global config: every config save (install, configure, uninstall)
drops the key from `~/.claude-continuity/config.json`, so it lives only in
project files. (The 0.3.90 installer materialized the default `false` there by
mistake; any save from 0.3.91 on cleans it up. Until then a stale global key
is still honored as a read layer, and doctor reports which layer supplied the
value.) With the
flag off, behavior is byte-identical to the pre-lane build. Two kill switches
let you stop it fast: the environment variable `CC_CONTINUITY_LANES=0` for new
sessions, and the file `~/.claude-continuity/LANES_OFF`, which keeps even
already-running sessions out of the lane code from their next hook call.

A **lane** is one workstream capsule for a single repo: a local git clone of the
repo with a directory-default-deny sparse checkout (the code side), plus a data
root that receives every workstream-state write (notes, artifacts, transcript
copies, memories). The clone never holds notes; the data root never holds code.
Lanes let several workstream tasks run in parallel on one repo without touching
the main checkout (a lane session is guarded by deny rules against it), without
cross-talk between lanes, and without polluting the parent project's memory
buckets.

Run the commands inside the source repo, or from any directory:

```bash
cc-continuity lane add <slug>       # create the capsule at ~/.cc-lanes/<repo>/<repo>-<slug>
cc-continuity lane list             # lanes of this repo + the effective flag layer
cc-continuity lane suspend <slug>   # explicit checkpoint: id + transcript copy
cc-continuity lane resume <slug>    # reopen by id (transcript ladder, ends by id)
cc-continuity lane sync <slug>      # explicit code sync (fetch + merge --ff-only)
cc-continuity lane push <slug>      # reviewed hand-off: diff, ask once, merge into source
cc-continuity lane delete <slug>    # one-command removal of a test/throwaway lane
```

A slug is lowercase `[a-z0-9-]`, at most 22 characters, and starts and ends
with a letter. `lane add` pins the capsule to a base commit (`--base`, default
HEAD) and there is no auto-sync: `lane sync` applies upstream commits only when
you ask, and only when the capsule carries no clone-side commits to lose. Slugs
are never reused after a collision; mint a fresh `<slug>-retry-<letter>`
instead.

A lane is addressable from anywhere: when the current directory's repo does
not own the slug, `suspend`, `resume`, `sync`, `push` and `delete` look it up
in the global lane store, cd internally onto the capsule (the same code path a
capsule invocation runs) and print the resolved repo and capsule. A slug held
by two repos refuses with both listed, and `--repo <name>` picks one (also
available on `lane list`); unknown slugs keep the same error, and `lane add`
still creates only from inside its source repo.

Closing a lane session is booked automatically: the SessionEnd path copies the
raw transcript into the capsule's data root and records the session id into
`meta.json`, so `lane resume` after a normal close reopens the last session by
id without an explicit suspend. `lane suspend` remains available as an explicit
checkpoint before a planned pause.

Lane work reaches the source repo only through `lane push <slug>`: the command
prints the scoped `merge-base..lane/<slug>` diff and its commit list, asks one
explicit yes/no, and merges only on yes. It refuses while the main checkout is
dirty beyond pre-declared local excludes (the tool's own project flag file),
aborts a conflicting merge after listing the files so the checkout stays
byte-identical, and never consumes the lane branch, so a declined or conflicted
push can simply be run again.

Test and throwaway lanes are removed with `lane delete <slug>`: it refuses while
a live session sits inside the capsule and while the clone is dirty (pass
`--force` to discard uncommitted or untracked files), then removes the clone
together with its clone-local branch and the data root including `artifacts/`,
rebuilds the surviving lanes' Read denies, and prints exactly what was removed.

| Surface | Where it lives | Isolation |
|---|---|---|
| Code | capsule clone `~/.cc-lanes/<repo>/<repo>-<slug>` (branch `lane/<slug>`) | per lane |
| Workstream state (notes, artifacts, memories) | data root `~/.claude-continuity/lanes/<repo>/<slug>/`, versioned in its own `work/` git repo | per lane |
| Transcripts | copied into the data root's `transcripts/` when a lane session closes | per lane |
| claude-mem search bucket | project name `<repo>-<slug>` (the capsule's directory name verbatim) | per lane; a guard hook rejects searches into other buckets |
| Main checkout | the source repo | read-only: lane sessions deny-rule against it |
| CC user settings, global config | `~/.claude`, `~/.claude-continuity` | never written; `doctor` only warns |

Lane launches purge only the claude-mem keys from the MCP needs-auth cache
(`~/.claude/mcp-needs-auth-cache.json`) so the memory plugin reconnects into
the lane's own bucket; entries of every other server carry over verbatim and a
missing cache file is never created. `cc-continuity doctor` additionally warns
while a transcript retention shorter than ten years (`cleanupPeriodDays`) or a
flipped claude-mem project name source could lose lane data.

**Known limitation: MCP needs-auth marks.** When a session exits, Claude Code
2.1.209 marks some MCP servers (claude-mem included) as needing auth in
`~/.claude/mcp-needs-auth-cache.json`, and a marked server is then silently
skipped at the next launch. cc-continuity clears those marks with a targeted
purge that removes only the claude-mem keys, and it does so only in projects
that set `lanes_enabled`: at launches from the main checkout or from a lane
capsule, and at lane session exits. Projects without the flag are never
touched, and entries of every other server always carry over verbatim. The
marks carry no expiry today (measured on 2.1.209: no TTL check around the
skip path); whether newer Claude Code versions change this behavior is an
open follow-up.

## Security

Read `SECURITY.md` before installing. It states the trust model: what
code runs with your rights, what the installer merges and how it
uninstalls, and what data ever leaves the machine.

## Limitations

See `LIMITATIONS.md` (an honest list).

## Development

```bash
python3 -m pytest -q     # unit + contract tests
```

Tests redirect all state through `CC_CONTINUITY_HOME` (a temp dir) and
use throwaway git repos; they never touch the real
`~/.claude-continuity` or `~/.claude`. Architecture:
`docs/ARCHITECTURE.md`.

## License

MIT, see `LICENSE`.
