"""B4 hooks (lane-isolation spec): SessionEnd raw-transcript copy (Design
4.2, test T3) + PreToolUse claude-mem bucket seal (item 12c, test T8),
under the Design 8 gate contract: T1 (flag OFF - the lane module is never
imported/called by a hook) and T2 (flag ON, non-lane dir - no lane side
effects at all). Hooks run end-to-end through common.run_event with the
real cli.HOOK_HANDLERS (hookutil), the capsule is a real clone via
lane_add, and $HOME is faked per test when the canonical transcript
location is involved (test_lane_lifecycle pattern).
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from cc_continuity import lane, notify
import hookutil
from hookutil import InlineEmitSub
from test_lane_add import lane_env, src  # noqa: F401  (shared fixtures)
from test_lane_lifecycle import _canon, _launch_ok, _runner_ok  # noqa: F401


@pytest.fixture(autouse=True)
def _captured_workers(monkeypatch):
    """Fix 4 (cp-316): a successful lane copy detaches a purge worker; the
    suite captures the spawn instead of letting real children poll for
    ~30s. Only the session_end module's ``subprocess`` name is replaced;
    ``run`` stays the real one (the progress-pane cleanup uses it)."""
    from cc_continuity.hooks import session_end
    calls = []

    class _Sub:
        Popen = staticmethod(lambda *a, **k: calls.append((a, k)))
        run = staticmethod(subprocess.run)
        DEVNULL = subprocess.DEVNULL
    monkeypatch.setattr(session_end, "subprocess", _Sub)
    return calls

SID = hookutil.SID
SEARCH = "mcp__plugin_claude-mem_mcp-search__search"
WORKFLOW = "mcp__plugin_claude-mem_mcp-search__important_workflow"
OBSERVATIONS = "mcp__plugin_claude-mem_mcp-search__get_observations"


def _capsule(lane_env):
    """A real capsule; returns (clone path, meta). The clone carries the
    project-scoped flag file (lane add, Design 8.1b), the source repo the
    flag via the lane_env fixture."""
    meta = lane.lane_add(lane_env, "alpha")
    return Path(meta["clone_path"]), meta


def _registered_capsule(lane_env):
    clone, meta = _capsule(lane_env)
    hookutil.register_session(clone)
    return clone, meta


# ------------------------------------------------------- T1: flag OFF


def test_t1_session_end_flag_off_never_touches_lane(lane_env, monkeypatch):
    clone, meta = _capsule(lane_env)
    (clone / ".claude" / "continuity.json").unlink()  # flag OFF in the capsule

    def boom(*a, **k):
        raise AssertionError("lane module must not be reached (T1)")

    monkeypatch.setattr(lane, "lane_meta", boom)
    monkeypatch.setattr(lane, "lane_session_end_copy", boom)
    # payload transcript is /tmp/fake (absent); nothing may be created
    assert hookutil.run_hook("SessionEnd", hookutil.payload(
        "SessionEnd", clone, reason="other")) == 0
    assert not (Path(meta["data_root"]) / "transcripts" / f"{SID}.jsonl").exists()


def test_t1_pre_tool_flag_off_never_touches_lane(lane_env, monkeypatch,
                                                 capsys):
    clone, meta = _registered_capsule(lane_env)
    (clone / ".claude" / "continuity.json").unlink()

    def boom(*a, **k):
        raise AssertionError("lane module must not be reached (T1)")

    monkeypatch.setattr(lane, "lane_meta", boom)
    p = hookutil.payload("PreToolUse", clone, tool_name=SEARCH,
                         tool_input={})
    assert hookutil.run_hook("PreToolUse", p) == 0
    # unscoped search passes through: with the flag OFF the seal is off
    # (the permanent settings.local.json deny of the six tools is the
    # outer fail-safe - Design 3 keeps them DENIED while the template ships)
    assert hookutil.stdout_json(capsys) is None


# --------------------------------------------------- T2: flag ON, non-lane


def test_t2_flag_on_non_lane_dir_has_no_lane_side_effects(lane_env, cc_home,
                                                          capsys):
    lane.lane_add(lane_env, "alpha")  # the capsule exists, but we close in src
    # src carries lanes_enabled=true via the lane_env fixture (flag ON)
    assert hookutil.run_hook("SessionEnd", hookutil.payload(
        "SessionEnd", src, reason="other")) == 0
    out = hookutil.stdout_json(capsys)
    assert out is None  # SessionEnd prints nothing, today and with lanes ON
    ev = cc_home / "logs" / "events.log"
    assert not ev.is_file() or "lane" not in ev.read_text(encoding="utf-8")
    # no data-root transcripts were produced for the non-lane dir
    base = cc_home / "lanes" / "connector" / "alpha" / "transcripts"
    assert not any(base.iterdir()) if base.is_dir() else True


# ------------------------------------------------ T3: SessionEnd copy


def test_t3_payload_transcript_is_copied_atomic(lane_env, cc_home, tmp_path,
                                                capsys):
    clone, meta = _capsule(lane_env)
    real = tmp_path / "cc-transcript.jsonl"
    real.write_text('{"type":"user"}\nraw line\n', encoding="utf-8")
    p = hookutil.payload("SessionEnd", clone, reason="other",
                         transcript_path=str(real))
    assert hookutil.run_hook("SessionEnd", p) == 0
    copy = Path(meta["data_root"]) / "transcripts" / f"{SID}.jsonl"
    assert copy.read_text(encoding="utf-8") == real.read_text(encoding="utf-8")
    assert not (copy.parent / (copy.name + ".tmp")).exists()  # atomic
    line = (cc_home / "logs" / "events.log").read_text(encoding="utf-8")
    assert "lane transcript copy" in line
    assert hookutil.stdout_json(capsys) is None  # the hook still prints nothing


def test_t3_falls_back_to_canonical_when_payload_path_missing(lane_env,
                                                              tmp_path,
                                                              monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "fh"))
    clone, meta = _capsule(lane_env)
    name = str(clone).replace("/", "-")
    canon = tmp_path / "fh" / ".claude" / "projects" / name / f"{SID}.jsonl"
    canon.parent.mkdir(parents=True, exist_ok=True)
    canon.write_text("canon-jsonl\n", encoding="utf-8")
    # default payload transcript_path points at /tmp/fake (absent)
    assert hookutil.run_hook("SessionEnd", hookutil.payload(
        "SessionEnd", clone, reason="other")) == 0
    copy = Path(meta["data_root"]) / "transcripts" / f"{SID}.jsonl"
    assert copy.read_text(encoding="utf-8") == "canon-jsonl\n"


def test_t3_missing_source_is_silent_no_crash(lane_env, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "fh"))
    clone, meta = _capsule(lane_env)
    assert hookutil.run_hook("SessionEnd", hookutil.payload(
        "SessionEnd", clone, reason="other")) == 0
    assert not (Path(meta["data_root"]) / "transcripts" / f"{SID}.jsonl").exists()


def test_t3_registered_session_close_still_copies(lane_env, monkeypatch,
                                                  tmp_path):
    # a registered close exercises the full handle (ledger/push included) -
    # the copy runs before the early returns and never blocks the close
    clone, meta = _registered_capsule(lane_env)
    monkeypatch.setattr(notify, "subprocess", InlineEmitSub(notify))
    pushes = []
    monkeypatch.setattr(notify, "send", lambda *a, **k: pushes.append((a, k)))
    real = tmp_path / "t.jsonl"
    real.write_text("close-me\n", encoding="utf-8")
    assert hookutil.run_hook("SessionEnd", hookutil.payload(
        "SessionEnd", clone, reason="other",
        transcript_path=str(real))) == 0
    copy = Path(meta["data_root"]) / "transcripts" / f"{SID}.jsonl"
    assert copy.read_text(encoding="utf-8") == "close-me\n"


def test_kill_switch_file_stops_the_copy(lane_env, cc_home, tmp_path):
    clone, meta = _capsule(lane_env)
    (cc_home / "LANES_OFF").write_text("", encoding="utf-8")
    real = tmp_path / "t.jsonl"
    real.write_text("x\n", encoding="utf-8")
    assert hookutil.run_hook("SessionEnd", hookutil.payload(
        "SessionEnd", clone, reason="other",
        transcript_path=str(real))) == 0
    assert not (Path(meta["data_root"]) / "transcripts" / f"{SID}.jsonl").exists()


# ------------------------------ Fix 4 (cp-316): lane-exit purge worker


def test_lane_exit_detaches_purge_worker(lane_env, cc_home, tmp_path,
                                         _captured_workers):
    """Cache poison at source: after a SUCCESSFUL lane transcript copy the
    hook detaches ONE worker waiting on this hook's parent pid (the CC
    process); it purges only after CC dies (wait_then_purge)."""
    clone, meta = _capsule(lane_env)
    real = tmp_path / "t.jsonl"
    real.write_text("x\n", encoding="utf-8")
    assert hookutil.run_hook("SessionEnd", hookutil.payload(
        "SessionEnd", clone, reason="other",
        transcript_path=str(real))) == 0
    assert len(_captured_workers) == 1
    (argv,), kw = _captured_workers[0]
    assert argv[0] == sys.executable and argv[1] == "-c"
    assert "wait_then_purge" in argv[2]
    assert argv[3] == str(os.getppid())
    assert kw["start_new_session"] is True
    assert kw["stdin"] is kw["stdout"] is kw["stderr"] is subprocess.DEVNULL
    assert (Path(kw["env"]["PYTHONPATH"]) / "cc_continuity").is_dir()
    ev = (cc_home / "logs" / "events.log").read_text(encoding="utf-8")
    assert "lane exit purge" in ev


def test_no_worker_when_copy_missing(lane_env, tmp_path, monkeypatch,
                                     _captured_workers):
    """No copy = no worker: an absent transcript never purges (the copy
    gate runs before the spawn)."""
    monkeypatch.setenv("HOME", str(tmp_path / "fh"))
    clone, meta = _capsule(lane_env)
    assert hookutil.run_hook("SessionEnd", hookutil.payload(
        "SessionEnd", clone, reason="other")) == 0
    assert _captured_workers == []


def test_no_worker_for_main_checkout_session(lane_env, _captured_workers):
    """Lane-dir gate: a flag-ON MAIN CHECKOUT close copies nothing and
    spawns nothing (the main chain's cache behavior stays untouched,
    Design 8.1b T6 semantics)."""
    lane.lane_add(lane_env, "alpha")  # src carries the flag via lane_env
    assert hookutil.run_hook("SessionEnd", hookutil.payload(
        "SessionEnd", src, reason="other")) == 0
    assert _captured_workers == []


# -------------------------------------------------------- T8: bucket seal


def test_t8_missing_project_is_denied(lane_env, capsys):
    clone, meta = _registered_capsule(lane_env)
    assert hookutil.run_hook("PreToolUse", hookutil.payload(
        "PreToolUse", clone, tool_name=SEARCH, tool_input={})) == 0
    out = hookutil.stdout_json(capsys)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    reason = out["hookSpecificOutput"]["permissionDecisionReason"]
    assert "connector-alpha" in reason and "missing" in reason
    assert out["systemMessage"]  # visible (F5 visibility rule)


def test_t8_foreign_bucket_is_denied(lane_env, capsys):
    clone, meta = _registered_capsule(lane_env)
    assert hookutil.run_hook("PreToolUse", hookutil.payload(
        "PreToolUse", clone, tool_name=SEARCH,
        tool_input={"project": "connector"})) == 0
    out = hookutil.stdout_json(capsys)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "connector-alpha" in out["hookSpecificOutput"]["permissionDecisionReason"]


def test_t8_paramless_workflow_is_denied(lane_env, capsys):
    clone, meta = _registered_capsule(lane_env)
    assert hookutil.run_hook("PreToolUse", hookutil.payload(
        "PreToolUse", clone, tool_name=WORKFLOW, tool_input={})) == 0
    assert hookutil.stdout_json(capsys)["hookSpecificOutput"][
        "permissionDecision"] == "deny"


def test_t8_own_bucket_passes(lane_env, capsys):
    clone, meta = _registered_capsule(lane_env)
    assert hookutil.run_hook("PreToolUse", hookutil.payload(
        "PreToolUse", clone, tool_name=SEARCH,
        tool_input={"project": "connector-alpha"})) == 0
    assert hookutil.stdout_json(capsys) is None  # silent allow, gate continues


@pytest.mark.parametrize("tool", [OBSERVATIONS, "mcp__plugin_claude-mem_mcp-search__timeline",
                                  "mcp__plugin_claude-mem_mcp-search__dumb_search",
                                  "mcp__plugin_claude-mem_mcp-search__get_tool_uses"])
def test_t8_all_six_search_tools_gated(lane_env, capsys, tool):
    clone, meta = _registered_capsule(lane_env)
    assert hookutil.run_hook("PreToolUse", hookutil.payload(
        "PreToolUse", clone, tool_name=tool, tool_input={})) == 0
    assert hookutil.stdout_json(capsys)["hookSpecificOutput"][
        "permissionDecision"] == "deny"


def test_t8_non_search_tools_untouched(lane_env, capsys):
    clone, meta = _registered_capsule(lane_env)
    for tool, ti in [("Bash", {"command": "git status"}),
                     ("mcp__plugin_claude-mem_mcp-search__work_state_read", {}),
                     ("mcp__plugin_claude-mem_mcp-search__save_memory",
                      {"text": "note"})]:
        assert hookutil.run_hook("PreToolUse", hookutil.payload(
            "PreToolUse", clone, tool_name=tool, tool_input=ti)) == 0
        assert hookutil.stdout_json(capsys) is None


# ------------------------------------------------- lane.py unit seams


def test_lane_bucket_prefers_clone_dir_name():
    assert lane.lane_bucket({"clone_path": "/x/cc-lanes/connector/connector-a",
                             "repo": "connector", "slug": "a"}) == "connector-a"
    assert lane.lane_bucket({"repo": "connector", "slug": "a"}) == "connector-a"
    assert lane.lane_bucket({}) is None


def test_lane_pre_tool_guard_rejects_wrong_types():
    meta = {"clone_path": "/x/connector-a"}
    out = lane.lane_pre_tool_guard(meta, SEARCH, {"project": 7})
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    out = lane.lane_pre_tool_guard(meta, SEARCH, {"project": ["connector-a"]})
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_lane_session_end_copy_requires_sid():
    meta = {"data_root": "/x", "clone_path": "/x/c-a"}
    assert lane.lane_session_end_copy(meta, "")["copied"] is False


# --------------------------------- SessionEnd records the session id (#124)
#
# Design 4.4 bookkeeping goes automatic: after the raw .jsonl copy
# SUCCEEDS, close also records the session id into meta.json exactly as
# lane_suspend does today - making suspend fully optional for a correct
# resume (first rung of the 4.3 ladder, no project.json scan needed).


def test_session_end_records_session_id_in_meta(lane_env, tmp_path):
    clone, meta = _capsule(lane_env)
    real = tmp_path / "cc-transcript.jsonl"
    real.write_text('{"type":"user"}\n', encoding="utf-8")
    assert hookutil.run_hook("SessionEnd", hookutil.payload(
        "SessionEnd", clone, reason="other",
        transcript_path=str(real))) == 0
    on_disk = json.loads((Path(meta["data_root"]) / "meta.json")
                        .read_text(encoding="utf-8"))
    assert on_disk.get("session_id") == SID


def test_session_end_without_copy_does_not_record_id(lane_env, tmp_path,
                                                     monkeypatch):
    # the record is bound to the copy SUCCESS only: no source -> the close
    # stays as today (missing source reported, never raised) and meta.json
    # gains no id that could mislead the resume ladder
    monkeypatch.setenv("HOME", str(tmp_path / "fh"))
    clone, meta = _capsule(lane_env)
    assert hookutil.run_hook("SessionEnd", hookutil.payload(
        "SessionEnd", clone, reason="other")) == 0  # /tmp/fake absent
    on_disk = json.loads((Path(meta["data_root"]) / "meta.json")
                        .read_text(encoding="utf-8"))
    # lane_add seeds session_id: None - the contract is "no usable id"
    assert not on_disk.get("session_id")


def test_session_end_flag_off_does_not_record_id(lane_env, tmp_path):
    # T1 contract for the new write: flag OFF -> lane module never reached,
    # meta.json byte-untouched (a stale pre-existing id must survive as-is)
    clone, meta = _capsule(lane_env)
    (clone / ".claude" / "continuity.json").unlink()  # flag OFF in the capsule
    mp = Path(meta["data_root"]) / "meta.json"
    stale = dict(meta)
    stale["session_id"] = "PRE-EXISTING"
    mp.write_text(json.dumps(stale), encoding="utf-8")
    real = tmp_path / "cc-transcript.jsonl"
    real.write_text('{"type":"user"}\n', encoding="utf-8")
    assert hookutil.run_hook("SessionEnd", hookutil.payload(
        "SessionEnd", clone, reason="other",
        transcript_path=str(real))) == 0
    on_disk = json.loads(mp.read_text(encoding="utf-8"))
    assert on_disk["session_id"] == "PRE-EXISTING"
    assert not (Path(meta["data_root"]) / "transcripts"
                / f"{SID}.jsonl").exists()


def test_resume_after_close_without_suspend(lane_env, tmp_path, monkeypatch):
    """#124 acceptance: close a lane session (no suspend ever called), then
    `lane resume` - the recorded id is the FIRST rung and the data-root copy
    is restored to the exact original path (C64)."""
    monkeypatch.setenv("HOME", str(tmp_path / "fh"))
    clone, meta = _capsule(lane_env)
    real = tmp_path / "t.jsonl"
    real.write_text("prompt-answer\n", encoding="utf-8")
    assert hookutil.run_hook("SessionEnd", hookutil.payload(
        "SessionEnd", clone, reason="other",
        transcript_path=str(real))) == 0
    lc = _launch_ok(monkeypatch)
    assert lane.lane_resume(lane_env, "alpha", runner=_runner_ok([])) == 0
    assert lc == [(["--resume", SID], meta["clone_path"])]
    canon = _canon(tmp_path / "fh", meta, SID)
    assert canon.read_text(encoding="utf-8") == "prompt-answer\n"
