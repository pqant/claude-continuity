"""SessionEnd hook (PRD §9).

Ledger entry with reason; if reason == ``clear`` while state is ``ROTATING``,
log it to ``events.log`` (successor confirmation happens at SessionStart,
Phase 6). If reason == ``resume``, the startup's process was abandoned
when it resumed a different conversation (relaunch with --continue): mark
the session ``off`` so it does not linger as a live zombie in scans
(regression 2026-09-27 047).

Phase 30: the ledger entry is always appended, but the PUSH goes through
the end-churn guard (``_end_push_allowed``) — a third-party app that
re-spawns ``claude`` in the same project every minute used to push once
a minute, indefinitely (live: ClaudeBar probe, 89 pushes / ~90 min).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

from .. import atomic, config, ledger, notify, paths, state
from .common import HookContext, log_error, log_event

#: End-churn guard (Phase 30): >=3 session_end entries in the last
#: SESSION_END_PUSH_STORM_WINDOW_S open a SESSION_END_PUSH_COOLDOWN_S
#: suppression window for the push (the ledger entry is never touched).
SESSION_END_PUSH_STORM_WINDOW_S = 10 * 60
SESSION_END_PUSH_STORM_THRESHOLD = 3
SESSION_END_PUSH_COOLDOWN_S = 30 * 60


def handle(ctx: HookContext) -> dict | None:
    _lane_session_end(ctx)
    reason = ctx.payload.get("reason")
    if not isinstance(reason, str) or not reason:
        reason = "other"
    if ctx.session is None:
        return None
    ledger.append(ctx.session_dir, {"type": "session_end", "reason": reason})
    if _end_push_allowed(ctx):
        notify.safe_send(ctx.cfg, "session_end",
                         slug=notify.project_slug(ctx.session["project_key"]),
                         nnn=int(ctx.session["nnn"]), reason=reason,
                         sid=ctx.session.get("session_id"))
    if reason == "clear" and ctx.session.get("state") == "ROTATING":
        log_event(
            f"SessionEnd reason=clear while state=ROTATING "
            f"(project {ctx.session['project_key']}, session {ctx.session['nnn']:03d})"
        )
    if reason == "resume":
        # regression 2026-09-27 047: this startup's process was abandoned
        # the moment it resumed a different conversation (relaunch with
        # --continue registers a new sid first). Switch it off so it never
        # lingers as a live zombie in watchdog/digest scans — off flag
        # only, no state transition, no extra notify.
        try:
            state.update_fields(ctx.session["project_key"],
                                int(ctx.session["nnn"]), off=True)
        except Exception:
            log_error("SessionEnd(resume): marking session off failed")
    _cleanup_progress_pane()
    return None


def _lane_session_end(ctx: HookContext, *, spawn=None) -> None:
    """Design 4.2 (test T3, build B4): at EVERY session close in a lane dir
    the RAW ``.jsonl`` is copied to ``<data-root>/transcripts/<sid>.jsonl``
    (md/html exports are unusable for resume, C55). Runs BEFORE the session
    early-return: a capsule session that never registered must still keep
    its transcript.

    Gate order is the T1 contract: while ``lanes_enabled`` is False the
    lane module is NEVER imported, let alone called; the flag is read from
    the already-resolved cfg (payload cwd → project
    ``.claude/continuity.json``, Design 8.1b) and the kill switches
    (LANES_OFF file / ``CC_CONTINUITY_LANES=0``) are re-statted on every
    call inside ``lanes_status`` (T5). A non-lane dir falls out at the
    one-stat dir-is-lane test and the hook behaves exactly as before
    (T2). Never raises: a copy failure is an errors.log line, the session
    still ends cleanly.
    """
    try:
        cwd = ctx.payload.get("cwd")
        sid = ctx.payload.get("session_id")
        if not isinstance(cwd, str) or not cwd:
            return
        if not isinstance(sid, str) or not sid:
            return
        # The project layer is resolved for the PAYLOAD cwd (in production
        # the hook's process cwd equals the session cwd; the explicit pass
        # makes the gate independent of where the hook was invoked from).
        if not config.lanes_status(ctx.cfg, cwd=cwd)[0]:
            return
        from .. import lane  # lazy: T1 - flag OFF never imports the module
        meta = lane.lane_meta(cwd)
        if meta is None:
            return
        src = ctx.payload.get("transcript_path")
        res = lane.lane_session_end_copy(meta, sid,
                                         src if isinstance(src, str) else None)
        if res.get("copied"):
            log_event(f"lane transcript copy: {res['to']} "
                      f"({res.get('size')} bytes, sid {sid})")
            # cache poison at source (cp-316 review): only a LANE dir gets
            # here (meta above is None for a main-checkout session) - the
            # main chain keeps today's cache behavior untouched.
            _spawn_lane_exit_purge(os.getppid(), spawn=spawn)
    except Exception:
        log_error("SessionEnd(lane): transcript copy failed")


_LANE_PURGE_WORKER_SRC = (
    "import sys; "
    "from cc_continuity import lane; "
    "lane.wait_then_purge(int(sys.argv[1]))"
)


def _spawn_lane_exit_purge(ppid, *, spawn=None) -> None:
    """Detach the lane-exit purge worker (cp-316 cache-poison fix). CC
    2.1.209 marks claude-mem into ``~/.claude/mcp-needs-auth-cache.json``
    at session END even after a clean connect (C101); the next flag-less
    project then skips the server's spawn entirely. The flag-ON main-launch
    seal purge stays as the backstop; at a LANE session end the poison is
    now closed AT SOURCE: a detached child waits for this hook's parent pid
    (the CC process) to die, then removes ONLY the claude-mem entry
    (lane.wait_then_purge -> purge_needs_auth_cache). start_new_session
    detaches it from the hook's process group; PYTHONPATH is pinned to the
    package parent so the child imports the SAME cc_continuity the hook
    runs. ``spawn`` is the injectable Popen for tests. Never raises."""
    try:
        pkg_parent = os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        env = dict(os.environ, PYTHONPATH=pkg_parent)
        (spawn or subprocess.Popen)(
            [sys.executable, "-c", _LANE_PURGE_WORKER_SRC, str(ppid)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True, env=env)
        log_event(f"lane exit purge: worker detached (waiting on pid {ppid})")
    except Exception:
        log_error("SessionEnd(lane): exit purge worker spawn failed")


def _end_push_allowed(ctx: HookContext) -> bool:
    """The Phase 30 end-churn guard; decides only the PUSH, never the
    ledger append (audit data). Never raises — any error fails OPEN
    (the push goes).

    Two triggers, one mechanism (the project's ``push-suppress.json``,
    one event-log line per opened window):

    * declared (Phase 30.1) — the project key is in config's
      ``session_end_push_suppress_projects`` (a named noise source,
      e.g. a third-party app's probe dir): suppressed from the FIRST
      end and NEVER re-armed — a declared source stays silent, not
      1 push / cooldown.
    * churn — >=``SESSION_END_PUSH_STORM_THRESHOLD`` ``session_end``
      entries in this session's last 10 minutes (live: ClaudeBar
      probe, 89 pushes / ~90 min): the first such end opens a
      suppression window; ends inside the cooldown are silent WITHOUT
      touching the state (a rewrite would re-arm the window forever);
      when the cooldown elapses the next end pushes again and reopens
      the window — a continuing storm stays visible at 1 push /
      cooldown, not 1 / minute.

    A missing or corrupt state file starts a fresh window.
    """
    try:
        now = time.time()
        key = ctx.session["project_key"]
        declared = key in config.session_end_push_suppress(ctx.cfg)
        ends = [e for e in ledger.read(ctx.session_dir)
                if e.get("type") == "session_end"
                and isinstance(e.get("ts"), (int, float))
                and e["ts"] >= now - SESSION_END_PUSH_STORM_WINDOW_S]
        if not declared and len(ends) < SESSION_END_PUSH_STORM_THRESHOLD:
            return True
        st = paths.project_dir(key) / "push-suppress.json"
        fresh = False
        elapsed = False
        try:
            last = json.loads(st.read_text(encoding="utf-8"))["ts"]
            if isinstance(last, (int, float)):
                if now - last < SESSION_END_PUSH_COOLDOWN_S:
                    fresh = True
                else:
                    elapsed = True
        except (OSError, ValueError, KeyError):
            pass  # missing (first window) or corrupt -> open a window
        if fresh:
            return False  # inside the window: silent, state untouched
        atomic.atomic_write_json(st, {"ts": now, "ends": len(ends)})
        if elapsed and not declared:
            # churn window elapsed: the push goes out (the storm stays
            # visible) and the window reopens from this end
            return True
        why = "declared project" if declared else \
            f"churn: {len(ends)} ends in 10m"
        log_event(
            f"session_end push suppressed ({why}, project {key}, "
            f"session {int(ctx.session['nnn']):03d})")
        return False
    except Exception:
        log_error("SessionEnd: push storm guard error (failing open)")
        return True


def _cleanup_progress_pane() -> None:
    """Phase 12 (mode 1): kill the 1-line progress pane of THIS tmux window
    and drop its record entry. The per-window data file is KEPT: the pane
    is dead anyway, and dropping it leaves a recreated pane on the "◆ …"
    placeholder until the next status line render — none comes while the
    model is down (a dropped file is how the pane sat on "…" through a
    30-minute server freeze). The next session's pane sees at most ~2 s of
    stale text before its first render overwrites it.

    The window id is resolved from ``$TMUX_PANE`` (the hook still runs in
    this CC's pane, so it is alive). No env, no record, no entry for this
    window -> no-op. Fully wrapped: the hook must never fail because of
    this.
    """
    try:
        _cleanup_progress_pane_impl()
    except Exception:
        pass


def _cleanup_progress_pane_impl() -> None:
    pane = os.environ.get("TMUX_PANE")
    if not pane:
        return
    from .. import progress_pane  # local: keeps hook imports light

    record = progress_pane._read_pane_record()
    if not record:
        return
    bin_ = os.environ.get("CC_CONTINUITY_TMUX_BIN") or "tmux"
    win = progress_pane._tmux_call(subprocess.run, bin_,
                                   ["display-message", "-p", "-t", pane,
                                    "#{window_id}"])
    # server-scoped key: window ids are per-server, so the bare window id
    # would match (and kill) the OTHER server's entry for the same "@N"
    key = progress_pane._pane_record_key(win) if win else None
    if not key or key not in record:
        return
    entry = record[key]
    pid = entry.get("pane_id") if isinstance(entry, dict) else None
    if pid:
        progress_pane._tmux_call(subprocess.run, bin_,
                                 ["kill-pane", "-t", pid])
    del record[key]
    progress_pane._write_pane_record(record)
    # the per-window data file is intentionally KEPT — see the docstring.
