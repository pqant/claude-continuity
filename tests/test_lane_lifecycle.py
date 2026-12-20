"""suspend / resume / sync (Design 4.3/4.4/4.5/5.1). The canonical
transcript lives under ``$HOME/.claude/projects`` (HOME redirected per
test); the data-root copy under the cc_home fixture. The live-claude probe
is faked with the injected runner; the FINAL RESUME SPAWN goes through
``launch.run_launch`` (BULGU 2, cp-316) and is faked by monkeypatching it."""

import json
from pathlib import Path

import pytest

from cc_continuity import cli, lane
from test_lane_add import _git, lane_env, src  # noqa: F401  (shared fixtures)


def _mk_session(meta, sid):
    d = paths_project_dir(meta["cc_project_key"])
    d.mkdir(parents=True, exist_ok=True)
    (d / "project.json").write_text(json.dumps(
        {"sessions": [{"name": "x", "session_id": sid, "nnn": "001",
                       "created": "t"}]}), encoding="utf-8")


def paths_project_dir(key):
    from cc_continuity import paths
    return paths.project_dir(key)


def _canon(fake_home, meta, sid):
    # the MEASURED CC rule (pinned 2.1.209): '/' and '.' BOTH become '-'
    name = str(Path(meta["clone_path"])).replace("/", "-").replace(".", "-")
    return fake_home / ".claude" / "projects" / name / f"{sid}.jsonl"


def test_cc_projects_name_matches_cc_normalization():
    """BULGU 3 (cp-316): CC 2.1.209 maps BOTH '/' and '.' to '-' - the real
    capsule dir on the pinned binary carries ``--cc-lanes`` (double dash).
    The old rule dropped the dot, so every canonical lookup read a PHANTOM
    dir (acceptance log accept-C-20261206 holds the measured evidence)."""
    assert lane._cc_projects_name(
        Path("/Users/test/.cc-lanes/workshop/workshop-c")
    ) == "-Users-test--cc-lanes-workshop-workshop-c"
    # a dotless path (main checkout) keeps the old behavior EXACTLY
    assert lane._cc_projects_name(
        Path("/Users/test/arid/workshop")
    ) == "-Users-test-arid-workshop"


def _runner_ok(calls):
    def runner(cmd, **kw):
        calls.append((cmd, kw))

        class R:
            returncode = 0
        return R()
    return runner


# ------------------------------------------------------------- suspend


def test_suspend_syncs_canonical_to_copy(lane_env, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "fh"))
    meta = lane.lane_add(Path.cwd(), "alpha")
    _mk_session(meta, "s1")
    canon = _canon(tmp_path / "fh", meta, "s1")
    canon.parent.mkdir(parents=True, exist_ok=True)
    canon.write_text("raw-jsonl-1\n", encoding="utf-8")
    r = lane.lane_suspend(Path.cwd(), "alpha")
    assert r == {"session_id": "s1", "copied": True, "copy_present": True}
    on_disk = json.loads((Path(meta["data_root"]) / "meta.json")
                         .read_text(encoding="utf-8"))
    assert on_disk["session_id"] == "s1"
    copy = Path(meta["data_root"]) / "transcripts" / "s1.jsonl"
    assert copy.read_text(encoding="utf-8") == "raw-jsonl-1\n"


def test_suspend_without_canonical_reports_missing(lane_env, tmp_path,
                                                   monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "fh"))
    meta = lane.lane_add(Path.cwd(), "alpha")
    _mk_session(meta, "s1")  # no canonical transcript on disk
    r = lane.lane_suspend(Path.cwd(), "alpha")
    assert r["session_id"] == "s1" and r["copy_present"] is False
    # --session override wins
    assert lane.lane_suspend(Path.cwd(), "alpha",
                             session="other")["session_id"] == "other"


def test_suspend_without_any_session_errors(lane_env, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "fh"))
    lane.lane_add(Path.cwd(), "alpha")
    with pytest.raises(lane.LaneError):
        lane.lane_suspend(Path.cwd(), "alpha")


# ------------------------------------------------------- live-pid guard


def _runner_live(calls, pids, cwd_lines):
    """pgrep/lsof are scripted; every other command runs for real."""
    import subprocess

    def runner(cmd, **kw):
        calls.append((cmd, kw))
        if cmd[0] in ("pgrep", "lsof", "claude"):
            class R:
                returncode = 0
                stdout = ""
            r = R()
            if cmd[0] == "pgrep":
                r.stdout = "\n".join(pids) + ("\n" if pids else "")
            elif cmd[0] == "lsof":
                r.stdout = ("COMMAND PID USER FD TYPE DEVICE SIZE/OFF NODE "
                            "NAME\n" + "\n".join(cwd_lines) + "\n")
            return r
        return subprocess.run(cmd, **kw)
    return runner


def _cwd_line(pid, cwd):
    return f"claude {pid} eralp cwd DIR 0x186e38340 0 0 {cwd}"


def _launch_ok(monkeypatch):
    """BULGU 2 (cp-316): the final spawn goes through launch.run_launch -
    fake it and record (argv, cwd)."""
    calls = []

    def fake(argv, *, cwd=None, unattended=False):
        calls.append((argv, cwd))
        return 0
    monkeypatch.setattr("cc_continuity.launch.run_launch", fake)
    return calls


def test_resume_refused_when_live_claude_on_clone(lane_env, tmp_path,
                                                  monkeypatch):
    # reviewer (cp-312 fix 3): a second session on one lane = two CCs
    # writing ONE jsonl; the pilot quiescence check (pgrep + lsof cwd) must
    # refuse and print the pid instead.
    monkeypatch.setenv("HOME", str(tmp_path / "fh"))
    meta = lane.lane_add(Path.cwd(), "alpha")
    _mk_session(meta, "s1")
    canon = _canon(tmp_path / "fh", meta, "s1")
    canon.parent.mkdir(parents=True, exist_ok=True)
    canon.write_text("x\n", encoding="utf-8")
    calls = []
    runner = _runner_live(calls, ["4242"],
                          [_cwd_line(4242, meta["clone_path"])])
    lc = _launch_ok(monkeypatch)
    with pytest.raises(lane.LaneError) as ei:
        lane.lane_resume(Path.cwd(), "alpha", runner=runner)
    assert "4242" in str(ei.value)
    assert lc == []  # never spawned, not even through the launch path


def test_resume_refused_when_live_claude_on_data_root(lane_env, tmp_path,
                                                       monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "fh"))
    meta = lane.lane_add(Path.cwd(), "alpha")
    _mk_session(meta, "s1")
    calls = []
    runner = _runner_live(calls, ["4343"],
                          [_cwd_line(4343, str(Path(meta["data_root"]) /
                                               "artifacts"))])
    with pytest.raises(lane.LaneError) as ei:
        lane.lane_resume(Path.cwd(), "alpha", runner=runner)
    assert "4343" in str(ei.value)


def test_resume_passes_when_pids_are_elsewhere(lane_env, tmp_path,
                                               monkeypatch):
    # unrelated claude processes (any other cwd) must NOT block the resume
    monkeypatch.setenv("HOME", str(tmp_path / "fh"))
    meta = lane.lane_add(Path.cwd(), "alpha")
    _mk_session(meta, "s1")
    canon = _canon(tmp_path / "fh", meta, "s1")
    canon.parent.mkdir(parents=True, exist_ok=True)
    canon.write_text("x\n", encoding="utf-8")
    calls = []
    runner = _runner_live(calls, ["4444"],
                          [_cwd_line(4444, "/opt/elsewhere")])
    lc = _launch_ok(monkeypatch)
    assert lane.lane_resume(Path.cwd(), "alpha", runner=runner) == 0
    # BULGU 2: the runner only PROVES capsule quiescence - no claude spawn
    assert not any(c[0][0] == "claude" for c in calls)
    # ...and the spawn went through the launch path
    assert lc == [(["--resume", "s1"], meta["clone_path"])]


def test_add_refused_when_live_claude_on_capsule_paths(lane_env):
    # guard fires before anything is created (reviewer: lane add included)
    cl = lane.clone_dir("workshop", "alpha")
    calls = []
    runner = _runner_live(calls, ["4545"], [_cwd_line(4545, str(cl))])
    with pytest.raises(lane.LaneError) as ei:
        lane.lane_add(Path.cwd(), "alpha", runner=runner)
    assert "4545" in str(ei.value)
    assert not cl.exists()  # refused before the clone was made


# -------------------------------------------------------------- resume


def test_resume_by_id_from_canonical(lane_env, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "fh"))
    meta = lane.lane_add(Path.cwd(), "alpha")
    _mk_session(meta, "s1")
    canon = _canon(tmp_path / "fh", meta, "s1")
    canon.parent.mkdir(parents=True, exist_ok=True)
    canon.write_text("x\n", encoding="utf-8")
    lc = _launch_ok(monkeypatch)
    assert lane.lane_resume(Path.cwd(), "alpha",
                            runner=_runner_ok([])) == 0
    # BULGU 2: BY ID, from the capsule, through launch.run_launch
    assert lc == [(["--resume", "s1"], meta["clone_path"])]


def test_resume_restores_copy_to_exact_original_path(lane_env, tmp_path,
                                                     monkeypatch):
    """Ladder (4) + C64: no canonical, data-root copy present -> the copy is
    restored to the EXACT original path as the single holder, opened by ID."""
    monkeypatch.setenv("HOME", str(tmp_path / "fh"))
    meta = lane.lane_add(Path.cwd(), "alpha")
    _mk_session(meta, "s1")
    copy = Path(meta["data_root"]) / "transcripts" / "s1.jsonl"
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_text("from-copy\n", encoding="utf-8")
    lc = _launch_ok(monkeypatch)
    assert lane.lane_resume(Path.cwd(), "alpha",
                            runner=_runner_ok([])) == 0
    # restored to the EXACT original (dot-normalized) CC dir, opened by ID
    assert _canon(tmp_path / "fh", meta, "s1").read_text(
        encoding="utf-8") == "from-copy\n"
    assert lc == [(["--resume", "s1"], meta["clone_path"])]


def test_resume_all_gone_says_handoff(lane_env, tmp_path, monkeypatch,
                                      capsys):
    monkeypatch.setenv("HOME", str(tmp_path / "fh"))
    meta = lane.lane_add(Path.cwd(), "alpha")
    _mk_session(meta, "s1")
    assert lane.lane_resume(Path.cwd(), "alpha") == 3
    assert "handoff" in capsys.readouterr().out


def test_resume_name_source_seal(lane_env, tmp_path, monkeypatch):
    """Design 4.5: the sole pillar - any CLAUDE_MEM_PROJECT_NAME_SOURCE
    other than unset/path is a resume-time hard stop."""
    monkeypatch.setenv("HOME", str(tmp_path / "fh"))
    lane.lane_add(Path.cwd(), "alpha")
    monkeypatch.setenv("CLAUDE_MEM_PROJECT_NAME_SOURCE", "git-remote")
    with pytest.raises(lane.LaneError) as ei:
        lane.lane_resume(Path.cwd(), "alpha")
    assert "git-remote" in str(ei.value)
    monkeypatch.setenv("CLAUDE_MEM_PROJECT_NAME_SOURCE", "path")
    assert lane.lane_resume(Path.cwd(), "alpha") == 3  # step 5 (no t-log)


# ---------------------------------------------------------------- sync


def test_sync_ff_records_pair_and_seal_survives(lane_env, src):
    meta = lane.lane_add(Path.cwd(), "alpha")
    (src / "new_code.py").write_text("y\n", encoding="utf-8")
    _git(src, "add", "-A")
    _git(src, "-c", "user.name=probe", "-c", "user.email=probe@local",
         "commit", "-q", "-m", "second")
    new_head = _git(src, "rev-parse", "HEAD")
    cl = Path(meta["clone_path"])
    r = lane.lane_sync(Path.cwd(), "alpha")
    assert r["old"] == meta["base_sha"] and r["new"] == new_head
    assert _git(cl, "rev-parse", "HEAD") == new_head
    assert (cl / "new_code.py").is_file()
    # the whole-set seal survives sync (C81/C82/C87)
    assert not (cl / "memory" / "MEMORY.md").exists()
    assert not (cl / "notes").exists()
    assert (cl / ".git" / "info" / "sparse-checkout").read_text().split() \
        == lane._build_sparse_pattern(lane._DEFAULT_SEAL_DENY,
                                      lane._DEFAULT_SEAL_KEEP)
    assert _git(cl, "status", "--porcelain") == ""
    on_disk = json.loads((Path(meta["data_root"]) / "meta.json")
                         .read_text(encoding="utf-8"))
    last = on_disk["syncs"][-1]
    assert last["kind"] == "tool-sync"
    assert last["old_sha"] == meta["base_sha"] and last["new_sha"] == new_head
    assert "utc" in last


def test_sync_noop_records_pair(lane_env):
    meta = lane.lane_add(Path.cwd(), "alpha")
    r = lane.lane_sync(Path.cwd(), "alpha")
    assert r["old"] == r["new"] == meta["base_sha"]
    on_disk = json.loads((Path(meta["data_root"]) / "meta.json")
                         .read_text(encoding="utf-8"))
    assert len(on_disk["syncs"]) == 1


def test_sync_refuses_non_ff(lane_env, src):
    """A forbidden clone-side commit makes --ff-only refuse: honest stop,
    meta untouched (no syncs entry)."""
    meta = lane.lane_add(Path.cwd(), "alpha")
    cl = Path(meta["clone_path"])
    (cl / "hello.py").write_text("mutated\n", encoding="utf-8")
    _git(cl, "add", "hello.py")
    _git(cl, "-c", "user.name=probe", "-c", "user.email=probe@local",
         "commit", "-q", "-m", "illegal")
    (src / "new_code.py").write_text("y\n", encoding="utf-8")
    _git(src, "add", "-A")
    _git(src, "-c", "user.name=probe", "-c", "user.email=probe@local",
         "commit", "-q", "-m", "second")
    with pytest.raises(lane.LaneError):
        lane.lane_sync(Path.cwd(), "alpha")
    on_disk = json.loads((Path(meta["data_root"]) / "meta.json")
                         .read_text(encoding="utf-8"))
    assert on_disk["syncs"] == []


# ---------------------------------------------------------------- delete


def test_delete_clean_lane_removes_all_and_slug_reusable(lane_env):
    meta = lane.lane_add(Path.cwd(), "alpha")
    cl = Path(meta["clone_path"])
    dr = Path(meta["data_root"])
    r = lane.lane_delete(Path.cwd(), "alpha")
    assert not cl.exists() and not dr.exists()
    # `lane list` shows no trace (dir-is-lane: gone with the data root)
    assert lane._iter_lane_metas("workshop") == []
    # the branch lived ONLY inside the clone - clone removal is branch
    # removal, so the collision guard of lane add passes on a fresh add
    again = lane.lane_add(Path.cwd(), "alpha")
    assert again["slug"] == "alpha" and Path(again["clone_path"]).is_dir()
    # audit record: exactly what was removed (paths + branch name)
    assert r["branch"] == "lane/alpha"
    assert str(cl) in r["removed"] and str(dr) in r["removed"]


def test_delete_dirty_lane_refuses_without_force(lane_env):
    meta = lane.lane_add(Path.cwd(), "alpha")
    cl = Path(meta["clone_path"])
    (cl / "leftover.txt").write_text("draft\n", encoding="utf-8")  # untracked
    with pytest.raises(lane.LaneError) as ei:
        lane.lane_delete(Path.cwd(), "alpha")
    # decision (cp-322): `lane archive` does NOT exist in the code, so the
    # refusal points at --force instead of the issue body's archive text
    msg = str(ei.value)
    assert "--force" in msg and "archive" not in msg
    # nothing was removed on refusal
    assert cl.is_dir() and Path(meta["data_root"]).is_dir()


def test_delete_force_removes_dirty_lane(lane_env):
    meta = lane.lane_add(Path.cwd(), "alpha")
    cl = Path(meta["clone_path"])
    (cl / "leftover.txt").write_text("d\n", encoding="utf-8")
    r = lane.lane_delete(Path.cwd(), "alpha", force=True)
    assert not cl.exists() and not Path(meta["data_root"]).exists()
    assert str(cl) in r["removed"]


def test_delete_refused_when_live_claude_on_clone(lane_env):
    # the live guard outranks --force: a live capsule is never removed, not
    # even by the operator's loudest hammer
    meta = lane.lane_add(Path.cwd(), "alpha")
    calls = []
    runner = _runner_live(calls, ["4646"],
                          [_cwd_line(4646, meta["clone_path"])])
    with pytest.raises(lane.LaneError) as ei:
        lane.lane_delete(Path.cwd(), "alpha", force=True, runner=runner)
    assert "4646" in str(ei.value)
    assert Path(meta["clone_path"]).is_dir()
    assert Path(meta["data_root"]).is_dir()


def test_delete_unknown_slug_errors(lane_env):
    with pytest.raises(lane.LaneError) as ei:
        lane.lane_delete(Path.cwd(), "nope")
    # same error shape as the other lane subcommands (item 125 criteria)
    assert "no lane 'nope'" in str(ei.value)


def test_delete_rebuilds_sibling_read_denies(lane_env):
    lane.lane_add(Path.cwd(), "alpha")
    meta_b = lane.lane_add(Path.cwd(), "beta")
    settings_b = (Path(meta_b["clone_path"]) / ".claude"
                  / "settings.local.json")
    from cc_continuity import paths, project
    cl_a = lane.clone_dir("workshop", "alpha")
    dr_a = lane.lane_data_root("workshop", "alpha")
    # the four locations alpha owns: clone, data root, cc bucket, CC dir
    markers = [str(cl_a), str(dr_a),
               project.project_key_for_root(cl_a),
               lane._cc_projects_name(cl_a)]
    before = json.loads(settings_b.read_text(encoding="utf-8"))
    # alpha's Read quartet is in place (one deny line per marker)
    assert all(any(m in d for d in before["permissions"]["deny"])
               for m in markers)
    lane.lane_delete(Path.cwd(), "alpha")
    after = json.loads(settings_b.read_text(encoding="utf-8"))
    # the dead lane's quartet is gone (exactly the four alpha lines)...
    assert not [d for d in after["permissions"]["deny"]
                if any(m in d for m in markers)]
    assert len(after["permissions"]["deny"]) == len(before["permissions"]["deny"]) - 4
    # ...and beta keeps its own seal (the fixed base denies survive)
    assert any(d.startswith("Edit(//") for d in after["permissions"]["deny"])


# ----------------------------------------------------------------- cli


def test_cli_unknown_lane_verb(lane_env, capsys):
    capsys.readouterr()
    assert cli.main(["lane", "suspend", "nope"]) == 1
    assert "no lane 'nope'" in capsys.readouterr().err
