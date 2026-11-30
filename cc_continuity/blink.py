"""Waiting-blink primitives (issue #11).

Thin, self-contained layer: the OSC 6 tab-color escape sequences (spike
proven on iTerm2 3.7.6 and Terminal.app), the gate markers the blink
reacts to, and the tmux/tty helpers the ``Blinker`` state machine uses.

Import direction rule: ``progress_pane`` and ``statusline`` import from
here; this module only leans on leaf modules (``config``, ``paths``) and
never on ``progress_pane`` or ``statusline``, so a blink failure can
never drag the animator down.
"""

import json
import os
import re
import subprocess
import time

from . import config, paths

OSC6_RESET = b"\x1b]6;1;bg;*;default\x07"

# iTerm2 Dock bounce (issue #59): needs-human, blocked and selection
# waits also bounce the Dock icon, so the user notices while looking at
# another app's window. RequestAttention=yes bounces until the user
# clicks the Dock icon or we send "no" (official iTerm2 escape docs);
# other terminal emulators ignore the unknown OSC harmlessly.
OSC1337_ATTENTION_ON = b"\x1b]1337;RequestAttention=yes\x07"
OSC1337_ATTENTION_OFF = b"\x1b]1337;RequestAttention=no\x07"

RED_FILL = (235, 20, 20)
BLACK_FILL = (0, 0, 0)

# Single source of truth for the gate markers. statusline.py composes its
# suffixes from these constants (composing its own leading spaces) so the
# writer and the gate can never drift apart silently.
MARKER_BLOCKED = "⛔ BLOCKED"
MARKER_ASK = "⚠ ASK"
MARKER_REPLY = "🕐 REPLY"
GATE_MARKERS = (MARKER_BLOCKED, MARKER_ASK, MARKER_REPLY)

# "User input needed" detection from raw pane text (live bug 2026-11-07:
# AskUserQuestion sat unanswered for 46 min without a blink). Permission
# prompts match the exact wording only, so ordinary chat containing
# "allow"/"yes" can never strand the marker; selection prompts (permission
# AND AskUserQuestion) are pinned by the footer phrase PAIR on ONE line
# (the dot never crosses newlines), which agent output cannot reproduce in
# the input-box region.
ASK_RE_PERMISSION = re.compile(r"Do you want to allow", re.IGNORECASE)
ASK_RE_SELECTION = re.compile(r"Enter to select.*Esc to cancel")

#: CC's input box bottom border is a line of these (verified live, 014).
INPUT_BORDER = "─"


def ask_visible(text: str | None) -> bool:
    """True while the pane shows a permission or selection prompt."""
    if not text:
        return False
    return bool(ASK_RE_PERMISSION.search(text)
                or ASK_RE_SELECTION.search(text))


#: Maximum height of a selection prompt (option rows through the footer);
#: the footer anchor scan stops here (issue #62).
_SELECTION_MAX_HEIGHT = 40


def _selection_anchor(lines: list[str]) -> tuple[int, int] | None:
    """(start, footer_index) of a live selection prompt, None otherwise.

    Issue #62 (reproduced live 2026-11-12): CC closes the option box with
    a border line BEFORE the footer, and a draft in the input box adds a
    lower indented ``❯`` line, so the old last-``❯`` anchor lands on the
    draft and the prompt disappears from the region. The footer is the
    reliable bottom edge: scan upward for the column-0 option cursor,
    crossing at most the one closing border. A footer quoted in scrollback
    has no such cursor directly above it, so the 014 stranding protection
    survives the new anchor.
    """
    for fi in range(len(lines) - 1, -1, -1):
        if not ASK_RE_SELECTION.match(lines[fi]):
            continue
        borders = 0
        for ci in range(fi - 1, max(-1, fi - _SELECTION_MAX_HEIGHT), -1):
            line = lines[ci]
            if line.startswith("❯"):
                end = fi
                if fi + 1 < len(lines):
                    nxt = lines[fi + 1].strip()
                    if nxt and set(nxt) == {INPUT_BORDER}:
                        # layout where the box closes BELOW the footer
                        # (pre-2026-11 CC and the pinned fixtures): keep
                        # the border inside the region, as the old rule
                        # did.
                        end = fi + 1
                return ci, end
            stripped = line.strip()
            if stripped and set(stripped) == {INPUT_BORDER}:
                borders += 1
                if borders > 1:
                    break
    return None


def input_box_region_from_lines(lines: list[str]) -> list[str] | None:
    """The input-box/dialog region.

    A live selection prompt anchors on its footer: option cursor through
    the footer line (``_selection_anchor``). Otherwise the region is the
    last ``❯``-prefixed line through the next line consisting solely of
    the border glyph (None when no ``❯``).

    Scrollback is never part of the region, so a quoted footer above the
    box cannot strand ASK.
    """
    anchor = _selection_anchor(lines)
    if anchor is not None:
        start, fi = anchor
        return lines[start:fi + 1]
    start = None
    for i, line in enumerate(lines):
        if line.lstrip().startswith("❯"):
            start = i
    if start is None:
        return None
    region = []
    for line in lines[start:]:
        region.append(line)
        stripped = line.strip()
        if stripped and set(stripped) == {INPUT_BORDER}:
            break
    return region


def osc6_fill(rgb: tuple[int, int, int]) -> bytes:
    """One write carrying the three OSC 6 background-channel fills.

    ``ESC ] 6 ; 1 ; bg ; <chan> ; brightness ; N BEL`` for red, green and
    blue in order (byte order pinned by tests; spike-proven format).
    """
    red, green, blue = rgb
    out = bytearray()
    for chan, val in (("red", red), ("green", green), ("blue", blue)):
        out += (b"\x1b]6;1;bg;" + chan.encode("ascii")
                + b";brightness;" + str(int(val)).encode("ascii") + b"\x07")
    return bytes(out)


def blink_gate(text: str | None) -> bool:
    """True when the per-window progress text carries a listed gate marker."""
    if not text:
        return False
    return any(marker in text for marker in GATE_MARKERS)


def _tmux(runner, bin_: str, argv_tail: list, timeout: float = 2.0):
    """Run one tmux command via ``runner``; stripped stdout or None on failure."""
    try:
        proc = runner([bin_, *argv_tail], capture_output=True, timeout=timeout)
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", "replace").strip()


def list_client_ttys(runner, bin_: str, target: str) -> list[str]:
    """ttys of the clients attached to ``target`` ([] when none/unreachable).

    tmux prints the literal ``not a tty`` for clients without a tty; those
    lines (and blanks) are dropped. One tty per line, never whitespace
    split inside a path.
    """
    out = _tmux(runner, bin_, ["list-clients", "-t", target,
                               "-F", "#{client_tty}"])
    if out is None:
        return []
    return [line.strip() for line in out.splitlines()
            if line.strip() and line.strip() != "not a tty"]


def get_window_name(runner, bin_: str, target: str) -> str | None:
    """Current window name for ``target``, None when unreadable."""
    return _tmux(runner, bin_, ["display-message", "-p", "-t", target,
                                "#{window_name}"])


def rename_window(runner, bin_: str, target: str, name: str) -> bool:
    """Rename the window at ``target``; False on any tmux failure."""
    return _tmux(runner, bin_, ["rename-window", "-t", target, name]) is not None


def capture_pane(runner, bin_: str, target: str | None = None) -> str | None:
    """Visible pane text via ``capture-pane -p``; None on any failure.

    No target captures the pane this process lives in (``$TMUX_PANE``
    default); a target captures a sibling (the animator self-poll and
    the session-resident poller read the CC pane this way). Feed the
    result to ``ask_visible`` only through ``input_box_region_from_lines``
    so scrollback can never false-positive.
    """
    argv = ["capture-pane", "-p"]
    if target is not None:
        argv += ["-t", target]
    return _tmux(runner, bin_, argv)


def window_id_of_pane(runner, bin_: str, pane: str) -> str | None:
    """The tmux window id (``@N``) owning ``pane``, or None."""
    out = _tmux(runner, bin_, ["display-message", "-p", "-t", pane,
                               "#{window_id}"])
    return out if out and out.startswith("@") else None


def server_token(env=os.environ.get) -> str:
    """The ``$TMUX`` server token used for per-server artifact names.

    Duplicated from ``progress_pane._tmux_server_token`` (three lines)
    because the import rule keeps this module leaf-only; a drift between
    the two would split a reply flag from its animator the way the
    frozen-pane bug once split progress data across servers.
    """
    tmux = env("TMUX", "") or ""
    parts = tmux.split(",")
    if len(parts) >= 2 and parts[1].isdigit():
        return f"s{parts[1]}"
    return ""


def _reply_flag_path(window_id, env=os.environ.get):
    token = server_token(env)
    if not token or not window_id:
        return None
    return paths.runtime_dir() / f"reply-flag-{token}{window_id}.json"


def write_reply_flag(session_dir, *, settle=5.0, runner=subprocess.run,
                     bin_: str = "tmux", env=os.environ.get,
                     now=time.time):
    """Arm the animator-side reply marker for THIS window (Stop hook side).

    The idle status line never re-renders (measured live 2026-11-08), so
    the settle marker can never reach the progress-data file on its own.
    The hook drops this tiny flag; the animator then consults the LEDGER
    through it (single source of truth, settle honored there). Silent on
    every failure: the Stop hook must never block on the blink layer.
    """
    try:
        pane = env("TMUX_PANE")
        if not pane:
            return None
        win = window_id_of_pane(runner, bin_, pane)
        if not win:
            return None
        p = _reply_flag_path(win, env)
        if p is None:
            return None
        data = {"session_dir": str(session_dir), "ts": float(now()),
                "settle": float(settle)}
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(p)
        return data
    except Exception:
        return None


def read_reply_flag(window_id, *, env=os.environ.get):
    """The armed reply flag for ``window_id`` (dict), or None."""
    try:
        p = _reply_flag_path(window_id, env)
        if p is None:
            return None
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def clear_reply_flag(window_id, *, env=os.environ.get) -> None:
    """Drop the reply flag (the ledger consumed the reply, or it vanished)."""
    try:
        p = _reply_flag_path(window_id, env)
        if p is not None:
            p.unlink(missing_ok=True)
    except Exception:
        pass


def write_tty(path: str, data: bytes, *, _open=open) -> bool:
    """Write raw bytes to a client tty; False (never raise) on OSError.

    tmux never sees these bytes: the OSC sequences bypass the pane and go
    straight to the terminal emulator on the client's own tty.
    """
    try:
        fh = _open(path, "wb")
    except OSError:
        return False
    try:
        fh.write(data)
        return True
    except OSError:
        return False
    finally:
        try:
            fh.close()
        except OSError:
            pass


def _debug_line(msg: str) -> None:
    """Append one diagnostic line to the blink log (never raises).

    The package has no stdlib logging module; the rotator/watchdogd
    file-line pattern is its convention, and the pane stdout is occupied
    by animation frames. One file keeps a non-blinking tab diagnosable.
    """
    try:
        log_path = paths.logs_dir() / "blink.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {msg}\n")
    except Exception:
        pass


class Blinker:
    """Waiting-blink state machine driven by the animator's frame tick.

    ``on_text(text, now)`` arrives every animator frame with the current
    progress text and clock; ``on_exit()`` runs when the animator
    returns. The clock rides in on the call so tests fake it per tick.
    Every tmux/tty path swallows failures: the blink is decoration and
    must never break the progress animation.
    """

    def __init__(self, window_id: str, cfg: dict, *, store,
                 runner=subprocess.run, bin_: str = "tmux", tty_open=open,
                 log=None):
        self.window_id = window_id
        self._store = store
        self._runner = runner
        self._bin_ = bin_
        self._tty_open = tty_open
        self._log = log if log is not None else _debug_line
        self.enabled = config.blink_enabled(cfg)
        self._interval = config.blink_interval(cfg)
        self._reply_attention = config.blink_reply_attention(cfg)
        self._fill = osc6_fill(
            RED_FILL if config.blink_no_color(cfg) else BLACK_FILL)
        self._blinking = False
        self._phase_own = True    # True: own color + original name showing
        self._last_toggle = 0.0
        self._original = None
        self._ttys: list[str] = []
        self._restored_logged = False
        self._attention_armed = False
        # the sweep is deliberately NOT gated on enabled: a blink stranded
        # by a crash must heal even if blink was turned off since. With an
        # empty store it is a zero-call no-op, so "disabled restores
        # today's behavior exactly" still holds.
        self._startup_sweep()

    # -- internals ------------------------------------------------------

    def _startup_sweep(self) -> None:
        """Self-heal a blink stranded by a crashed animator (once per start)."""
        try:
            stored = self._store("blink_name")
            if not stored:
                return
            current = get_window_name(self._runner, self._bin_, self.window_id)
            if current and current.startswith("WAIT"):
                restored = rename_window(self._runner, self._bin_,
                                         self.window_id, stored)
                for tty in list_client_ttys(self._runner, self._bin_,
                                            self.window_id):
                    # a crashed poller may also strand a Dock bounce:
                    # the cancel is unconditional, a no-op when nothing
                    # was ever armed
                    write_tty(tty, OSC1337_ATTENTION_OFF,
                              _open=self._tty_open)
                    write_tty(tty, OSC6_RESET, _open=self._tty_open)
                if restored:
                    # keep the stored name on failure: the next animator
                    # start sweeps again
                    self._store("blink_name", None)
                    self._log(f"blink sweep window={self.window_id} "
                              f"restored stranded '{current}'")
        except Exception:
            pass

    def _start(self, now: float, waiting: bool = False) -> None:
        name = get_window_name(self._runner, self._bin_, self.window_id)
        if name is None:
            self._log(f"blink skip window={self.window_id} "
                      f"reason=window name unreadable")
            return
        self._original = name
        self._store("blink_name", name)
        # Resolved per blink START (never cached across blinks): clients
        # attach and detach between waits.
        self._ttys = list_client_ttys(self._runner, self._bin_,
                                      self.window_id)
        self._blinking = True
        self._phase_own = True
        self._last_toggle = now
        self._restored_logged = False
        self._attention_armed = False
        self._attention(waiting)
        if self._ttys:
            self._log(f"blink start window={self.window_id} "
                      f"ttys={len(self._ttys)}")
        else:
            self._log(f"blink skip window={self.window_id} "
                      f"reason=no attached clients")

    def _attention(self, waiting: bool) -> None:
        """Dock bounce for the CURRENT tick (issue #59).

        Edge-triggered: bytes only cross when the state flips.
        Needs-human/blocked/selection sources always arm it; a reply-only
        wait arms too while blink_reply_attention is on (issue #60).
        Cancelling is harmless when iTerm2 already stopped on its own
        (the user clicked the Dock icon): a second "no" is a no-op.
        """
        if waiting == self._attention_armed:
            return
        data = OSC1337_ATTENTION_ON if waiting else OSC1337_ATTENTION_OFF
        for tty in self._ttys:
            write_tty(tty, data, _open=self._tty_open)
        self._attention_armed = waiting
        self._log(f"attention {'on' if waiting else 'off'} "
                  f"window={self.window_id}")

    def _wait_name(self, count: int) -> str:
        return "WAIT" if count <= 1 else f"WAIT[{count}]"

    def _apply(self, count: int) -> None:
        if self._phase_own:
            rename_window(self._runner, self._bin_, self.window_id,
                          self._original)
            for tty in self._ttys:
                write_tty(tty, OSC6_RESET, _open=self._tty_open)
        else:
            rename_window(self._runner, self._bin_, self.window_id,
                          self._wait_name(count))
            for tty in self._ttys:
                write_tty(tty, self._fill, _open=self._tty_open)

    def _restore(self) -> None:
        # cancel the Dock bounce BEFORE the tab reset: a wait that ended
        # (answered, or read via focus dwell) must leave no bounce behind
        self._attention(False)
        if self._original is not None:
            restored = rename_window(self._runner, self._bin_,
                                     self.window_id, self._original)
            for tty in self._ttys:
                write_tty(tty, OSC6_RESET, _open=self._tty_open)
            if restored:
                # Ownership released: a window rename the user makes
                # afterwards must survive animator exit. A FAILED rename
                # keeps both the name and the stored value: the store is
                # the only handle the startup sweep needs to heal the
                # stranded WAIT later.
                self._store("blink_name", None)
                self._original = None
                if not self._restored_logged:
                    self._log(f"blink restore window={self.window_id}")
                    self._restored_logged = True
        self._blinking = False

    # -- animator surface -------------------------------------------------

    def on_text(self, text: str | None, now: float,
                pane_text: str | None = None) -> None:
        """One animator tick: gate check, phase flip on the interval.

        ``pane_text`` is the caller's optional raw pane capture (the
        sibling pane in the animator, the CC pane in the watcher): a live
        selection prompt counts as a gate source even when the progress
        data file carries no marker: the status line is not invoked while
        CC waits on a question, so the file would stay stale (live bug
        2026-11-07).
        """
        if not self.enabled:
            return
        try:
            count = sum((text or "").count(m) for m in GATE_MARKERS)
            pane_ask = pane_text is not None and ask_visible(pane_text)
            if pane_ask:
                count += 1
            gated = count > 0
            # Dock bounce sources (issues #59, #60): the blocked and ask
            # families always arm; the reply marker arms too unless
            # blink_reply_attention is off.
            waiting = bool(pane_ask
                           or (text or "").count(MARKER_BLOCKED)
                           or (text or "").count(MARKER_ASK)
                           or (self._reply_attention
                               and (text or "").count(MARKER_REPLY)))
            if gated and not self._blinking:
                self._start(now, waiting)
                return
            if not self._blinking:
                return
            if not gated:
                self._restore()
                return
            self._attention(waiting)
            if now - self._last_toggle >= self._interval:
                self._last_toggle = now
                self._phase_own = not self._phase_own
                self._apply(count)
        except Exception:
            pass

    def on_exit(self) -> None:
        """Animator is leaving: restore name and tab color (idempotent)."""
        if not self.enabled:
            return
        try:
            if self._blinking or self._original is not None:
                # covers the mid-blink exit AND the retry of a falling-edge
                # rename that tmux refused; _restore releases ownership on
                # success, so repeat calls are no-ops
                self._restore()
        except Exception:
            pass

    def rearm_attention(self) -> None:
        """Re-write the Dock bounce while it is still armed (issue #61).

        macOS only bounces a BACKGROUNDED app, so the edge-triggered
        "yes" of ``_attention`` can land while the terminal is frontmost
        and get swallowed. The caller (``AppBounce``) asks for a re-write
        when the app leaves the foreground. Silent unless armed: a wait
        that ended (answered, or read via focus dwell) must not come
        back to life here.
        """
        if not self._attention_armed:
            return
        for tty in self._ttys:
            write_tty(tty, OSC1337_ATTENTION_ON, _open=self._tty_open)
        self._log(f"attention rearmed window={self.window_id}")


class AppBounce:
    """Re-fire armed Dock bounces when the terminal app leaves the foreground.

    Issue #61 (verified live 2026-11-12): macOS bounces the Dock of a
    BACKGROUNDED application only. ``Blinker._attention`` writes "yes"
    once, at the edge where the wait opens - if the user is still inside
    iTerm2 at that moment (another window or tab) the system swallows
    the bytes and nothing retries when the app finally goes away. This
    coordinator watches the frontmost app on the caller's ~1 s tick and
    re-writes each still-armed blinker exactly on the observed
    foreground-to-background edge. No periodic spam: holding in the
    background re-fires nothing. A probe that yields None (or raises)
    means "no info": state is held and nothing fires, the safe degrade
    to the pre-#61 behavior.
    """

    # App names whose Dock is the one that bounces; anything else counts
    # as background. Non-iTerm2 terminals receive a harmless "yes"
    # rewrite (unknown OSC sequences are ignored there).
    TERMINAL_APPS = frozenset({"iTerm2", "iTerm"})

    def __init__(self, blinkers, *, frontmost_app=None):
        self._blinkers = list(blinkers)
        self._frontmost_app = frontmost_app
        self._was_bg = None   # no observed reading yet: never fire blind

    def tick(self, t: float) -> None:
        """One ~1 s tick: re-fire each armed blinker on the bg edge."""
        probe = self._frontmost_app
        if probe is None:
            return
        # issue #115: no armed bounce, nothing to re-fire - skip the probe
        # (every osascript launch leaks a WindowServer port). The edge
        # state restarts unobserved so a later arm never fires blind.
        if not any(getattr(b, "_attention_armed", True)
                   for b in self._blinkers):
            self._was_bg = None
            return
        try:
            app = probe()
        except Exception:
            app = None
        if app is None:
            return
        bg = app not in self.TERMINAL_APPS
        if bg and self._was_bg is False:
            for blinker in self._blinkers:
                try:
                    blinker.rearm_attention()
                except Exception:
                    pass
        self._was_bg = bg


class FocusWatcher:
    """Focus-dwell suppression shared by the poller and the animator.

    User directive 2026-11-07: any blink falls silent once the user has
    looked at the tab for ``dwell_ticks`` consecutive ticks; answering is
    not required. The caller ticks once per ~1 s with a composite key
    describing the waiting situation (blocked reason, reply ts, region
    text); a changed key (new needs-human reason, new dialog, new reply)
    reads as unread again and the blink re-arms. The read state persists
    in the caller's store (``read`` key, window-namespaced by the store)
    so a runner restart does not re-blink a situation the user already
    saw.

    ``frontmost``/``clients`` default to None, which DISABLES dwell: the
    test suite and any non-focusable context must never exec the real
    osascript/tmux probes; a reply blink then self-fades (poller rule)
    and blocking states keep blinking (builder call).
    """

    def __init__(self, store, *, frontmost=None, clients=None,
                 dwell_ticks: int = 3, label: str | None = None,
                 log=_debug_line):
        self._store = store
        self._frontmost = frontmost
        self._clients = clients
        self._dwell_ticks = dwell_ticks
        self._dwell = 0
        self._last_key = None
        # Decision diagnostics (2026-11-07 live incident: a blink stayed
        # lit while the user watched and nothing in blink.log said why).
        # Edge-triggered only: one line per STATE change, never per poll.
        self._label = f" {label}" if label else ""
        self._log = log
        self._outcome = None
        # reply re-arm (issue #78): while the caller holds an unanswered
        # dwell-read reply it arms the watcher; the armed probes record
        # the focused-to-unfocused edge (``lost_at``) even on ticks where
        # the dwell path would not probe at all (empty key, stored read).
        self.armed = False
        self.lost_at = None
        self._was_focused = False
        self._last_front = None

    def _note(self, event: str, key: str, extra: str = "") -> None:
        if self._log is None:
            return
        try:
            self._log(f"focus {event}{self._label} key={key[:60]!r}{extra}")
        except Exception:
            pass

    def _probe(self, t: float, key: str) -> "bool | None":
        """One focus probe; tracks the focused-to-unfocused edge (#78).

        Returns the focused verdict; None when no focus source is wired
        (dwell stays disabled). The edge is what the callers' re-arm
        ladders gate on, so it survives even while the key is suppressed.
        """
        if self._frontmost is None or self._clients is None:
            return None
        front = None
        focused = False
        outcome = "error"
        try:
            front = self._frontmost()
            self._last_front = front
            if front is None:
                outcome = "none"
            else:
                focused = front in self._clients()
                outcome = "focus" if focused else "idle"
        except Exception:
            outcome = "error"
        if outcome != self._outcome:
            self._note(f"probe-{outcome}", key,
                       f" front={front!r}" if front is not None else "")
            self._outcome = outcome
        if focused:
            self._was_focused = True
        elif self._was_focused:
            self.lost_at = t
            self._was_focused = False
            self._note("lost", key)
        return focused

    def rearm(self) -> None:
        """Make the current key unread again (issue #78 reply re-arm).

        Drops the stored read (and the dwell counters) so a situation the
        user already acknowledged blinks again - used when the user takes
        the window to the background while a reply is still unanswered.
        The lost edge goes with it: the next loss must be a fresh edge.
        """
        try:
            self._store("read", None)
        except Exception:
            pass
        self._dwell = 0
        self._last_key = None
        self.lost_at = None
        self._was_focused = False

    def tick(self, t: float, key: str, on_read=None) -> bool:
        """One poll tick; True means the blink must be suppressed now.

        ``t`` rides in with the caller's clock (one ``_now()`` per tick
        stays the poller's single-clock rule); ``on_read(key)`` runs
        exactly once when the dwell is reached (never on a stored hit),
        letting the caller consume the ledger entry behind the blink.
        """
        if not key:
            self._dwell = 0
            self._last_key = None
            if self.armed:
                self._probe(t, key)
            return False
        try:
            stored = self._store("read")
        except Exception:
            stored = None
        if stored == key:
            if self._outcome != "read":
                self._note("suppress-stored", key)
                self._outcome = "read"
            self._dwell = 0
            if self.armed:
                # #78: the read holds and the key is stable, so the
                # dwell path below would never probe; the armed probe is
                # the only thing that can see the user leave the tab.
                self._probe(t, key)
            return True
        focused = self._probe(t, key)
        if focused is None:
            self._dwell = 0
            return False
        if not focused:
            self._dwell = 0
            self._last_key = key
            return False
        if key != self._last_key:
            # USER DIRECTIVE 2026-11-08 (screen recordings 06:19/06:33):
            # a fresh situation that lands while the user ALREADY looks at
            # the tab is read on the spot (dwell armed so this same tick
            # suppresses) - the old grace flashed the foreground tab for
            # 2-3 s before the dwell caught up. The dwell still measures
            # continuous focus on an already-known key (the short-glance
            # guard survives), and a watcher that never observed any key
            # yet (respawn mid-blink: last_key None) still blinks first.
            self._note("rearm", key)
            self._dwell = (self._dwell_ticks - 1
                           if self._last_key is not None else 0)
            self._last_key = key
        self._dwell += 1
        if self._dwell < self._dwell_ticks:
            return False
        self._dwell = 0
        self.lost_at = None
        self._note("suppress", key, f" front={self._last_front!r}")
        try:
            self._store("read", key)
        except Exception:
            pass
        if on_read is not None:
            try:
                on_read(key)
            except Exception:
                pass
        return True
