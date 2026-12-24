# Changelog

All notable changes to cc-continuity are documented here.

## [0.3.97] - 2026-12-24

### Added

- The watchdog now watches the smart plug itself (issue #127). When the DGX dropped on 21 Dec while the Kasa plug was off the network at the same time, the auto power-cycle chain ended in `power_cycle_failed:plug unreachable` as a log-only line: a successful cycle pushes `dgx_power_cycle`, a failed one pushed nothing, so the recovery chain degraded silently. On every tick, only when `power_plug_ip` is configured, the daemon TCP-connect-probes the plug's own port (2 s timeout, no protocol exchange - the handshake is the answer; the localhost daemon is not the probe target, since KeepAlive keeps the daemon while the relay can be gone). The surface is edge-triggered: the first unreachable reading pushes the new `plug_down` event (urgent) and the return pushes `plug_up` (high), never more than once per transition (push-storm rule), with the edge state riding the tick context (crash-reset acceptable). The probe sits next to `probe_health` as `probe_plug_reachable(cfg)` and is injectable through `TickCtx.plug_probe` like every other I/O boundary (P10-D12: never raises). Six tests were written first: the DOWN edge pushes once, no re-push while down, the UP edge pushes once, no probe at all without a configured plug IP, and the two new push templates (exact strings plus body cap).

## [0.3.96] - 2026-12-20

### Added

- The lane seal is now project-driven. The repo's own `.claude/continuity.json` may carry `lane_seal_deny` / `lane_seal_keep` / `lane_bash_allow` / `lane_skill_off`, and each key that is present REPLACES only its own dimension of the seal `lane add` writes into the capsule (the sparse-checkout deny directories and kept files, plus the settings' Bash allows and skill overrides); a missing or malformed key keeps the shipped default, fail-closed. `meta.json` records the effective lists, so `lane sync` keeps re-applying the lists the capsule was built with and capsules created by earlier builds are untouched. Three tests accompany this, written first against the constant-based seal (flag-driven sparse/meta/settings, per-dimension replacement, shipped-default purity).

### Changed

- The shipped seal default is now generic: memory/ (except an allowlist), docs/local_mem/, notes/, drafts/, data/, output/, results/, reports/, with no kept files, no Bash allows and no skill overrides. It no longer encodes any particular project's file layout or toolchain, which is the project flag's job. Lane doc wording, test fixtures and code comments were generalized to match.

## [0.3.95] - 2026-12-07

### Added

- Lane commands now resolve `<slug>` from any working directory (issue #123). slug -> lane is a globally stored fact - each lane's `meta.json` carries `repo`, `clone_path` and `data_root` - yet the commands derived the repo from the current directory, so running from an unrelated dir failed with "no lane '<slug>' for repo '<cwd-derived-name>'". When the cwd-derived lookup misses, one resolver now scans `~/.claude-continuity/lanes/*/<slug>/meta.json`: exactly one match makes the command internally cd onto that lane and run the EXACT code path a capsule invocation runs (there is no second foreign-cwd code path), printing the resolved repo and capsule so the operator sees where it ran; the same slug in two repos refuses with both repos listed, and the new `--repo <name>` (on the slug subcommands and `lane list`) picks one. Unknown slugs keep the current error message unchanged and in-tree behavior is untouched. The opt-in gate follows the same internal cd: from an unrelated directory `lanes_enabled` is re-evaluated at the lane's own source repo, while `lane add` stays excluded (it creates from cwd, never from afar). Twelve tests accompany this, ten written first against the failing resolver (foreign-dir suspend/sync/resume/push/delete on a unique slug, the capsule-directory entry point proving byte-identical behavior, the ambiguity refusal that lists both repos and runs nothing, `--repo` disambiguation, and the CLI where-line and gate behavior), two pinning the unchanged zero-match error and the still-standing disabled refusal.

## [0.3.94] - 2026-12-07

### Added

- `lane push <slug>` performs the reviewed hand-off from a lane to the source repo as one command (issue #122). `lane sync` stayed pull-only by design (the source is the shared base for every lane and the main session's live checkout), so the push direction used to be manual work in the main checkout; the same command now shows the scoped `merge-base..lane/<slug>` diff with its commit list, asks one explicit yes/no, and merges only on yes. Guards: the main checkout must be clean beyond pre-declared local excludes (the tool's own project flag file) before anything runs, a refusal names the offending files; on a conflict the file list is printed and the merge is aborted so the main checkout stays byte-identical (the dirty gate makes the abort a complete restore); the lane branch is never consumed - a declined or conflicted push leaves both sides untouched and can simply be run again. With no lane commits ahead of the main checkout nothing is even asked. Six tests were written first: confirm-yes merge preserving the lane branch, nothing-to-push without a prompt, declined push leaving main untouched, conflict refusal with byte-identical restore, dirty-main refusal before the prompt, and the CLI stdin gate.

## [0.3.93] - 2026-12-07

### Added

- `lane delete <slug>` removes a lane capsule in one command (issue #125). Test and throwaway lanes previously had to be removed by hand: the clone under `~/.cc-lanes/`, the data root under `~/.claude-continuity/lanes/`, and the local branch. The new subcommand is gated by the same project-layer `lanes_enabled` flag as its siblings. It refuses while a live claude process sits inside the capsule (the same quiescence rule as `lane add` and `lane resume`, never bypassed even by `--force`), and a dirty clone (uncommitted or untracked files, ignored files excluded) refuses unless `--force` discards the work. On success it removes the clone, which owns the local branch (`lane/<slug>` was checked out inside the clone only and never pushed to the source), and the data root including `artifacts/`, then rebuilds the two-way Read denies of the surviving lanes from the same deterministic template and prints exactly what was removed (paths plus branch name) for the operator's audit. The claude-mem rows of the lane bucket are out of scope for v1: the memory system stays sealed. Six tests were written first: clean removal plus immediate slug reuse through the collision guard, dirty refusal pointing at `--force`, `--force` on a dirty clone, the live guard outranking `--force`, unknown slug with the shared error shape, and the surviving sibling losing the dead lane's Read quartet while keeping its own seal.

## [0.3.92] - 2026-12-07

### Added

- `lane suspend` is now fully optional (issue #124). The SessionEnd lane path already copied the raw transcript into the capsule's data root; after a successful copy it also records the closing session id into `meta.json`, exactly as `lane suspend` writes it. A `lane resume` after a normal close therefore starts at the transcript ladder's first rung (`meta.session_id`) without a project.json scan and without ever calling suspend. Suspend keeps working as the explicit checkpoint: it stays valid before a planned pause, and the copy-failure path records nothing (a missing source stays the documented reported no-op). With `lanes_enabled` off the behavior remains byte-identical. Four tests were written first: close records the id, close without a successful copy records no usable id, flag-off leaves the capsule meta untouched, and close-then-resume-without-suspend reopens by id through the normal lane launch path with the data-root copy restored to the exact canonical path.

## [0.3.91] - 2026-12-06

### Fixed

- The installer no longer materializes `lanes_enabled` into the global config file. The install-time write seeded `config.DEFAULTS` into `~/.claude-continuity/config.json`, which put `"lanes_enabled": false` on disk there and contradicted the documented promise that the tool never writes the flag into the global config. Every global config save (install, configure, uninstall) now drops the key, so a stale entry left behind by 0.3.90 is cleaned on the next save. Read behavior is unchanged: a stale global key is still honored as a read layer until it is dropped, `doctor` keeps reporting which layer supplied the value, and the only canonical place to set the flag remains the project's `.claude/continuity.json`. Five tests were written first (install never writes it; install, configure and uninstall saves drop it while keeping other user keys).

## [0.3.90] - 2026-12-06

### Added

- Lane capsules (opt-in, off by default): `cc-continuity lane add/list/suspend/resume/sync` create per-workstream capsules for one repo. A capsule is a local git clone pinned to the base commit with a directory-default-deny sparse checkout (the code side, branch `lane/<slug>`), plus a data root under `~/.claude-continuity/lanes/<repo>/<slug>/` that receives every workstream-state write (notes, artifacts, transcript copies, memories) and carries its own `work/` git repo. The feature opens only through the fail-closed, project-scoped `lanes_enabled` flag (real boolean `true` in the project's `.claude/continuity.json`) and has two kill switches (`CC_CONTINUITY_LANES=0` for new sessions, the `~/.claude-continuity/LANES_OFF` file for running ones); with the flag off the behavior is byte-identical to the pre-lane build and `lane` subcommands print a single refusal line. Sealed behaviors: the SessionEnd hook copies the raw transcript into the lane's `transcripts/` dir (payload `transcript_path` first, plus a canonical fallback computed with Claude Code's own project-dir normalization, dots included, atomic replace), a PreToolUse guard rejects claude-mem search calls that do not address the lane's own bucket (`<repo>-<slug>`) and the lane's deny rules also block reads of a sibling lane's Claude Code transcript dir, `lane resume` walks the transcript ladder and always reopens by session id through the normal lane launch path with capsule settings and pane environment included (restoring the data-root copy to the exact canonical path when needed, and saying so explicitly before falling back to the handoff), and `lane sync` is the only code sync (fetch + `merge --ff-only`, sparse re-applied, recorded in `meta.json`). Launches inside a lanes-enabled project (main checkout or capsule), paneless rotation successors, and lane session exits all purge only the claude-mem keys from the MCP needs-auth cache: other servers' entries carry over verbatim, a missing file is never created, and unparseable content is left untouched. `doctor` prints the effective flag and its layer and warns while `cleanupPeriodDays` under the retention horizon or a flipped claude-mem project name source could lose lane data. Usage and the isolation matrix live in the README's Lanes section.

## [0.3.89] - 2026-12-01

### Fixed

- The What's new entries in the README that still linked their pre-maintenance commit hashes now resolve to their canonical commits.

## [0.3.88] - 2026-11-30

### Fixed

- Split merged view session headers now hand off completely flush (issue #118 follow-up). The shared block spacing (`.block` `margin:10px 0`) and the remaining 8 px header bottom margin still exposed a roughly 10 px sliver (previous block tail plus gap) above the incoming sticky header at each session boundary. The split rule now zeroes every header margin (`margin:0`) and drops the last content block's bottom margin (`main.merge.split .ccin>.block:last-of-type{margin-bottom:0}`, last-of-type because gallery divs are later siblings inside the section content); boundary separation is carried by the accent top border and the opaque header background. The merge sidecar `ccStickyFix` bootstrap injects both rules, so pages exported before the fix are repaired without re-exporting their HTML.

### Added

- Merged session headers are redesigned per the approved variant A (issue #119): a neutral theme-token surface (title `--fg` on `--bg`) that stays consistent across light, dark and auto themes, with accent colour identity-only in the thick top border and the left band, a 2 px reading gap below the header in the non-split flow (the split flush handoff from issue #118 stays 0), a click-to-collapse chevron with `aria-expanded` that hides and shows the session content (no persistence, every session starts expanded), and a muted `N block` badge filled when the session's sidecar mounts. The live probe drives a real Chrome over a real multi-session merged fixture asserting initial all-expanded state, chevron visibility toggle, aria-expanded flips and badge text.

## [0.3.87] - 2026-11-30

### Fixed

- Session boundaries in the split merged view no longer flash a half-clipped line of text above the incoming session header (issue #118). `main.merge.split .sesshd` was sticky but kept the shared `margin:30px 0 8px`, and a sticky element is confined to its own section: each header arrived 30 px late while scrolling toward `top:0`, so the trailing block of the previous section stayed painted at the top of the pane (measured 25 to 31 px window). The split rule now zeroes the top margin (`margin:0 0 8px`) for a flush stack (the iOS contacts header handoff pattern), and the visual separation at each boundary is carried by the header's accent top border plus its opaque tint background. The non-split merged view keeps the roomy 30 px spacing because nothing is sticky there. Pages exported before this fix keep their old inline CSS, so the merge sidecar now also injects the same override late as a `ccStickyFix` style element (after the `__ccMergePut` call, idempotent via its element id), repairing existing pages without re-exporting their HTML. Two unit tests were written first (the flush-stack CSS rule and the sidecar bootstrap tokens), and the live proof drives a real Chrome over a real two-session split fixture, scanning every scroll step and asserting the pane-top point always lands on a session header while no header floats in the arrival window.

## [0.3.86] - 2026-11-30

### Fixed

- Images attached during skill invocations are no longer dropped from the transcript export (issue #117). Claude Code writes such a paste as an `isMeta` user sibling that carries the base64 image AND the `Base directory for this skill:` line in one record; the noise-prefix filter in `parse_conversation` continued past the whole record before using the image it had already collected, so the base64 bytes vanished with the noise text and the chip was left as a dead "could not be embedded" placeholder (the path-only sibling cannot embed either once the `image-cache` file is pruned). The noise text still drops, but the collected image now survives into the existing chip path (numbered thumbnail plus lightbox gallery) and the path-only sibling folds into the live chip via the issue #59 guard. Two tests were written first (noise record keeps its image, sibling folds into the live chip), and the live proof drives a real Chrome over a real session export asserting the merged-view chip click opens the lightbox with a `data:image` source.

## [0.3.85] - 2026-11-30

### Fixed

- The blink poller and the progress-pane animator no longer exhaust WindowServer's Mach port space (issue #115, live incident 2026-11-29). Since the Dock bounce re-fire (#61) and the frontmost-app gate on the tty probe (#62), every ~1 s tick launched one to two `osascript` processes per poller; each launch registers with WindowServer as an application and leaves a port behind, so after roughly 40 h of uptime the kernel killed WindowServer with exit reason namespace 30 (`OS_REASON_PORT_SPACE`, code `0xc40000000004aaaa`, no crash report) and loginwindow logged the user out on the spot. This looked like a nightly reboot: it hit on 2026-11-18, -21, -24, -26, -28 and -29, and WindowServer's uptime at the last death (157,277 s at ~2 launches/s ≈ 314k launches) matches the exhaustion point. Both probes now run behind a shared adaptive cache: the TTL is 1 s while the answer is changing and grows to 30 s while it stays the same (unchanged seconds / 20, clamped), so an unattended machine costs about two launches a minute instead of about two a second, and the tty probe reuses the cached frontmost-app answer instead of launching its own. `AppBounce` skips the probe entirely while no blinker has an armed bounce, and restarts its edge state unobserved so a later arm never fires blind. Four tests were written: cache hit inside the minimum TTL, backoff during a simulated idle hour with a return to the 1 s cadence on change, a single app probe shared by the tty probe, and no probe while nothing is armed.

- The Search box stopped working in the merged view the moment the merged view became the default (issue #116). The viewer script cached `blocks=[...document.querySelectorAll('.block')]` at page load, but the merged document is built after load and its sections are lazy-mounted from `.content.js` sidecars, so the cache never contained a single merged block and every mark landed in the hidden original export (`display:none`): the stats line counted matches while the reader saw no highlights. The search run now resolves its target at call time with `activeMain()` and queries `.block` nodes per run; when a query of two or more characters is active in merged mode it first mounts every pending placeholder (so "marks all matches" covers content not yet scrolled into view), and each completed mount schedules a debounced re-mark so sections mounted by scrolling get marked as well. Three tests were written first (no load-time cache feeding the run, mount-all before marking, re-mark hook after mount), and the live proof drives a real Chrome over a freshly exported two-session fixture asserting marks and their visibility inside `main.merge`, the stats line and the unmerged fallback.

## [0.3.84] - 2026-11-29

### Added

- The merged document is now the default view and its session boundaries are unmistakable (issues #112 and #114, follow-ups to #109 and #110). The "Merge all sessions" checkbox renders checked and the merged all-sessions document builds automatically on load, so a reader lands straight in the continuous reading view (unchecking still restores the original single-session view, and the session switcher still opens any single session as its own page). Each merged session header is now a prominent modern divider: it stays pinned to the top of its pane while that session scrolls (sticky, split mode), so the reader always sees which session they are in; its background carries a soft tint of the session's accent (new `--accbg0-3` tokens defined in all three theme blocks), its title is accent-colored and bolder, and a 3 px accent border runs along its top, on top of the existing left band and content stripe. The page badge gained an explicit stacking level so it always stays above the sticky header. Four tests were written first (checkbox renders checked and init builds when checked, chips get the gallery namespace, the sidecar carries its own galleries, and the header is sticky with accent tint/border and an above-header badge), and the live proof drives a real Chrome over a seeded two-session fixture asserting the merged document exists on a plain open (no hash), each header's computed position is sticky with the accent tint and top border under zoom, the badge stacks above it, and clicking a merged image chip opens exactly its own session's gallery image.

### Fixed

- Clicking an image chip inside the merged document could open an image from a different session (issue #113). Two causes compounded: the merge namespaced element ids with the `s<nnn>-` prefix but left the chips' `data-g` pointing at the bare gallery id, so `getElementById` resolved to the hidden original export's gallery; and the per-export sidecar carried only the rendered sections, never the `.lbg` gallery divs themselves, so a merged session had no gallery of its own to resolve to at all (which is why the lookup always fell through to the original export and showed its image). The merge now rewrites `data-g` with the same prefix and the sidecar carries each export's own galleries, so a chip always opens the right image at the right index in its own session.

## [0.3.83] - 2026-11-29

### Fixed

- Merged session headers now span the full width of their pane row (issue #111, follow-up to #110). The base heading rule caps `h2` at `max-content` to keep the chip look the single-session view uses, so the "session-N ... (cp-N)" block inside the merged document shrank to the width of its text and the colored accent band and per-session stripe looked cut off. The merged rule now overrides that with `width:auto;display:block`, so every session header fills its pane in both split and non-split layouts, the accent band stays pinned at the left edge of the full-width header, and each session reads as a clean full-width divider between sections. One test was written first (the merged `.sesshd` rule carries `width:auto` and `display:block`); the live proof drives a real Chrome over a seeded two-session merged export and asserts each header box reaches its pane width (header `offsetWidth` against the pane `clientWidth`, 2 px tolerance) alongside the existing split, palette, badge and toggle assertions.

## [0.3.82] - 2026-11-29

### Added

- The merged document now honors the split view and colors every session (issue #110, follow-up to #109). Checking "Merge all sessions" while the 2-column box is on builds the merged document as two side-by-side panes that mirror the single-session split view (75% zoom, independent scrolling, the pinned page badge keeping its global sequence), so the reading layout the reader chose survives the merge. Sessions are distributed by count, the newer half to the left pane and the older half to the right, which also keeps the DESC reading order when the same two panes stack in non-split mode; lazily mounted content is observed with the pane itself as the IntersectionObserver root, so sections below a pane's fold still load (a viewport root would never intersect them), and toggling the 2-column box while merged re-lays out the merged document. Each merged session keeps a stable accent color assigned from its number modulo 4 from a 4-color palette defined in all three theme blocks (light, explicit dark and auto-dark), carried by the header's left band and a thin stripe down the session content, so at a glance the reader always knows which session they are in and the same session is recognizable by the same color everywhere. While designing this it was found that the "loading..." placeholder stayed visible above the mounted content; it is now removed when a session fills. fitPanes and the badge now follow the document that is actually shown (the original or the merged one), so unchecking restores the original panes' heights and badge wiring untouched. Six tests were written first (builder pane containers and count distribution, per-pane observer root, palette tokens in every theme block with modulo keying, placeholder removal, split-toggle rewire, active-main targeting), and the live proof drives a real Chrome with the 2-column state seeded, asserting two panes with the newest session's header on the left and the older on the right, sections filling inside their panes, the exact accent colors under both explicit light and dark themes, the badge advancing on pane scroll, the toggle rewriting the merged class list, and no leftover placeholder.

## [0.3.81] - 2026-11-29

### Added

- The transcript viewer gained a "Merge all sessions" checkbox (issue #109): when checked, every session of the project renders as one continuous document, newest first, so a person reading the transcript can become aware of everything in one place. Each session section is preceded by a clean header block styled like the rest of the viewer (session label plus its checkpoint number), the order is DESC (the newest session on top, scrolling back through history), and unchecking restores the original single-session view exactly. The merge reads the existing session manifest and mounts each session's content from a new per-export sidecar (`<stem>.content.js`) that carries the same rendered chronological flow the page shows; the sidecar is injected as a script rather than fetched because a file:// export can use neither fetch nor cross-origin iframes. Sections mount lazily through an IntersectionObserver with a 600 px margin, so projects with hundreds of exports open instantly and content arrives only as the reader scrolls toward it. Ids, in-page hrefs and label-for pairs inside each embedded session are namespaced with an `s<nnn>-` prefix so two sessions carrying the same element (for example two lightbox galleries both numbered lb-0) cannot collide, sessions deduplicate by their number with the newest export winning, the session switcher clears any residual merge state, and the `#merge` deep link opens the page already merged for sharing (the checkbox is never persisted, so every normal open starts unchecked). Six tests were written first (checkbox markup, builder tokens for the DESC headers and the lazy-mount sidecar protocol, id namespacing, switcher clears merge, export writes the sidecar, and the session-number fallback from the checkpoint directory), and the live proof drives the real page in a headless Chrome through the `#merge` deep link asserting the merged document exists, the headers land newest-first, both sections report filled with their blocks mounted, the original session view is hidden and the checkbox reads checked.

## [0.3.80] - 2026-11-29

### Fixed

- Rotation no longer jumps the session index when an abandoned-startup orphan holds the next number (issue #108, live in the workshop project: a plain claude startup registered session 296 at 07:19:50Z and was abandoned two seconds later when Claude Code native auto-resume attached the pane to a different conversation; SessionEnd(reason=resume) marked it off=true but left it ACTIVE with successor unset, tool_calls 0, no JSONL and no statusline metric, and that evening the /clear claim of 295 minted 297 instead of reusing 296). try_claim had two adoption proofs, BOOTSTRAPPING-never-attached (BUG-10) and pane-probe-dead (#98), and minted whenever neither matched; the orphan's recorded pane was the very pane the claimant was running in, so the pane probe answered "alive" by construction and a checklist of indirect signs (state value, off flag, pane name) kept leaking a new orphan class with every fix. The proof is now one direct invariant instead of a checklist: a candidate that never had a conversation (no user_prompt entry in its ledger, the check the CLI repair ghost-off already uses) and whose own sid reports no liveness (statusline metric absent or silent for 10+ minutes, the probe try_reuse_stalled already trusts) is a ghost and is adopted at its own index regardless of its pane. A live session keeps reporting its statusline metric, so it can never be hijacked through the new branch, and a record that really talked is still adoptable only through the unchanged #98 pane-dead path; the counter arithmetic, the sessions list, the off-clearing adoption write, the reused/reused_dead ledger marking and the BUG-10 branch are untouched. Four tests were written first (adoption with the shared live pane, the fresh-metric guard, the talked-record guard, and a fence that sweeps the project after every claim and fails if any unclaimed empty and silent record was left behind, encoding the standing no-index-jumping directive as a machine check).

## [0.3.79] - 2026-11-28

### Fixed

- The split view no longer leaves a dead strip under the panes (issue #107, follow-up to #106 found by a user on the same samples). Both pane boxes stopped about 83 px above the viewport bottom in every header state (measured bottom y=2117 of a 2200 viewport, left and right alike). Two compounding causes: `main{padding:10px 28px 80px}` applied its 80 px page-scroll bottom padding to `main.split` as well, which makes no sense for fixed-height viewport-filling panes, and fitPanes() mixed units, subtracting the zoomed CSS paddings (pt+pb) from the screen budget, so the pane bottom landed at innerHeight - 0.25*pt - pb. `main.split` now carries its own padding-bottom of 10 px (the non-split page-scroll view keeps its 80 px) and the height mirrors the paddings through the zoom correctly: h = (innerHeight - headerHeight)/0.75 - (pt + pb). Both panes now reach the viewport bottom with only the deliberate 7.5 px gutter that mirrors the top padding, open and collapsed (measured gap 8 px), and the #106 transition re-fit keeps collapsing and re-opening exact (2680 to 2857 back to 2680 px). The header meta-row fade, the global page badge sequence, the visible-viewport page unit, the bottom clamp and every other viewer control are untouched. One test was written first (split gutter token, corrected formula tokens, old formula removed); the live proof standard was also corrected to assert the viewport bottom itself instead of self-consistency, which is how the strip had survived the #106 round.

## [0.3.78] - 2026-11-28

### Fixed

- The split-view pane height now re-fits when the header collapse animation finishes, so collapsing the top panel frees its space and re-opening does not overflow (issue #106, found by a user comparing open and collapsed screenshots). fitPanes() ran synchronously inside the header toggle handler while the header meta row (.hd) was still animating max-height over 180 ms, so it measured the mid-transition header height and nothing recomputed once the animation settled: measured in a real Chrome at a 2200 px viewport, after collapsing (settled header 42 px) the panes kept the stale 2552 px height measured at the mid-flight 196 px header and stopped at y=1963, leaving about 154 px of dead space under both panes; re-opening left them at 2785 px, overflowing the viewport by 71 px. The header now also re-runs fitPanes() on the meta-row transitionend event (guarded to the .hd target, so unrelated transitions cannot trigger it), keeping the immediate call for instant response, and the collapse/re-open pair lands both pane bottoms on the viewport bottom (2117) and restores the original open height exactly. The 180 ms fade animation is kept; page pagination, the pinned page badge, the badge sequence, the split toggle, search, theme and the session switcher are untouched. One test was written first (transitionend token, .hd guard, fifth fitPanes wiring).

## [0.3.77] - 2026-11-27

### Fixed

- The split-view page badge is now pinned to the visible frame of the pane being scrolled, so it stays on screen during scrolling (issue #105, found by a user on the v0.3.76 sample). The badge was appended inside each pane, and the pane is the scroll container (position:relative with overflow-y:auto): an absolutely positioned child of a scroller anchors to the content's top edge and scrolls away with the text. Measured in a real Chrome with device metrics 1600x2200 (pane visible viewport y=182..2118): after one wheel notch the badge box sat at y=38..68, above the pane, and after eight notches at y=-1012, while its opacity stayed 1 and its text kept updating, so during any real scroll the reader saw nothing at all. Each pane is now wrapped in a non-scrolling .panewrap that becomes the flex item and the absolute-positioning context, and the badge is appended to the wrapper instead of the pane, so it stays fixed in the pane's top-right corner while the content flows underneath; the pane keeps its own scrollbar, and the global page sequence, the visible-viewport page unit, the bottom clamp, the one-second fade and independent scrolling are untouched. The live proof standard was raised at the same time: the probe now asserts the badge box intersects the pane's visible viewport on every gesture step, so an opacity-only pass can never happen again. Human-gesture replay after the fix: the badge box held y=188..218 inside the viewport at all eight notches and both flicks with visible=true throughout, still advancing 1/6 to 2/6 at the seventh notch. One test was written first (wrapper markup, wrapper CSS role, badge-append site).

## [0.3.76] - 2026-11-27

### Fixed

- The split-view page badge now advances with natural scroll gestures and sizes pages by the pane's visible viewport (issue #104, follow-up to #103 found on a large display). The counter showed only first pages (1/N on the left, 4/6 on the right) because floor(scrollTop/clientHeight)+1 counts fully scrolled-away screens: measured in a real Chrome on a 2581 px pane, eight 150 px wheel notches, 62 percent of a screen of travel, kept the badge on page 1, so ordinary wheel and trackpad gestures looked frozen. The page unit is now the pane's actually visible height, measured on every scroll event from the pane's getBoundingClientRect intersected with the window viewport divided by the pane's on-screen scale (floored at 160 px), so the 0.75 split zoom, the header mini toggle and window resize need no assumptions; the current page is the screenful under the vertical center of that visible viewport, so about half a screen of travel advances the counter. The bottom clamp still guarantees each pane's last page, the right pane at bottom still reads N/N, and the global sequence, per-pane offsets, the one-second fade and independent scrolling are untouched. Human-gesture replay: left 1/6 at the top, 2/6 by the seventh notch, 3/6 at bottom; right 4/6, 5/6, 6/6 across two flicks and the bottom. One test was written first (visible-height and center-term tokens); the #103 global-sequence tokens keep guarding.

## [0.3.75] - 2026-11-27

### Fixed

- The split-view page badge now numbers one global sequence across both panes and always reaches the last page (issue #103). v0.3.74 numbered each pane's own pages, so the two halves of one conversation showed independent 1/3..3/3 sequences and the right half restarted at 1 while visually continuing the left. The badge now sums the two panes' page counts at scroll time (each pane's own ceil(scrollHeight/clientHeight)), adds the page counts of the panes before it as an offset (left 0, right = left's count) and shows cur+off clamped to 1..total: the left reads 1/N..k/N and the right continues k+1/N..N/N over one shared total. Independently, when a pane's content height is not an exact multiple of its client height, floor(scrollTop/clientHeight)+1 can never produce the pane's final page (at maximum scrollTop the formula yields total-1), which made the counter look frozen near the bottom of short panes; reaching the bottom (scrollTop+clientHeight >= scrollHeight-2) now counts as the pane's last page, so the right pane at bottom always reads N/N. Independent pane scrolling, the one-second fade, the absolute overlay with no layout cost, the 0.75 zoom, the toggles, search, the matching-blocks filter, theme and the session switcher are untouched. Two tests were written first (one updated to the global contract, one new for the sequence and the clamp).

## [0.3.74] - 2026-11-27

### Added

- The transcript split view now scrolls its two panes independently and flashes a page counter (issue #102). The 2-column view was a single CSS multi-column flow: the whole document scrolled as one and the left half could never be parked at a different reading position than the right half. The split view is now two flex panes, each with its own overflow and scrollTop, so scrolling one pane never moves the other; reading order is kept by a text-length weighted split (image data URIs are excluded from the weight so an image-heavy block cannot swallow the balance), and the non-split page stays the same single full-width flow. While a pane is scrolled, a bold page badge (for example 14/38) appears in the top-right corner of exactly that pane and fades out one second after scrolling stops: an absolute overlay that takes no layout space and never intercepts clicks. The page is one viewport screenful of the pane being scrolled, floor(scrollTop/clientHeight)+1 over ceil(scrollHeight/clientHeight), the reader-counter definition researched for this issue (NN/G scroll fading, the back-to-top pattern, PDF reader page counters). Pane height tracks the viewport minus header and main padding (mirroring the 0.75 zoom) and re-fits on toggle, header collapse and window resize. Search, the matching-blocks filter, theme, the zoom toggle, the session switcher and the lightbox are untouched. Eight tests were written first.

## [0.3.73] - 2026-11-26

### Fixed

- Hyphenated template headings no longer degrade a complete handoff draft (issue #101, live on a workshop pane). The seventh template heading carries a literal em dash (U+2014) in its middle; a model obeying a no-em-dash writing rule retypes the heading with a plain hyphen, and strict template matching then treated the section as both missing and unexpected: an otherwise complete nine-section draft was discarded and the checkpoint finalized as deterministic-only (degraded), leaving the successor to reconstruct intent from user prompts alone. Template matching now folds typographic dashes (em dash and en dash) to the hyphen at every comparison site in draft validation and in the final handoff check; the draft text is preserved verbatim, the printed template the model sees is unchanged, required-section content checks keep enforcing through normalized keys, and genuinely wrong headings fail exactly as before. Four tests were written first (three RED confirmed, one guard).

## [0.3.72] - 2026-11-26

### Fixed

- The hard-limit brick self-heal from v0.3.71 now actually fires in production (issue #100, found on the same workshop pane). v0.3.71 admitted `HANDOFF_REQUESTED` to both recovery gates, but the watchdog tick loop dispatched the context-400 scan only for sessions the classifier judged ALIVE, TURN_DEAD, STALLED or FROZEN; the classifier SKIPs everything outside ACTIVE/WARNED, so the brick state never reached the recovery gate and the v0.3.71 dispatch stayed unreachable code. The SKIP branch now carries `HANDOFF_REQUESTED` into recovery next to `CHECKPOINT_VERIFIED` (following the BUG-6 precedent); the per-daemon dedup, the recovery gate's own checks and every other SKIP behavior are untouched. One test was written first, mirroring the verified-checkpoint dispatch test.

## [0.3.71] - 2026-11-26

### Fixed

- A hard-limit context-400 brick now self-heals (issue #100, live on a workshop pane). The hard-limit gate parks a session in `HANDOFF_REQUESTED` and asks the model to write the handoff draft; when the very next API call then 400s (input plus the requested output exceeding the window), the turn dies without a Stop hook, so the draft is never finalized and the pane sits idle forever: the deterministic context-400 recovery refused to run for exactly this state, even though its own documented route starts from `HANDOFF_REQUESTED` (the idempotent walk `HANDOFF_REQUESTED -> HANDOFF_FAILED -> finalize -> CHECKPOINT_VERIFIED -> rotator restart`). Both state gates (the recoverable-state set and the watchdog dispatch permit) now include `HANDOFF_REQUESTED`; every other brick state behaves exactly as before and the per-daemon dedup is untouched. Two tests were written first, one per gate.

## [0.3.70] - 2026-11-26

### Fixed

- An adopted successor no longer keeps the `off` marking of its abandoned startup (issue #99, live on a workshop pane). When Claude Code's native auto-resume abandons a freshly registered startup, the SessionEnd hook marks that record `off=true` on `reason=resume` (by design since 2026-09-27, so abandoned startups never linger as live zombies). The same record can later be revived as the live session by successor adoption (the v0.3.65 never-attached `BOOTSTRAPPING` reuse or the v0.3.69 dead-`ACTIVE` `reused_dead` variant), but adoption refreshed `session_id` and state without clearing `off`: every consumer that gates on `off` (hook session resolution, the rotator, the watchdog) then ignored a real attached pane, the status line rendered `off` instead of the usage segment, and the conversation grew unmonitored (observed at 93% context with no rotation). Both adoption branches now clear `off` in the same unlocked write that refreshes the record; abandoned startups stay `off` exactly as before and minted successors are unaffected (they start `off=False`). Two tests were written first, one per adoption branch.

## [0.3.69] - 2026-11-24

### Fixed

- A claim no longer skips an already-attached successor that died (issue #98, the gap v0.3.65 left open). A successor record can die after attaching: the claim minted it, the pane attached (ACTIVE), then the claude process died before the next rotation (crash, kill, box hiccup). v0.3.65 re-adopted only never-attached `BOOTSTRAPPING` successors, so the dead `ACTIVE` record was skipped, a fresh name was minted at `max(counter)+1`, and the session list kept showing a record that looked live forever. The claim now probes the candidate's recorded pane (its `tmux_session` field against `tmux list-sessions`) and, only when that pane is gone, adopts the record at its same index: `session_id` refreshed in the state record and `project.json`, state reset to `BOOTSTRAPPING` so the SessionStart hook drives it like a fresh claim, and `reused` plus `reused_dead` flagged on the `session_start` ledger entry. The probe is conservative by construction: no recorded pane, tmux unavailable or any probe error means the candidate is treated as live and the claim behaves exactly as before; `REUSE_MIN_AGE_S` still guards in-flight successors and the cost is one `tmux list-sessions` only when an ACTIVE candidate needs checking. Eight tests were written first (the same-index adoption, the live-pane no-hijack, the in-flight guard and the five conservative probe paths).

## [0.3.68] - 2026-11-24

### Added

- The resume bootstrap block now opens with a one-line at-a-glance preview (issue #83): checkpoint number, predecessor session, the VALIDATION result and the first `Next Atomic Action` item, so the user sees what is being resumed without waiting for the new session's first reply. The line is parsed display-only from the handoff text the hook already loaded: when the handoff is not inlined or nothing parses, the line is silently omitted and the block stays exactly the old format; no extra file read, write, state change or network call is involved. Six tests were written first (the summary content and its position before the protocol directive, the first-item rule, long-action truncation, both silent fallbacks and the mismatch-status display) and one positional assertion was updated to account for the new line.

## [0.3.67] - 2026-11-24

### Added

- Handoff search became a first-class surface (issue #97). `cc-continuity search <query>` now takes the search phrase directly, without typing `history` first, and the new `/continuity-search <phrase>` skill makes the invocation argument itself the query: invoked bare it asks for the keyword once, and the model may invoke it when the user asks to search past sessions. Both surfaces reuse the read-only keyword engine introduced in v0.3.66 verbatim, so `--nnn` / `--since` / `--until` keep working and `cc-continuity history <query>` continues to work unchanged. The checkpoint write path, the rotator and the session index are untouched, no background process or network call is involved, and four tests were written first (the search command's table output, its filter flags, its no-project notice and the skill's raw-argument usage pin).

## [0.3.66] - 2026-11-24

### Added

- `cc-continuity history` gained a keyword search over the project's checkpoint archive (issue #84). Passing a literal query searches every `sessions/<nnn>/checkpoint/handoff.md` case-insensitively and prints one row per matching session (session number, creation date, first `## Objective` line, matched line snippet); `--nnn` restricts the search to one session number and `--since`/`--until` filter by creation date (YYYY-MM-DD). The `/continuity-history` skill teaches the same usage. The search is read-only and deterministic: the checkpoint write path, the rotator and the session index are untouched, no background process or network call is involved, and unreadable handoffs are skipped silently. Eight tests were written first (table shape, case-insensitivity, the session-number filter, both date-range ends, the no-match message, the unreadable-handoff skip, the no-project notice and the skill usage pin).

## [0.3.65] - 2026-11-24

### Fixed

- A rotation no longer splits the successor identity between the pane, the ledger and the claim. The rotator predicted the successor name as strict `nnn+1` while the claim mints `max(counter, old_nnn) + 1`: when stale records had already advanced the counter the two allocators disagreed, and the rotator then wrote the `rotation_completed` ledger entry, the log line and the pane title with its own stale prediction while the claimed record carried a different name forever (observed live: the ledger of a rotated workshop session recorded successor workshop-259 while the claimed successor session was workshop-267). The prediction now mirrors the claim allocator exactly, `_complete` and the paneless completion path reconcile the ledger entry and log line with the claimed record before writing them, and a claim whose own `BOOTSTRAPPING` successor exists but was never attached adopts that record at the same index (session id refreshed in the state record and project.json, `reused` flagged on the `session_start` entry) instead of minting a second name, honoring the standing no-index-jumping rule. Liveness is not probed and no live record is ever adopted: a live session is `ACTIVE`, never `BOOTSTRAPPING`. Three tests were written first to pin the reconciled ledger entry, the counter-following prediction and the same-index adoption (issue #96).

## [0.3.64] - 2026-11-24

### Fixed

- A deferred rotation no longer erases the fresh-prompt recovery evidence. `recover_400` re-attaches a `CHECKPOINT_VERIFIED` session only when the newest ledger `user_prompt` post-dates the checkpoint verification stamp, but a deferred rotation used to append an out-of-band `ROTATING -> CHECKPOINT_VERIFIED` revert that re-stamped the verification after the user's fresh prompt: the prompt looked stale, the watchdog kept reporting `skipped:CHECKPOINT_VERIFIED` on every tick and the context-400 rotation never dispatched (observed live: a workshop session carried the fresh prompt at ts 1795443508 while the revert entry was appended at ts 1795461290.95, and the pane stayed frozen on the oversized prompt with the 400 tail still in the transcript). `_fresh_prompt_after_checkpoint` now ignores ledger state entries that entered `CHECKPOINT_VERIFIED` from `ROTATING`: a rollback is not a new verification. The ledger stays the single source of truth and the state machine, the watchdog and the rotator are untouched. A test was written first to pin that a deferred re-stamp neither buries the fresh prompt nor gates recovery out (issue #94).

## [0.3.63] - 2026-11-24

### Fixed

- Context-400 recovery now actually completes the rotation. Issue #92 made recovery dispatchable from `CHECKPOINT_VERIFIED`, but the spawned rotator deferred back every time: the API 400 kills the turn without firing the Stop hook, so the Stop hook's `turn_active=False` and `last_stop_ts` writes never run, and the rotator's idle gate read the dead turn as "activity after Stop", deferred, retried three times and waited for a Stop that can never come (observed live: `ROTATION_DEFERRED (activity after Stop)`, `RETRY_DEFER_AGAIN` x2, `RETRY_GIVE_UP`, and the state rolled back from ROTATING to `CHECKPOINT_VERIFIED` about 1.7 s after the recovery dispatch with no `rotation_failed` entry). `recover_400` now mirrors the Stop hook's field write right after recording the recovery (turn flag off, stop timestamp set, ordered after the ledger append so the gate's no-activity-since-last-Stop check passes): the dead turn is no longer mistaken for live work, and the rotator, its idle gate and the state machine are untouched. Two tests were written first to pin the behavior (fields cleared after the recovery append, rotator idle gate unlocked after recovery) (issue #93).

## [0.3.62] - 2026-11-23

### Fixed

- Sessions stuck in `CHECKPOINT_VERIFIED` are now actually dispatched to context-400 recovery. v0.3.61 had added `CHECKPOINT_VERIFIED` to the recovery gate, but the watchdog tick loop still only reached that gate through screen classification: `classify` returns SKIP for every record outside `ACTIVE`/`WARNED`, and the tick loop called the recovery helper only for sessions classified as ALIVE, TURN_DEAD, STALLED or FROZEN, so a stalled verified checkpoint was never scanned and stayed parked on the oversized prompt (observed live: ticks kept reporting SKIP across restarts). The tick loop now also calls the recovery helper for a session classified as SKIP whose state is `CHECKPOINT_VERIFIED` with a turn in flight; the gate itself (full-auto, state set, one-attempt dedup, transcript-tail scan, fresh-prompt check) stays the single source of truth and the liveness semantics of `classify` are untouched, and three tick-loop integration tests were written first to pin the dispatch (active-turn verified checkpoint dispatched, resting verified checkpoint not dispatched, other skipped states not dispatched) (issue #92).

## [0.3.61] - 2026-11-23

### Fixed

- A context-400 stuck in `CHECKPOINT_VERIFIED` is no longer invisible to recovery. A session whose rotation verified the checkpoint and then failed kept the stale oversized prompt in the pane while the session sat in `CHECKPOINT_VERIFIED`: the watchdog's skipped-scan path left the recovery gate unarmed and `recover_400` would not re-attach a session that already had a fresh user prompt, so it stayed stuck and 400ed every request (observed live on a workshop session). `recover_400` now re-attaches `CHECKPOINT_VERIFIED` sessions when a fresh prompt is present, and the tick loop gates `CHECKPOINT_VERIFIED` into the context-400 recovery pass while skipped scans stay unarmed (issue #89).

- The context-400 recovery now reaches the phone. The recovery path called `notify.safe_send` with a `context400` event, but `build_message` had no branch for that event, so the recovery push was silently dropped and nobody saw recoveries on the phone. `build_message` gained the `context400` branch (title `cc-continuity: <what>` with the recovery emoji prefix, priority high, body `proj=<slug> <nnn> detail=<scrubbed, clipped to 200>`), and a new wire-contract test pins `recover_400` to the `safe_send` call so the event name cannot silently drift again (issue #90).

## [0.3.60] - 2026-11-23

### Fixed

- Context-400 recovery no longer depends on how the watchdog classifies a pane's screen. The #86 recovery was wired only into the FROZEN branch of the tick loop, but a session stuck on an oversized prompt usually still looks alive: the pane keeps redrawing, so `classify` returns ALIVE (or TURN_DEAD/STALLED once the turn flag expires), and none of those paths ever reached the recovery code while the watchdog nudged a pane that could only 400 again. The recovery block is now extracted into a `_try_recover_400` helper and the tick loop runs it right after the transcript tail is read, before the TURN_DEAD/STALLED branch, for every session classified as ALIVE, TURN_DEAD or STALLED with an active turn; the FROZEN branch keeps the same call as defense-in-depth. The recovery gate itself is unchanged (full-auto, session state BOOTSTRAPPING/ACTIVE/WARNED, one attempt per target, transcript-tail 400 scan), and the screen-independence tests were written first (issue #87).

- A reused tmux pane id can no longer make the status line render a session from a foreign project. The pane binding introduced in issue #71 is keyed by tmux pane id, but tmux reuses pane ids across projects, so a pane that once belonged to project A could keep a binding to A's session after a session from project B started rendering in it, and the status line kept painting the stale project (seen live when a workshop pane in a different project rendered a finished foreign session). `_pane_bound_sid` now cross-checks the binding before trusting it: the bound record's `project_key` is compared against the payload record's key, falling back to the payload's `workspace.project_dir`/`cwd` resolved through `project.resolve_root` when no payload record exists, and the binding is rejected only when both keys are known and differ. When either key cannot be derived, the same-pane retarget behavior from issue #71 stays byte-identical (issue #88).

## [0.3.59] - 2026-11-22

### Fixed

- A context-400 overflow no longer bricks a session. When the API rejects the oversized prompt with a 400, the Stop hook never fires, so the model can never write its own handoff, the status line metric freezes at its last value, and the rotator (which reads that metric) never triggers: the watchdog nudged a pane that could only 400 again, forever. Three additive pieces close the loop. A new `overflow` module detects the trailing synthetic "API Error: 400 ... maximum context length" transcript record (excluding the "No response requested." synthetic kind), estimates the context ratio from the last real assistant usage, and recovers deterministically: the checkpoint is finalized by the watchdog itself (no model turn to 400 again) and the successor is spawned. The watchdog's FROZEN path now runs that detection and recovery before nudging, once per target, and falls through to the old Esc/escalation path when detection cannot read the project root. And `read_ratio` now falls back to the transcript-based estimate (logged as `METRIC_FLOOR`) when the metric is stale, instead of parking on `None`, so ratio-driven guards keep working while a pane is frozen. Fresh payloads are never overridden; the thresholds themselves are unchanged (issue #86).

- Chaining [claude-hud](https://github.com/jarrodwatts/claude-hud) (0.15.4+) no longer leaves an unexplained `+.claude-continuity` segment on the status line. HUD 0.15.4 started rendering every `workspace.added_dirs` entry inline after the project name, and our install legitimately registers `~/.claude-continuity` as an additional directory, so the segment appeared the day HUD auto-updated. `cc-continuity doctor` now detects the combination (claude-hud chain, our directory registered, HUD's `display.showAddedDirs` not set to false) and prints the one-line exact config fix; the README documents the interaction too (issue #85).

## [0.3.58] - 2026-11-21

### Fixed

- The two skills that were invisible to the `/cc` slash-menu filter now show up. Claude Code fuzzy-matches the menu against the command name and the description text, so the five managed skills whose descriptions contain "cc-continuity" (checkpoint, status, rotate, off, on) appeared when you typed `/cc`, while `continuity-history` and `continuity-excellence` matched neither and stayed hidden. Both descriptions now carry the keyword, and a new test pins "cc-continuity" into every managed skill description, so a future skill added without it fails CI instead of disappearing from the menu (issue #82).

## [0.3.57] - 2026-11-21

### Added

- `/continuity-excellence` turns a raw vague prompt into a run-ready one. Hand it a rough intent like "find the image files on my local disk" and it perfects the prompt across seven dimensions (explicit goal, scope boundaries, environment and paths, constraints, output format, edge cases, success criteria), fills the gaps it can infer from the session context, then presents your original wording verbatim next to the perfected prompt as one copyable block. It asks exactly once - run it, change it, or cancel - and acts on the answer: run executes the perfected prompt in this session, change applies the edits and re-presents, cancel stops cleanly. The raw prompt never runs; only the approved perfected version does. It is the first behavior skill (no shell command behind it) and carries `disable-model-invocation: true` like rotate/off/on, so only you can trigger the loop. The `doctor` skills count is now derived from the skill registry instead of a hardcoded literal (issue #81).

## [0.3.56] - 2026-11-21

### Fixed

- The README rotation GIF now plays slow enough to follow. The #40 demo cycled the whole rotation story in about 2 seconds, so the frames that actually matter - the end-of-ACTIVE hold, the two `HANDOFF!` frames, `ROTATING` and the fresh successor session - flashed by at ~320 ms and the handoff read as noise. The frames themselves are unchanged (still drawn from the real `render_segment` output, sweep still lively at ~110 ms); the dwell per story frame went up to 500-1000 ms and the loop to ~5 s, and a new test parses the GIF's per-frame delays so the pacing can never silently regress (issue #80).

## [0.3.55] - 2026-11-21

### Fixed

- `doctor` now clears stale project lock files instead of warning about them forever. `lock.release()` keeps `projects/<key>/lock` as the last-holder diagnostic, so every abandoned project left a file with a dead PID behind and the `! stale-locks` line became permanent noise on long-lived machines. Check 14 is self-healing now, following the tmp-residue precedent: when an entry is older than the stale threshold AND its recorded PID is dead, the kernel's flock state is the authority - if the flock is already released nobody can still hold it, so the leftover is removed and reported as `removed <names>`; if the flock is still held (the inherited-fd edge case) the file survives and the check reports `held: <names>` instead of lying about the state (issue #79).

## [0.3.54] - 2026-11-21

### Added

- `cc-continuity install --dry-run` prints the full managed-change plan before anything is written: every managed target (app copy, launcher stub, `~/.local/bin` symlink, `settings.json`, `~/.claude/CLAUDE.md`, the six skills, the login-shell rc block, `config.json`) carries a create/update/unchanged/replace status, and indented `+` bullets spell out exactly what a merge would add (hook events, the chained user status line, env keys, permission rules, additional directories, config keys). The plan walks the same decisions as the real install and aborts with the same messages and a non-zero exit on the conditions that would stop a real run (missing prerequisites, corrupt `settings.json`, a non-symlink `~/.local/bin/cc-continuity`, installing from the app dir); nothing on disk is touched (issue #41).

## [0.3.53] - 2026-11-21

### Fixed

- The reply blink no longer dies after a single look. The focus dwell consumed the reply the moment the user glanced at the tab, so reading the answer and then sending the window to the background without replying left the tab quiet and the pending answer forgotten. The blink poller (mode 0) and the pane animator (mode 1) now catch the window losing focus again while the reply is still unanswered (no newer main-session user prompt, no self-wake, not faded) and re-arm the blink with a fresh settle window, so the tab lights up again until the answer lands; once the user replies the re-arm stops (issue #78).

## [0.3.52] - 2026-11-21

### Added

- The status line now caches its heavy render stages (session lookup, ledger reads, transcript parse, pane capture, pane-data rewrite) between tool boundaries: the ~1/s idle renders reuse the cached facts instead of redoing the work, while the shimmer sweep, the reply settle marker and the payload ratio keep flowing so the line always animates and the HUD numbers keep moving. The mode-1 pane feed only rewrites when the data actually changes, and a corrupt or missing cache always falls back to the full render (issue #77).

## [0.3.51] - 2026-11-20

### Added

- The README embeds a short GIF of the animated status line (docs/assets/cc40-statusline-rotation.gif, 13 frames, under 40 KB): the live context-usage segment with its shimmer sweep, then the rotation handoff moments (`HANDOFF!` and `ROTATING`) and the successor's fresh session. Every frame is drawn from the real `statusline.render_segment()` output, so the README shows exactly what the pane shows (issue #40).

## [0.3.50] - 2026-11-19

### Fixed

- The Stop hook now consumes a handoff draft a WARNED session wrote on its own: after the c1 warning the model wrote `handoff.draft.md`, but the draft was only ever read in HANDOFF_REQUESTED, so the session idled at the prompt with a finished handoff on disk. A turn end in WARNED with a draft present now advances through the normal HANDOFF_REQUESTED path - a valid draft finalizes silently (no red Stop error line), an invalid one takes the existing guidance ladder; BOOTSTRAPPING/ACTIVE sessions never rotate on a self-written draft (issue #76).

## [0.3.49] - 2026-11-19

### Added

- `notify stop|notification --dry-run` renders the exact push without sending or recording anything (the same contract as `signal --dry-run`): the `enabled` state (a disabled or misconfigured push is shown instead of a silent no-op), `title`, `priority` and the body, and the one-push-per-minute bucket stays untouched so a later real push still fires. `watchdog status` now reports the daemon's freshness with a `last heartbeat: <local time> (<N>s ago)` line, read from the stamp the watchdog writes after every full tick (`runtime/watchdog-beat.json`); a missing or corrupt stamp reads `last heartbeat: never` (issue #37).

## [0.3.48] - 2026-11-18

### Added

- `doctor` gained a `config-sanity` check: the rotation gate order `0 < warn_ratio <= rotate_ratio <= hard_ratio < 1`, a plausible `window_tokens` (>= 32768) and an http(s) `notify_endpoint`. A typo like warn 0.80 / rotate 0.75 used to invert the gate silently and rotations fired late or never; the check is warn-only (the values stay the user's call) and names the offending values in its detail (issue #36).

## [0.3.47] - 2026-11-18

### Added

- `history --json` prints the session chain as one JSON array with stable keys (`nnn`, `name`, `session_id`, `created`, `state`) for machine consumption; the state is read from `sessions/<nnn>/state.json` with the same fallback the status rotation line uses, a project without a record prints `[]`, and an unreadable state is reported as null while the default human output stays unchanged (issue #38).

## [0.3.46] - 2026-11-17

### Added

- A second badges row under the title covers the package side: PyPI
  version and monthly-download counters, the MIT license, live CI
  status, supported Python versions and a good-first-issues counter
  that links to the labeled contributor on-ramp (issue #74).

### Changed

- pyproject.toml now declares its PyPI classifiers (Development
  Status, MIT license, Python 3.11/3.12/3.13), which feeds the
  Python-versions badge and enriches the PyPI project page.

## [0.3.45] - 2026-11-17

### Added

- The README opens with a badges row: live shields.io counters for forks,
  stars, open issues and the last commit, each linking to the matching
  GitHub page, plus Code of conduct, Contributions and Security badges
  linking into the community files (issue #73).

## [0.3.44] - 2026-11-17

### Fixed

- A pasted image no longer shows up twice in transcript exports. Claude
  Code writes one paste as two records (the base64 record plus an
  `isMeta` sibling carrying the same `[Image: source: ...]` lines); while
  the image cache was still on disk the sibling embedded the very same
  images and opened as a second User block repeating the whole gallery.
  A sibling whose timestamp and image count both match the block before
  it is the same paste and is now folded away; a genuine second paste
  carries its own timestamp and keeps its own gallery (issue #72).

## [0.3.43] - 2026-11-17

### Added

- `cc-continuity log [blink|errors]` tails the root `logs/` files read-only:
  newest last, default 20 lines, `--lines N` to resize, `--follow` to keep
  streaming appends. Stamps render in local time: explicit-offset UTC stamps
  (`errors.log`) are converted while naive local stamps (`blink.log`, written
  by `time.strftime`) and untimestamped traceback continuation lines pass
  through byte-identical, so nothing shifts twice (issue #35).

## [0.3.42] - 2026-11-15

### Added

- A tag push now opens its own GitHub Release. The release workflow
  extracts the matching `## [<version>]` section from this changelog with
  a stdlib-only `tools/changelog_notes.py` helper (a missing or empty
  section stops the run before any upload) and publishes it as the
  release notes, so the PyPI upload and the GitHub Release come from a
  single workflow run; re-runs refresh the notes instead of failing
  (issue #33). The manual `gh release create` step is retired.

## [0.3.41] - 2026-11-17

### Fixed

- The status line ratio metric is now written under the session
  the pane's hooks actually run as (issue #71, the #42 follow-up).
  After a dead-sid auto-resume Claude Code renders the status line
  with the abandoned startup sid while the hooks keep firing as the
  resumed conversation's sid, so the metric landed on the stale
  sid: the revived pane kept showing a ratio (e.g. `99.0%`) while
  the tracked record never moved (`state ROTATED`) - measurement
  without reaction. The hook entry now stamps a pane-scoped
  binding (`runtime/panes/pane-<TMUX_PANE>.json` with the sid, the
  pane and a timestamp) on every hook event, and the status line
  retargets the metric (and the rendered record) onto it when the
  binding is fresh (same 10-minute gate as metrics), names a
  different BOOTSTRAPPING/ACTIVE session, is not off, and is not
  older than the payload record's creation (same-pane sequential
  launches never inherit a previous session's binding). Outside
  tmux, and in every healthy pane (binding sid equals the payload
  sid), the write stays byte-identical to 0.3.40.

## [0.3.40] - 2026-11-16

### Fixed

- A plain `claude` launch that auto-resumes a DEAD conversation
  after a rotation no longer runs unmonitored (issue #42).
  Claude Code remembers the last opened conversation per project
  (lastSessionId); when that conversation is the rotated-away
  one (or the stalled successor itself, the dead-sid shape), the
  SessionStart resume/fork branch used to re-attach it silently
  to the dead record: no ratio movement from the terminal state,
  the C.4 handoff never delivered, and `request-rotation` from
  such a conversation refused with "already past". Now, when the
  resumed sid is not live (`statusline.is_stale`), the hook
  routes the conversation through the stalled-successor reuse
  machinery (same guards as the 2026-11-03 restart reuse,
  including its age gate): the live conversation anchors to the
  chain tip under the SAME index, receives the C.4 bootstrap
  text, and advances BOOTSTRAPPING to ACTIVE so the normal
  monitoring drives rotation. A fresh metric keeps the ordinary
  re-attach path byte-identical, and every failure path falls
  back to today's behavior.


## [0.3.39] - 2026-11-16

### Changed

- The transcript fold arrows are anchored (issue #70). Both
  triangles now center against the full header width, so the
  arrow sits at the true screen center instead of drifting
  left over the theme button (the controls row spans only
  the left half of the header grid). They carry a red tint
  (a deeper red in light theme, a lighter red in dark
  theme), and the reopen arrow shares the same centered
  slot when the panel is folded, so the button no longer
  jumps when toggling.


### Changed

- The transcript density view (issue #68) got its acceptance
  polish (issue #69). The two panel toggles are plain filled
  triangles now: the up-triangle in the controls row folds
  the header panel into the slim bar, the down-triangle on
  the bar brings it back, and the words live in tooltips.
  Collapse and expand ease over 180 ms instead of snapping.
  With the 2-column mode on, the folded bar only takes the
  width of the left column, so the strip above the content
  stops stretching full width. The fold arrow sits centered
  in the controls row and carries the theme accent color.
  And the "2-column · 75%" mode opens enabled by default
  now; unchecking it is still remembered in your browser.


### Added

- The transcript export gained two density controls in the
  header panel (issue #68). "panel up" folds the meta panel
  into a slim one-line bar (session name + "panel down") so
  the conversation starts at the top of the screen; "panel
  down" restores the full panel. A "2-column · 75%" checkbox
  in the controls row re-flows the blocks into two balanced
  columns at reduced zoom, spanning the full window width;
  message blocks never split across the column break and
  chronology is untouched. Both choices persist in the
  browser (localStorage), and search, theme, sessions
  switcher and the image lightbox behave identically in
  every state.

## [0.3.36] - 2026-11-14

### Fixed

- The lightbox prev/next row no longer shows when there is
  nothing to navigate (issue #67): it appeared under the
  icon chip's note text and beside single-image galleries,
  because the author rule `.lbn{display:flex}` overrode the
  UA `[hidden]{display:none}` so the JS toggle did nothing.
  An explicit `.lbn[hidden]` rule now backs the toggle, and
  `show()` hides the row whenever the open gallery holds
  fewer than 2 images; the i / n counter is unchanged.

## [0.3.35] - 2026-11-14

### Added

- Clicking the dark icon chip (the trace a non-embeddable
  image leaves behind) now opens a small note that says why
  the image is missing: its source file may have been
  removed from disk, exceeded the 4 MB embed cap, or uses an
  unsupported format (issue #66). The chip returns to being
  a real button with that reason in `data-note` (same
  styling, same synced pulse); the note branch clears any
  previous gallery selection and hides the image row, so it
  can never flash a stale image (the #65 guarantee holds).
  On a gallery-free page the overlay is now injected too,
  since the note alone is worth opening.

## [0.3.34] - 2026-11-14

### Fixed

- Clicking the dark icon chip (the trace a non-embeddable
  image leaves behind) no longer opens the lightbox showing
  a stale image from an earlier gallery on the page (issue
  #65). The click handler un-hid the overlay before it
  noticed the chip carries no `data-g`, so the overlay
  appeared with the previous `img.src` still in place. The
  chip now renders as a non-interactive span (same styling,
  same synced pulse) and the handler bails out before
  un-hiding when a chip has no gallery; numbered thumbnails
  still open the lightbox at the exact clicked index.

## [0.3.33] - 2026-11-14

### Added

- The transcript export now shows pasted images as blinking
  thumbnails instead of the plain `image` text chip (issue #64).
  Every embeddable image renders inline as a small thumbnail with
  a numbered badge (1, 2, 3, ...), and all thumbnails pulse in
  sync (sinusoidal opacity plus a slight scale) on a ~45 ms JS
  `setInterval` tick. The pulse is plain JS, not a CSS keyframe
  animation, so macOS "reduce motion" settings cannot silence it.
  Clicking a thumbnail opens the lightbox at that exact image via
  a per-thumbnail index.
- An image that could not be embedded (missing file or above the
  size cap) renders as a solid dark photo icon chip, dropping the
  old emoji-plus-word text trace that was easy to scan past.

## [0.3.32] - 2026-11-14

### Added

- `cc-continuity completion zsh|bash` prints a shell completion
  script for the whole command tree (issue #50). The script is
  generated from the very argparse tree `build_parser` produces, so
  a subcommand added upstream shows up on the next Tab for free;
  level-1 subcommands and their action subcommands are offered.
  Install with one eval line in `~/.zshrc`:
  `eval "$(cc-continuity completion zsh)"`. An unsupported shell
  exits 1 with a clear stderr line naming the supported ones
  instead of printing a half-script, and the output is
  deterministic run to run so the generated text can be diffed.

## [0.3.31] - 2026-11-12

### Added

- `cc-continuity configure --show` prints the effective config the
  way the code sees it (issue #49): one sorted `key value` line per
  setting, defaults filled in where `config.json` omits them, and the
  installer stamp block left out as noise. `--json` prints a single
  sorted JSON object for scripts. A missing config file is not a dead
  end: the defaults-only view prints with a one-line note on stderr
  instead of failing. The command never writes anything, so "is
  turn_clock on?" no longer needs `cat config.json` and knowing which
  keys the code reads.

## [0.3.30] - 2026-11-12

### Fixed

- An out-of-band `cc-continuity signal needs-human` now reaches the
  animated pane while the session idles (issue #63). In progress
  mode 1 the animator owns the blink (the waiting-blink poller is
  deliberately not spawned), but the animator's ~1 s tick only
  consulted the rendered status-line text, the reply flag and the
  pane capture; it never read `ledger.blocked_reason`. The push
  reached the phone, yet the tab never blinked and the Dock never
  bounced during the wait, because status-line renders only happen
  at tool boundaries. The tick now polls the ledger the way the
  reply flag does, painting the blocked chip with a reason-carrying
  gate key; the pane resolves its session directory with the same
  lookup `signal` writes to (writer and reader can no longer
  disagree), and an unresolvable directory keeps the pre-fix
  behaviour for off-project panes.

## [0.3.29] - 2026-11-12

### Fixed

- The tab blink and the Dock bounce survive a backgrounded iTerm2
  (issue #62). Two blind spots had been killing selection prompts
  (AskUserQuestion) while the terminal app was in the background.
  The focus probe asked iTerm2 for its current-session tty
  unconditionally, and iTerm2 answers that query even while
  backgrounded, so the watcher kept believing the user was on the
  tab and suppressed the wait seconds after it armed (live incident:
  bounce armed at 14:47:09, cancelled at 14:47:20 while the user sat
  in another app). The probe now checks which app is actually
  frontmost first (the issue #61 probe); any other app means no
  reader is present, and an unreadable app name keeps the old
  no-info degrade.
- A live selection prompt no longer vanishes from the pane region
  when the input box holds a draft (issue #62). CC closes the option
  box with a border line before the footer, and the old last-option-
  cursor anchor landed on the draft instead, so the prompt never
  armed the blink at all. The region now anchors on the live footer
  and scans upward to the option cursor, crossing at most the one
  closing border; footers quoted in scrollback keep the earlier
  stranding protection.

## [0.3.28] - 2026-11-12

### Added

- A Dock bounce is no longer swallowed by macOS (issue #61): the
  system only bounces a BACKGROUNDED application, so the
  edge-triggered `RequestAttention=yes` written while iTerm2 is
  frontmost (the user still on another window or tab) vanished with
  no way to notice the wait later. The session poller and the pane
  animator now watch the frontmost app on their ~1 s blink tick
  (`AppBounce` with a `System Events` AppleScript probe) and re-write
  a still-armed bounce exactly once per foreground-to-background
  transition. Holding in the background re-fires nothing, and probe
  failures hold state (safe degrade to the pre-fix behavior).

## [0.3.27] - 2026-11-12

### Added

- The reply-ready blink now bounces the iTerm2 Dock icon too (issue
  #60): when a turn finishes and its tab waits to be read,
  `RequestAttention=yes` reaches the client ttys just like during
  needs-human waits, so a finished turn catches the eye while the user
  works in another app. Set `"blink_reply_attention": false` in the
  config to keep turn-ends tab-blink only. The needs-human,
  permission/selection and blocked bounces shipped in 0.3.26 are
  unchanged.

## [0.3.26] - 2026-11-12

### Added

- Needs-human and blocked waits now also bounce the iTerm2 Dock icon
  (issue #59), so the state is visible while the user works in another
  app's window: an unconsumed `needs_human` ledger reason (a
  `signal needs-human` or a watchdog stall), a permission or selection
  prompt, or the blocked marker arm `RequestAttention=yes` on the
  client ttys via OSC 1337. The bounce is cancelled with `no` when the
  wait is answered or the tab has been read (focus dwell), and a
  crashed poller's stranded bounce is healed by the startup sweep. The
  reply-ready blink deliberately stays tab-only: a bounce on every
  finished reply would be noise. Emulators without the OSC ignore the
  bytes.

## [0.3.25] - 2026-11-12

### Fixed

- Dead image chips no longer open next to the live one in exported
  transcripts (issue #58): one pasted image is written as two user
  records, and when the image cache is pruned before the export the
  sibling that carries only the `[Image: source: <path>]` line
  embedded nothing yet still opened its own non-clickable chip. An
  empty chip-only record that directly follows a block with a gallery
  now folds into that gallery; with no adjacent gallery it survives
  as a plain chip so the trace of the unrecoverable paste remains.

## [0.3.24] - 2026-11-12

### Fixed

- Auto-rotation no longer stalls forever after a verified handoff
  (issue #57): the Stop hook sets the stop timestamp and only then
  logs the handoff gate decision, and the rotator's idle check counted
  that `gate` ledger entry as session activity. The rotation deferred
  with "next Stop retries", the bounded retry ticks re-read the same
  frozen entry and gave up, and the Stop that ends the handoff turn
  is the last Stop that ever comes - the pane could sit in
  `CHECKPOINT_VERIFIED` indefinitely (observed: 34 minutes idle).
  `gate` entries are now excluded from the activity scan exactly like
  `state` bookkeeping; a real `user_prompt` after the Stop timestamp
  still defers the rotation.

## [0.3.23] - 2026-11-12

### Added

- The `🖼 image` chip is now clickable for records without base64 too
  (issue #56): when a record carries only the `[Image: source: <path>]`
  text line, the export reads that file from disk and embeds it as a
  `data:` URI, so the pasted image opens in the lightbox as well. The
  read happens at export time (rotation), because the
  `~/.claude/image-cache` directory is pruned later. Missing, pruned,
  non-whitelisted-extension or over-cap files (4 MB of base64 each)
  keep the plain non-clickable chip, and records that already embed a
  base64 block never re-read the path, so nothing duplicates.

## [0.3.22] - 2026-11-11

### Added

- The `🖼 image` chip in the exported HTML transcript is now clickable
  (issue #55): clicking it opens the real pasted image in a lightbox
  modal right on the page, with prev/next buttons and an `i / n`
  counter (backdrop click, the close button, or Escape dismisses it).
  The bytes come from the session JSONL's base64 blocks and are
  embedded as `data:` URIs, so the export stays a single
  self-contained HTML file. A folded run of chips shares one merged
  gallery; mixed records keep their human text and trail the chip.
  Non-whitelisted media types, non-base64 sources and over-cap
  images (4 MB of base64 each) keep the plain non-clickable chip,
  and pages without images are byte-identical to 0.3.21.

## [0.3.21] - 2026-11-11

### Fixed

- The exported HTML transcript no longer crowds the conversation with
  protocol plumbing (issue #54): slash-command XML from `/clear` and
  `/rename`, `<task-notification>` blocks, Continuity Stop-hook
  feedback injections, skill base-directory lines and assistant
  "No response requested." acknowledgements are dropped outright; the
  CONTINUITY RESUME blob and CC's "Continue from where you left off."
  prompt collapse to one-line anchors (`↻ CONTINUITY RESUME cp-NNN ·
  handoff.md`, `↻ CC resume`); image metadata lines fold into a
  single `🖼 image` chip (runs of chips collapse to one, human text
  in a mixed record survives without the metadata). A 2026-11-11
  scan of the project JSONLs counted eight such noise classes
  totaling ~325 records that had been rendered as bulky user bubbles.

## [0.3.20] - 2026-11-11

### Fixed

- A deferred rotation no longer waits forever (issue #53): when the
  rotator deferred a rotation because the agent was still active after
  the Stop, it relied on the next Stop event arriving - and if the turn
  had already ended, no next Stop ever came. Observed 2026-11-11: a
  pane idled ~16 minutes at 79% ROTATING with no way to progress. The
  defer now arms a detached, bounded self-retry tick: a short delay
  later it re-checks the session and, when the state is still
  `CHECKPOINT_VERIFIED` with the same `rotation_id` and the session is
  idle, it drives the rotation itself through the same rotator the
  Stop hook uses. The Stop-driven route stays primary; the
  rotation_id guard makes the tick idempotent (a fresh Stop re-arm or
  a completed rotation stands it down), the attempt chain is capped
  and giving up never touches state. Opt out with
  `"retry_deferred": false` in the config.

## [0.3.19] - 2026-11-11

### Fixed

- A DEGRADED handoff now tells the still-alive pre-rotation agent that
  the file is frozen (issue #52): the C7 header gains the directive
  "This file is finalized. Do not edit it and do not start any more
  work in this session; end your turn now." Right after a DEGRADED
  finalization on 2026-11-11 an old session reached back into the
  finalized file and attempted edits it no longer owns; the banner
  carried no order of its own for that agent. The sentence is pinned
  as a literal in the tests (a wording drift fails CI); the verified
  (non-degraded) path is untouched and verify keeps its exact-match
  check on the same constant.

## [0.3.18] - 2026-11-11

### Changed

- The status line HUD prev-task segment is now readable (issue #51):
  `⏱ Previous task completion 39m 15s` - full label, spaced units and
  an hour shape (`1h 2m 03s`, `47s`) instead of `⏱ prev task 39m15s`.
  Still opt-in via `turn_clock` and still carried on the Active Usage
  main text only (blink marker substring-matching untouched); the turn
  clock prompt line (#44) keeps its compact `(1h2m03s)` shape
  byte-identical.

## [0.3.17] - 2026-11-11

### Added

- `cc-continuity status [slug]` (issue #48): renders the same status
  block (rotation line and `--json` included) for any registered
  project, from anywhere. Slug resolution is shared with
  `cc-continuity ratio` (one helper, identical error lines), so the
  two commands can never point at different projects. The no-slug
  path keeps its cwd behavior byte-identical.

## [0.3.16] - 2026-11-11

### Added

- New `cc-continuity ledger [n]` (issue #46): the session ledger
  finally has a CLI reader. Gate decisions (#39), state transitions
  and prompts print newest-first as compact single lines
  (`HH:MM:SS type key=value…`), newest N (default 20, `n <= 0` falls
  back to 20). Values are flattened to one line and capped at 60
  characters. Session resolution mirrors `status` (#32): live marker
  first, newest registered session as fallback; a project with no
  resolvable session exits 1 with a clear message. Read-only: the
  command never writes and touches no hook path.

## [0.3.15] - 2026-11-11

### Added

- `cc-continuity ratio --json [slug]` (issue #34) prints exactly one
  JSON object - `slug`, `session_id`, `ratio`, `ts`, `stale` - for
  scripts and the watchdog. The plain human line remains the default,
  and failure paths keep the plain stderr line + exit 1 so callers
  parse stdout only on success.

## [0.3.14] - 2026-11-11

### Added

- `cc-continuity status` now carries a rotation summary line
  (issue #32): `rotation   ACTIVE · ratio 65.0% · last crossed
  rotate` - state, live ratio and the last threshold crossed in one
  line, in both human and `--json` output (new `rotation` object).
  The ratio resolves through the same fallback chain as
  `cc-continuity ratio` (#28), so the two commands can no longer
  disagree on the number.

## [0.3.13] - 2026-11-10

### Added

- The status line HUD now shows the previous task's wall time when
  `turn_clock` is on (issue #45): the `◆ …` segment reads
  `◆ 64% Active Usage ⏱ prev task 39m15s` on a normal turn, updated
  the moment the turn ends (Claude Code re-renders the status line
  continuously). The duration reuses the guarded transcript tail
  parser from #44 (prompt send to final reply, byte-capped read); a
  missing or unreadable transcript simply omits the segment, and the
  first turn of a session has none. Rotation/handoff states and all
  animation rules are untouched.

## [0.3.12] - 2026-11-10

### Fixed

- The reply half of the turn clock now appears in the pane
  (issue #44): the pinned Claude Code renderer only displays hook
  `systemMessage` for the prompt-side channel, so the Stop hook's
  clock line shipped in #43 was never visible (the hook itself ran
  fine, proven by ledger entries and an empty error log). Reply
  timing now rides the UserPromptSubmit line: each new prompt prints
  `cc-continuity: prompt HH:MM:SS | prev reply HH:MM:SS -> HH:MM:SS (2m34s)`,
  with the previous turn read from the transcript JSONL tail (a
  byte-capped read keeps the prompt path fast) and the duration
  rendered human-readable (`47s` under a minute). The first prompt of
  a session prints the prompt time only, and the never-rendered Stop
  clock block was removed.

## [0.3.11] - 2026-11-10

### Added

- Turn clock (issue #43): with `"turn_clock": true` in
  `~/.claude-continuity/config.json` (opt-in, default off), the pane
  shows when a prompt was sent and when the reply ran. UserPromptSubmit
  prints the prompt time as an informational line; a normal turn end
  prints `prompt HH:MM:SS | reply HH:MM:SS -> HH:MM:SS (Ns)` parsed from
  CC's own transcript JSONL, so the timing matches what the transcript
  HTML export shows. Missing or malformed transcripts print nothing and
  the Stop hook never fails. Times render in machine-local time.

## [0.3.10] - 2026-11-10

### Added

- The session ledger now records every rotation gate decision
  (issue #39): one compact `type: gate` entry with the action
  (guide/deny/block/silent), the state transition, the ratio when
  ratio-driven, and the C-text variant used (c2/c3/c9/c6). Auditing
  gate behaviour no longer needs binary-level reverse-engineering.
  Allowlisted passes record nothing, and a failed record write never
  affects hook behaviour.

## [0.3.9] - 2026-11-10

### Fixed

- `install` now pins `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE=95` (issue #31).
  It previously wrote `CLAUDE_CODE_MAX_CONTEXT_TOKENS` but never the
  auto-compact override, so a fresh machine started the rotation race
  against native auto-compact at its default position; the doctor
  rotation-env check (#27) flagged the gap on every such machine. The
  override is written only when absent, so a user-set value always
  wins, and uninstall still restores `settings.json` exactly (the
  reinstall carry-over now covers this key too).

## [0.3.8] - 2026-11-10

### Added

- `cc-continuity signal --dry-run done|needs-human "text"` (issue #30):
  prints the resolved title, priority and body of the push - plus
  whether notifications are enabled at all - without touching the
  network or the ledger. Formatting checks no longer require a real
  push to the user's phone.

## [0.3.7] - 2026-11-10

### Changed

- README quickstart (issue #29): the PyPI path now recommends
  `pipx install cc-continuity` (with `uv tool install` as the
  alternative), the standard way to install Python CLIs; plain
  `pip install` stays documented for venv and library use.

## [0.3.6] - 2026-11-10

### Added

- `cc-continuity ratio [slug]` (issue #28): prints the latest known
  context ratio of the current (or named) project on one line, e.g.
  `claude-continuity 0.774`. Removes the manual metric-file reading
  from rotation trial bookkeeping and debugging; missing metrics or an
  unknown/ambiguous slug exit non-zero with a one-line message.

## [0.3.5] - 2026-11-10

### Added

- doctor rotation-env check (issue #27): `doctor` now verifies the
  rotation prerequisites in `~/.claude/settings.json` -
  `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE` (recommended 95, keeps native
  auto-compact behind the custom gate) and
  `CLAUDE_CODE_MAX_CONTEXT_TOKENS` (the window the ratio references).
  Drift is reported with the exact recommended/expected values; the
  check is warn-only, so a healthy install stays all-green.

## [0.3.4] - 2026-11-09

### Fixed

- Rotation stop gate (issue #26): a routine turn-end rotation no longer
  blocks the stop when the handoff draft is already valid - the
  rotation now finalizes and rotates silently. Claude Code renders
  every Stop hook block as a red "Stop hook error:" line (the prefix
  is hardcoded in the binary), so the routine case must never emit a
  block; blocks remain reserved for a missing or invalid draft after
  the model received its guidance.

## [0.3.3] - 2026-11-09

### Fixed

- Rotation gate notices (issue #25): a routine hard-ratio crossing no
  longer denies the in-flight tool call - the handoff instruction now
  arrives as a neutral context message and the user sees an
  informational note instead of a red "Error" line. When a gate denial
  is truly warranted (the model continues after being told), the full
  guidance likewise shows as an informational message while the model
  gets a short actionable reason.

## [0.3.2] - 2026-11-09

### Added

- Transcript session switcher (issue #16): every export refreshes a
  per-project `sessions.js` manifest, and the viewer header renders a
  dropdown of the newest exports (the top ten plus the current page),
  working over plain `file://` without a server.

### Fixed

- Transcript viewer header: the Sessions switcher now always sits in
  the same column as the Session Time field (the header is one shared
  grid), the search box keeps a fixed 360px width instead of
  stretching across the page, and every header label renders bold and
  high-contrast.

## [0.3.1] - 2026-11-08

### Added

- Architecture documentation: `docs/diagrams/cc-continuity-architecture.html`,
  a self-contained interactive diagram of modules, dependencies and data
  flows with guided views, dark/light themes and PNG/SVG export, plus its
  source spec `cc-continuity-architecture.architecture.json`.

### Fixed

- Tab blink notifications (issues #20 to #23): a fresh waiting situation is
  suppressed instantly when the tab is already focused; the reply flag is
  held through the settle window instead of being cleared early; the
  animator blink key carries the unconsumed reply ts; and the default
  reply settle window is now 5 s instead of 15 s.
- Progress pane: frames are padded by rendered cells so wide glyphs never
  wrap.

## [0.3.0] - 2026-11-07

### Added

- Visual "waiting for you" blink: while a session waits for user input,
  its iTerm2/Terminal.app tab blinks on its own (ON = the tab's own
  profile color, OFF = black; `blink_no_color: true` switches OFF to a
  red fallback) and the tmux window name alternates `WAIT` (or
  `WAIT[N]` for N waiting panes) with the original name at 0.5 s per
  phase. Color bytes ride OSC 6 written directly to each attached tmux
  client tty, so tmux never swallows them. A crash mid-blink self-heals
  on the next animator start: no tab stays painted and no window stays
  named WAIT. Gated by one config switch, `blink` (default on when tmux
  is detected), plus `blink_interval` and `blink_no_color`; disabling
  restores the previous behavior exactly.
- Status line ASK marker for unsubmitted permission prompts: a window
  blocked on a permission question is labeled distinctly from other
  waiting states in the status line and the progress pane.

## [0.2.0] - 2026-11-06

### Added

- Windows support via WSL (WSL 1 and WSL 2): platform detection and a
  hosting seam (launchd on macOS; a detached tmux session or systemd
  user unit on WSL), `cc-continuity daemon` subcommand with supervisor,
  WSL doctor checks, an optional Windows logon task for daemon
  autostart, and an end-to-end test for the WSL install
  (`tools/e2e_wsl.sh`). Full guide: `docs/WINDOWS.md`.

## [0.1.1] - 2026-10-17

### Fixed

- Release workflow: the PyPI publish job now runs on an ubuntu runner
  (`pypa/gh-action-pypi-publish` is a Docker container action that
  only runs on GNU/Linux).

## [0.1.0] - 2026-10-06

### Shipped

- Zero-touch context rotation: warn/rotate/hard threshold ladder,
  validated handoffs, checkpoint engine, non-invasive git tree
  snapshots (`refs/continuity/*`), full-auto rotator + bootstrap,
  `/continuity-*` in-session commands, crash/reboot resume.
- Managed, reversible installer: `settings.json` merge with backup,
  `CLAUDE.md` block, zsh `claude()` wrapper, six skills, launcher;
  byte-for-byte `uninstall`; `doctor` health checks.
- Lifecycle notifications over ntfy (opt-in): 10 event types,
  ≤ 200-char bodies, secret redaction, needs-human BLOCKED flow,
  unattended mode with loud warning.
- LLM watchdog daemon (opt-in): health probe with 2-fail debounce,
  turn-liveness classification, bounded nudge state machine with
  enriched prompts, exit-hang killer, frozen-turn escalation with
  ESC force-cancel and generation probe, zombie-session cleanup,
  auto power-cycle + log digest relay.
- Status line context segment, progress pane modes, portable defaults
  (opt-in network recovery + power plug), English product strings,
  redaction patterns extensible via `redact_patterns_extra`.
- 1100+ unit/contract tests; stdlib-only runtime; macOS (v1).
