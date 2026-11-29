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

- **2026-11-29**: The merged document is now the default view. Opening a transcript lands straight in the continuous all-sessions reading view (the "Merge all sessions" checkbox renders checked and the merged document builds on load), unchecking still restores the original single-session view and the session switcher stays the escape hatch; session boundaries became unmistakable modern dividers, each header pinned to the top of its pane while that session scrolls (sticky, split mode) with a soft accent-tinted background, an accent-colored bolder title and a 3 px accent top border sitting on top of the existing left band and content stripe, and the page badge gained an explicit stacking level so it never hides behind the sticky header; and clicking an image chip inside a merged session now opens exactly its own session's gallery image at the right index (the merge also namespaces the chips' data-g and each sidecar now carries its own galleries, so lookups can no longer fall through to the hidden original export), with four tests written first and a live proof in a real Chrome asserting the merged document on a plain open (no hash), sticky header geometry with the accent tint and top border under zoom, badge stacking above the header and the right-image chip click ([commit](https://github.com/pqant/claude-continuity/commit/4d31c0a)).
- **2026-11-29**: Merged session headers now span the full row. The base heading rule caps h2 at max-content for the chip look the single-session view uses, so the "session-N ... (cp-N)" block inside the merged document shrank to the width of its text and the accent band and per-session stripe looked cut off; the merged rule now overrides that with width:auto;display:block, so every session header fills its pane in both split and non-split layouts, the accent band stays pinned at the left edge of the full-width header and each session reads as a clean full-width divider, with everything else in the viewer untouched, one test written first and a live proof in a real Chrome asserting each header box reaches its pane width alongside the split, palette, badge and toggle assertions ([commit](https://github.com/pqant/claude-continuity/commit/8ec8311)).
- **2026-11-29**: The merged document now honors the split view and colors every session. Checking "Merge all sessions" with the 2-column box on builds the merged document as two side-by-side panes (75% zoom, independent scrolling, the global-sequence page badge), sessions are distributed by count with the newer half on the left, lazily mounted sections are observed with the pane as root so they still load below a pane's fold, toggling 2-column while merged re-lays out the document, each session keeps a stable accent color from its number modulo 4 (a palette defined for light, dark and auto, carried by the header band and a content stripe) so you can see at a glance which session you are in, and the "loading..." placeholder now disappears when content mounts, with six tests written first and a live proof in a real Chrome asserting the two-pane distribution, in-pane lazy mount, exact light and dark accent colors, the badge and the toggle ([commit](https://github.com/pqant/claude-continuity/commit/b1c70f0)).
- **2026-11-29**: The transcript viewer gained a "Merge all sessions" checkbox: checking it renders every session of the project as one continuous document, newest first, each session preceded by a clean header block (label plus checkpoint number), so a reader can become aware of everything in one place. Each export now also writes a small sidecar carrying its rendered flow, sections mount lazily through an IntersectionObserver so projects with hundreds of exports stay responsive, embedded ids are namespaced per session so same-numbered elements cannot collide, unchecking restores the original single-session view exactly, the session switcher clears the merge and `#merge` deep-links straight into the merged document, with six tests written first and a live proof in a real Chrome asserting DESC headers, filled sections and the hidden original ([commit](https://github.com/pqant/claude-continuity/commit/46e4ffe)).
- **2026-11-29**: Rotation no longer jumps the session index when an abandoned-startup orphan holds the next number. A plain claude startup that Claude Code native auto-resume abandons seconds later left an ACTIVE record with no conversation, no successor and a silent sid, and the next rotation skipped it and minted a fresh index, because the only liveness proof available (the recorded tmux pane) is structurally blind here: the orphan shares its pane with the claimant itself. The proof is now one direct invariant instead of a growing checklist of indirect signs: a record that never talked (no user prompt in its ledger) and never reports liveness (its statusline metric absent or silent for 10+ minutes) is reused at its own index, minting is only legal when no such record exists, a live session stays protected by its own fresh metric, the attached-then-killed adoption keeps its unchanged pane-dead path, and a fence test now sweeps the project after every claim and fails if any unclaimed empty and silent record survives, with four tests written first ([commit](https://github.com/pqant/claude-continuity/commit/86278e2)).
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
