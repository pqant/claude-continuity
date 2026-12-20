"""Issue #123: resolve a lane slug from ANY working directory. slug -> lane
is a globally stored fact (meta.json carries repo/clone_path/data_root), so
standing in the right directory is friction without safety value. The rule:
when the cwd-derived lookup misses, scan ``lanes/*/<slug>/meta.json``; one
match -> the command internally cd-s onto that lane and runs the EXACT code
path a capsule invocation runs (mandatory internal cd, NO second foreign-cwd
code path). More than one match -> refuse listing both repos, --repo
disambiguates. Zero matches -> the current error message, unchanged. In-tree
behavior is untouched (the whole lifecycle suite pins it from the repo cwd).
"""

import json
from pathlib import Path

import pytest

from cc_continuity import cli, lane
from test_lane_add import _git, lane_env, src  # noqa: F401  (shared fixtures)
from test_lane_lifecycle import (_canon, _launch_ok, _mk_session,
                                 _runner_ok)  # noqa: F401


def _elsewhere(tmp_path, monkeypatch, name="elsewhere"):
    """A plain directory that is NOT a git repo and not under any lane."""
    d = tmp_path / name
    d.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(d)
    return d


def _atelier_repo(tmp_path):
    """A SECOND source repo so the same slug can exist twice (C-ambiguity)."""
    root = tmp_path / "atelier"
    root.mkdir()
    (root / "post.md").write_text("draft\n", encoding="utf-8")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "-c", "user.name=probe", "-c", "user.email=probe@local",
         "commit", "-q", "-m", "init")
    return root


# ------------------------------------------------- unique slug from outside

def test_suspend_unique_slug_from_foreign_dir(lane_env, tmp_path,
                                              monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "fh"))
    meta = lane.lane_add(Path.cwd(), "alpha")
    _mk_session(meta, "s1")
    canon = _canon(tmp_path / "fh", meta, "s1")
    canon.parent.mkdir(parents=True, exist_ok=True)
    canon.write_text("raw-jsonl-1\n", encoding="utf-8")
    _elsewhere(tmp_path, monkeypatch)
    r = lane.lane_suspend(Path.cwd(), "alpha")  # cwd is the unrelated dir
    assert r == {"session_id": "s1", "copied": True, "copy_present": True}
    on_disk = json.loads((Path(meta["data_root"]) / "meta.json")
                         .read_text(encoding="utf-8"))
    assert on_disk["session_id"] == "s1"


def test_sync_unique_slug_from_foreign_dir(lane_env, tmp_path, monkeypatch):
    meta = lane.lane_add(Path.cwd(), "alpha")
    _elsewhere(tmp_path, monkeypatch)
    r = lane.lane_sync(Path.cwd(), "alpha")  # real git, nothing upstream
    assert len(r["old"]) == 40 and r["old"] == r["new"]
    on_disk = json.loads((Path(meta["data_root"]) / "meta.json")
                         .read_text(encoding="utf-8"))
    assert on_disk["syncs"][-1]["new_sha"] == r["new"]


def test_resume_unique_slug_from_foreign_dir(lane_env, tmp_path,
                                             monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "fh"))
    meta = lane.lane_add(Path.cwd(), "alpha")
    _mk_session(meta, "s1")
    canon = _canon(tmp_path / "fh", meta, "s1")
    canon.parent.mkdir(parents=True, exist_ok=True)
    canon.write_text("x\n", encoding="utf-8")
    lc = _launch_ok(monkeypatch)
    _elsewhere(tmp_path, monkeypatch)
    assert lane.lane_resume(Path.cwd(), "alpha", runner=_runner_ok([])) == 0
    # the spawn is the capsule-invoked one, byte-identical target
    assert lc == [(["--resume", "s1"], meta["clone_path"])]


def test_push_unique_slug_from_foreign_dir(lane_env, tmp_path, monkeypatch,
                                           src):
    meta = lane.lane_add(Path.cwd(), "alpha")
    cl = Path(meta["clone_path"])
    (cl / "new_code.py").write_text("z\n", encoding="utf-8")
    _git(cl, "add", "-A")
    _git(cl, "-c", "user.name=probe", "-c", "user.email=probe@local",
         "commit", "-q", "-m", "task work")
    _elsewhere(tmp_path, monkeypatch)
    r = lane.lane_push(Path.cwd(), "alpha", confirm=lambda q: True)
    assert r["action"] == "merged"
    assert (src / "new_code.py").is_file()


def test_delete_unique_slug_from_foreign_dir(lane_env, tmp_path,
                                             monkeypatch):
    meta = lane.lane_add(Path.cwd(), "alpha")
    _elsewhere(tmp_path, monkeypatch)
    r = lane.lane_delete(Path.cwd(), "alpha")
    assert r["slug"] == "alpha"
    assert not Path(meta["clone_path"]).exists()
    assert not Path(meta["data_root"]).exists()


def test_capsule_cwd_is_the_internal_cd_target(lane_env, monkeypatch):
    """Byte-identity acceptance: the SAME tests pass via the capsule entry
    point - resolution inside ``~/.cc-lanes/<repo>/<repo>-<slug>`` works."""
    meta = lane.lane_add(Path.cwd(), "alpha")
    monkeypatch.chdir(Path(meta["clone_path"]))
    r = lane.lane_sync(Path.cwd(), "alpha")
    assert len(r["old"]) == 40 and r["old"] == r["new"]


# ------------------------------------------------------------- ambiguity

def test_same_slug_two_repos_refuses_and_lists_both(lane_env, tmp_path,
                                                    monkeypatch):
    m1 = lane.lane_add(Path.cwd(), "alpha")
    atelier = _atelier_repo(tmp_path)
    m2 = lane.lane_add(atelier, "alpha")
    _elsewhere(tmp_path, monkeypatch)
    with pytest.raises(lane.LaneError) as ei:
        lane.lane_suspend(Path.cwd(), "alpha")
    msg = str(ei.value)
    assert "workshop" in msg and "atelier" in msg
    # nothing ran: both capsules intact
    assert Path(m1["clone_path"]).is_dir() and Path(m2["clone_path"]).is_dir()


def test_repo_flag_disambiguates(lane_env, tmp_path, monkeypatch):
    m1 = lane.lane_add(Path.cwd(), "alpha")
    atelier = _atelier_repo(tmp_path)
    m2 = lane.lane_add(atelier, "alpha")
    _elsewhere(tmp_path, monkeypatch)
    r = lane.lane_delete(Path.cwd(), "alpha", repo="atelier")
    assert r["slug"] == "alpha"
    assert not Path(m2["clone_path"]).exists()
    assert Path(m1["clone_path"]).is_dir()  # the other repo's lane survives


# --------------------------------------------------------- zero match pin

def test_zero_match_error_message_unchanged(lane_env, tmp_path, monkeypatch):
    """Regression pin (proposal 4): unknown slug from a foreign dir keeps the
    CURRENT message naming the cwd-derived repo, not the lane repo."""
    lane.lane_add(Path.cwd(), "alpha")  # another slug exists, not this one
    _elsewhere(tmp_path, monkeypatch)
    with pytest.raises(lane.LaneError) as ei:
        lane.lane_suspend(Path.cwd(), "ghost")
    assert str(ei.value) == ("no lane 'ghost' for repo 'elsewhere' (run "
                             "'cc-continuity lane add ghost' first)")


# ------------------------------------------------------------------ CLI

def test_cli_from_foreign_dir_resolves_and_prints_where_line(
        lane_env, tmp_path, monkeypatch, capsys):
    """The project flag lives in the SOURCE repo; standing outside, the
    gate is re-evaluated at the lane's own home (internal-cd semantics) and
    the resolved repo/capsule is printed so the user sees where it ran."""
    lane.lane_add(Path.cwd(), "alpha")
    _elsewhere(tmp_path, monkeypatch)
    capsys.readouterr()
    assert cli.main(["lane", "sync", "alpha"]) == 0
    out = capsys.readouterr().out
    assert "repo 'workshop'" in out and "capsule" in out


def test_cli_unknown_slug_from_foreign_dir_still_disabled(
        lane_env, tmp_path, monkeypatch, capsys):
    """No lane anywhere, no flag at cwd: the disabled message stands."""
    _elsewhere(tmp_path, monkeypatch)
    capsys.readouterr()
    assert cli.main(["lane", "sync", "ghost"]) == 1
    assert "disabled" in capsys.readouterr().out.lower()


def test_cli_list_repo_flag_from_foreign_dir(lane_env, tmp_path, monkeypatch,
                                             capsys):
    lane.lane_add(Path.cwd(), "alpha")
    _elsewhere(tmp_path, monkeypatch)
    capsys.readouterr()
    assert cli.main(["lane", "list", "--repo", "workshop"]) == 0
    assert "alpha" in capsys.readouterr().out
