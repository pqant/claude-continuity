"""B5: the Design 8.4 SINGLE-EXCEPTION targeted purge of
``~/.claude/mcp-needs-auth-cache.json`` on the lane launch + rotator
paneless-spawn paths (C101 poison: a claude-mem entry makes EVERY later
session skip the server spawn; C103: one user-level file keyed by SERVER
NAME, so a wholesale ``{}`` wipe of other servers' registrations is
forbidden). Gate matrix (Design 8.2/T1): flag OFF / LANES_OFF /
CC_CONTINUITY=0 / non-lane dir all leave the cache byte-untouched.
"""

import json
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


def test_launch_seal_non_lane_dir_untouched(lane_env, src, tmp_path,
                                            monkeypatch):
    lane.lane_add(lane_env, "alpha")
    # src carries lanes_enabled=true via lane_env, but src is NOT a lane dir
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


def test_rotator_seal_flag_off_and_non_lane_untouched(lane_env, src, tmp_path,
                                                      monkeypatch):
    clone = _capsule(lane_env)
    (clone / ".claude" / "continuity.json").unlink()
    path = _cache(tmp_path, monkeypatch, {CM_KEY: {"timestamp": 1, "id": "x"}})
    before = path.read_bytes()
    rotator._lane_spawn_seal(config.load_config(cwd=clone), clone)  # OFF+lane
    rotator._lane_spawn_seal(config.load_config(cwd=src), src)      # ON+non-lane
    assert path.read_bytes() == before


def test_rotator_seal_never_raises(lane_env, tmp_path, monkeypatch):
    # HOME points at a directory where the cache path cannot be read as
    # JSON (a DIRECTORY at the cache path): the seal must swallow it.
    clone = _capsule(lane_env)
    monkeypatch.setenv("HOME", str(tmp_path / "fh"))
    bad = tmp_path / "fh" / ".claude" / "mcp-needs-auth-cache.json"
    bad.mkdir(parents=True)
    rotator._lane_spawn_seal(config.load_config(cwd=clone), clone)  # no raise
