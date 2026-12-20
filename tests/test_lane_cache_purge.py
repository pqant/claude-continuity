"""B5: the Design 8.4 SINGLE-EXCEPTION targeted purge of
``~/.claude/mcp-needs-auth-cache.json`` on the lane launch + rotator
paneless-spawn paths (C101 poison: a claude-mem entry makes EVERY later
session skip the server spawn; C103: one user-level file keyed by SERVER
NAME, so a wholesale ``{}`` wipe of other servers' registrations is
forbidden). Gate matrix (Design 8.2/T1): flag OFF / LANES_OFF /
CC_CONTINUITY=0 / non-lane dir all leave the cache byte-untouched.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from cc_continuity import config, lane, launch, rotator
from test_lane_add import lane_env, src  # noqa: F401  (shared fixtures)

CM_KEY = "plugin:claude-mem:mcp-search"
OTHER_KEY = "mcp__some-other__server"


def _cache(tmp_path, monkeypatch, obj):
    """A fake $HOME/.claude/mcp-needs-auth-cache.json with ``obj`` inside."""
    monkeypatch.setenv("HOME", str(tmp_path / "fh"))
    path = tmp_path / "fh" / ".claude" / "mcp-needs-auth-cache.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(obj if isinstance(obj, str)
                    else json.dumps(obj), encoding="utf-8")
    return path


def _capsule(lane_env):
    meta = lane.lane_add(lane_env, "alpha")
    return Path(meta["clone_path"])


# ------------------------------------------------- targeted purge, unit


def test_purge_removes_only_claude_mem(tmp_path, monkeypatch):
    path = _cache(tmp_path, monkeypatch, {
        CM_KEY: {"timestamp": 1700000000000, "id": "099ca7e9f00ce674"},
        OTHER_KEY: {"timestamp": 1700000000001, "id": "deadbeef"},
    })
    res = lane.purge_needs_auth_cache(path)
    assert res["removed"] == [CM_KEY]
    assert res["kept"] == [OTHER_KEY]
    left = json.loads(path.read_text(encoding="utf-8"))
    assert left == {OTHER_KEY: {"timestamp": 1700000000001,
                                "id": "deadbeef"}}  # verbatim carry-over
    assert not (path.parent / (path.name + ".cc-tmp")).exists()


def test_purge_missing_file_is_noop_never_created(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "fh"))
    path = tmp_path / "fh" / ".claude" / "mcp-needs-auth-cache.json"
    res = lane.purge_needs_auth_cache(path)
    assert res["purged"] is False
    assert not path.exists()


def test_purge_empty_cache_not_rewritten(tmp_path, monkeypatch):
    path = _cache(tmp_path, monkeypatch, {})
    before = path.read_bytes()
    res = lane.purge_needs_auth_cache(path)
    assert res == {"purged": False, "removed": [], "kept": []}
    assert path.read_bytes() == before  # byte-identical no-op


@pytest.mark.parametrize("junk", ["{not json", "[]", "null", "\"x\""])
def test_purge_leaves_unparseable_content_untouched(tmp_path, monkeypatch,
                                                    junk):
    path = _cache(tmp_path, monkeypatch, junk)
    res = lane.purge_needs_auth_cache(path)
    assert res["purged"] is False
    assert path.read_text(encoding="utf-8") == junk


# ------------------------------------------------------- launch gate (T1)


def test_launch_seal_purges_in_lane_dir(lane_env, tmp_path, monkeypatch):
    clone = _capsule(lane_env)
    path = _cache(tmp_path, monkeypatch, {
        CM_KEY: {"timestamp": 1, "id": "x"}, OTHER_KEY: {"timestamp": 2,
                                                         "id": "y"}})
    cfg = config.load_config(cwd=clone)
    launch._lane_launch_seal(cfg, clone)
    left = json.loads(path.read_text(encoding="utf-8"))
    assert left == {OTHER_KEY: {"timestamp": 2, "id": "y"}}


def test_launch_seal_flag_off_untouched(lane_env, tmp_path, monkeypatch):
    clone = _capsule(lane_env)
    (clone / ".claude" / "continuity.json").unlink()
    path = _cache(tmp_path, monkeypatch, {CM_KEY: {"timestamp": 1, "id": "x"}})
    before = path.read_bytes()
    launch._lane_launch_seal(config.load_config(cwd=clone), clone)
    assert path.read_bytes() == before


def test_launch_seal_main_checkout_flag_on_purges(lane_env, src, tmp_path,
                                                  monkeypatch):
    # Reviewer rule (cp-312 fix 1): the lane session EXIT writes the poison
    # entry; the return to the main session launches on the MAIN checkout -
    # targeted purge must fire there too (flag-ON project, dir-is-lane false).
    path = _cache(tmp_path, monkeypatch, {
        CM_KEY: {"timestamp": 1, "id": "x"}, OTHER_KEY: {"timestamp": 2,
                                                         "id": "y"}})
    launch._lane_launch_seal(config.load_config(cwd=src), src)
    assert json.loads(path.read_text(encoding="utf-8")) == {
        OTHER_KEY: {"timestamp": 2, "id": "y"}}


def test_launch_seal_main_no_mem_key_byte_identical(lane_env, src, tmp_path,
                                                    monkeypatch):
    # Design 8.6: with no claude-mem key the seal leaves the file's bytes
    # exactly as they were (byte-identity for the flag-ON main checkout).
    path = _cache(tmp_path, monkeypatch, {OTHER_KEY: {"timestamp": 2,
                                                      "id": "y"}})
    before = path.read_bytes()
    launch._lane_launch_seal(config.load_config(cwd=src), src)
    assert path.read_bytes() == before


def test_launch_seal_other_project_flag_off_untouched(cc_home, src, tmp_path,
                                                      monkeypatch):
    # T6: a project that never opened the flag sees no cache change, main
    # checkout included.
    monkeypatch.setenv("CC_CONTINUITY_LANES_ROOT", str(tmp_path / "cc-lanes"))
    path = _cache(tmp_path, monkeypatch, {CM_KEY: {"timestamp": 1, "id": "x"}})
    before = path.read_bytes()
    launch._lane_launch_seal(config.load_config(cwd=src), src)
    assert path.read_bytes() == before


def test_launch_seal_kill_switches_untouched(lane_env, cc_home, tmp_path,
                                             monkeypatch):
    clone = _capsule(lane_env)
    path = _cache(tmp_path, monkeypatch, {CM_KEY: {"timestamp": 1, "id": "x"}})
    before = path.read_bytes()
    (cc_home / "LANES_OFF").write_text("", encoding="utf-8")
    launch._lane_launch_seal(config.load_config(cwd=clone), clone)
    assert path.read_bytes() == before
    (cc_home / "LANES_OFF").unlink()
    monkeypatch.setenv("CC_CONTINUITY", "0")  # kills everything (8.2 head)
    launch._lane_launch_seal(config.load_config(cwd=clone), clone)
    assert path.read_bytes() == before


# ------------------------------------------------------- rotator gate (T1)


def test_rotator_seal_purges_and_logs(lane_env, cc_home, tmp_path,
                                      monkeypatch):
    clone = _capsule(lane_env)
    path = _cache(tmp_path, monkeypatch, {
        CM_KEY: {"timestamp": 1, "id": "x"}, OTHER_KEY: {"timestamp": 2,
                                                         "id": "y"}})
    rotator._lane_spawn_seal(config.load_config(cwd=clone), clone)
    assert json.loads(path.read_text(encoding="utf-8")) == {
        OTHER_KEY: {"timestamp": 2, "id": "y"}}
    line = (cc_home / "logs" / "events.log").read_text(encoding="utf-8")
    assert "needs-auth cache" in line


def test_rotator_seal_main_successor_purges(lane_env, src, cc_home, tmp_path,
                                            monkeypatch):
    # Same hole, rotator side (cp-312 fix 1): a paneless successor of the
    # MAIN chain on a flag-ON project must not spawn claude-mem poisoned.
    path = _cache(tmp_path, monkeypatch, {
        CM_KEY: {"timestamp": 1, "id": "x"}, OTHER_KEY: {"timestamp": 2,
                                                         "id": "y"}})
    rotator._lane_spawn_seal(config.load_config(cwd=src), src)
    assert json.loads(path.read_text(encoding="utf-8")) == {
        OTHER_KEY: {"timestamp": 2, "id": "y"}}
    assert "needs-auth cache" in (cc_home / "logs" / "events.log").read_text(
        encoding="utf-8")


def test_rotator_seal_flag_off_untouched(lane_env, cc_home, tmp_path,
                                         monkeypatch):
    clone = _capsule(lane_env)
    (clone / ".claude" / "continuity.json").unlink()
    path = _cache(tmp_path, monkeypatch, {CM_KEY: {"timestamp": 1, "id": "x"}})
    before = path.read_bytes()
    rotator._lane_spawn_seal(config.load_config(cwd=clone), clone)  # OFF+lane
    # and a never-flagged dir (no project file above it): flag OFF -> no-op
    rotator._lane_spawn_seal(config.load_config(cwd=clone.parent),
                             clone.parent)
    assert path.read_bytes() == before


def test_rotator_seal_never_raises(lane_env, tmp_path, monkeypatch):
    # HOME points at a directory where the cache path cannot be read as
    # JSON (a DIRECTORY at the cache path): the seal must swallow it.
    clone = _capsule(lane_env)
    monkeypatch.setenv("HOME", str(tmp_path / "fh"))
    bad = tmp_path / "fh" / ".claude" / "mcp-needs-auth-cache.json"
    bad.mkdir(parents=True)
    rotator._lane_spawn_seal(config.load_config(cwd=clone), clone)  # no raise


# ------------------------- Fix 4 (cp-316): wait_then_purge (worker body)


def _dead_pid():
    """A pid that is certainly gone: run + reap a trivial child."""
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def test_wait_then_purge_dead_pid_purges_once():
    """Worker body: while the CC pid lives NOTHING is purged; the moment
    it is gone the purge runs EXACTLY once."""
    hits = []
    assert lane.wait_then_purge(_dead_pid(), poll_s=0.01, timeout_s=5.0,
                                purge=lambda: hits.append(1)) is True
    assert hits == [1]


def test_wait_then_purge_live_pid_times_out_without_purge():
    """CC never died within the window: leave the entry alone (the flag-ON
    main-launch seal purge stays as the backstop)."""
    hits = []
    assert lane.wait_then_purge(os.getpid(), poll_s=0.01, timeout_s=0.05,
                                purge=lambda: hits.append(1)) is False
    assert hits == []


def test_wait_then_purge_real_cache_after_pid_death(tmp_path, monkeypatch):
    """Integration through the DEFAULT purge: fake $HOME cache keeps other
    servers, loses only the claude-mem entry, after the pid dies."""
    path = _cache(tmp_path, monkeypatch, {CM_KEY: 179, OTHER_KEY: 456})
    assert lane.wait_then_purge(_dead_pid(), poll_s=0.01, timeout_s=5.0) \
        is True
    assert json.loads(path.read_text(encoding="utf-8")) == {OTHER_KEY: 456}
