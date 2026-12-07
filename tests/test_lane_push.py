"""`lane push` (issue #122): the reviewed hand-off lane -> source repo.
The merge runs on the MAIN checkout side via a FETCH_HEAD fetch of the
clone's lane branch; the human gate stays INSIDE the automation (show the
scoped diff, one explicit yes/no, merge only on yes). The lane branch is
never consumed: a declined or conflicted push leaves both sides intact."""

from pathlib import Path

import pytest

from cc_continuity import cli, lane
from test_lane_add import _git, lane_env, src  # noqa: F401  (shared fixtures)


def _lane_commit(cl, rel, body, msg):
    (cl / rel).write_text(body, encoding="utf-8")
    _git(cl, "add", "-A")
    _git(cl, "-c", "user.name=probe", "-c", "user.email=probe@local",
         "commit", "-q", "-m", msg)


def _src_commit(root, rel, body, msg):
    (root / rel).write_text(body, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "-c", "user.name=probe", "-c", "user.email=probe@local",
         "commit", "-q", "-m", msg)


def _confirm(answer, calls=None):
    def confirm(question):
        if calls is not None:
            calls.append(question)
        return answer
    return confirm


def _dirty(src):
    out = _git(src, "status", "--porcelain", "--untracked-files=all")
    # the tool's own project flag file is a pre-declared local exclude
    return [ln for ln in out.splitlines() if "continuity.json" not in ln]


def test_push_yes_merges_and_keeps_lane_branch(lane_env, src):
    meta = lane.lane_add(Path.cwd(), "alpha")
    cl = Path(meta["clone_path"])
    _lane_commit(cl, "new_code.py", "z\n", "article work")
    r = lane.lane_push(Path.cwd(), "alpha", confirm=_confirm(True))
    assert r["action"] == "merged" and r["commits"] == 1
    # the work landed in the main checkout
    assert (src / "new_code.py").read_text(encoding="utf-8") == "z\n"
    assert _git(src, "log", "--oneline").count("article work") == 1
    # the lane branch is PRESERVED inside the clone (push never consumes it)
    assert _git(cl, "rev-parse", "--abbrev-ref", "HEAD") == "lane/alpha"
    # the source tree is clean again after the merge (flag file aside)
    assert _dirty(src) == []


def test_push_no_new_commits_asks_nothing(lane_env, src):
    lane.lane_add(Path.cwd(), "alpha")
    calls = []
    r = lane.lane_push(Path.cwd(), "alpha", confirm=_confirm(True, calls))
    # nothing to hand off: not even a prompt
    assert r["action"] == "nothing"
    assert calls == []


def test_push_declined_leaves_main_untouched(lane_env, src):
    meta = lane.lane_add(Path.cwd(), "alpha")
    cl = Path(meta["clone_path"])
    _lane_commit(cl, "new_code.py", "z\n", "article work")
    before = _git(src, "rev-parse", "HEAD")
    r = lane.lane_push(Path.cwd(), "alpha", confirm=_confirm(False))
    assert r["action"] == "declined"
    assert _git(src, "rev-parse", "HEAD") == before
    assert not (src / "new_code.py").exists()
    # the lane commits stay put for a later push
    assert _git(cl, "log", "--oneline").count("article work") == 1


def test_push_conflict_refuses_and_restores_main(lane_env, src):
    meta = lane.lane_add(Path.cwd(), "alpha")
    cl = Path(meta["clone_path"])
    _src_commit(src, "x.txt", "main version\n", "main edit")
    (cl / "x.txt").write_text("lane version\n", encoding="utf-8")
    _git(cl, "add", "x.txt")
    _git(cl, "-c", "user.name=probe", "-c", "user.email=probe@local",
         "commit", "-q", "-m", "lane edit")
    with pytest.raises(lane.LaneError) as ei:
        lane.lane_push(Path.cwd(), "alpha", confirm=_confirm(True))
    # the refusal names the conflicting file(s)...
    assert "x.txt" in str(ei.value)
    # ...and main is byte-identical: own version on disk, no merge state
    assert (src / "x.txt").read_text(encoding="utf-8") == "main version\n"
    assert not (src / ".git" / "MERGE_HEAD").exists()
    assert _dirty(src) == []


def test_push_refuses_dirty_main_before_asking(lane_env, src):
    meta = lane.lane_add(Path.cwd(), "alpha")
    cl = Path(meta["clone_path"])
    _lane_commit(cl, "new_code.py", "z\n", "article work")
    (src / "oops.py").write_text("uncommitted\n", encoding="utf-8")
    calls = []
    with pytest.raises(lane.LaneError) as ei:
        lane.lane_push(Path.cwd(), "alpha", confirm=_confirm(True, calls))
    assert "dirty" in str(ei.value) and "oops.py" in str(ei.value)
    # the gate runs BEFORE the prompt (acceptance: nothing runs)
    assert calls == []
    assert not (src / "new_code.py").exists()


def test_cli_push_declined_uses_stdin(lane_env, src, monkeypatch, capsys):
    meta = lane.lane_add(Path.cwd(), "alpha")
    cl = Path(meta["clone_path"])
    _lane_commit(cl, "new_code.py", "z\n", "article work")
    monkeypatch.setattr("builtins.input", lambda *_: "no")
    capsys.readouterr()
    assert cli.main(["lane", "push", "alpha"]) == 0
    assert "declined" in capsys.readouterr().out
    assert not (src / "new_code.py").exists()
