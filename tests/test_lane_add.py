"""`lane add` core + `lane list` (lane-isolation spec Design 1/2/5.1/8.2/
8.5/10).

Real-git fixture on the test_gitsnap pattern: a small "connector" source
repo carrying BOTH the 4 ARAC BILGISI memory files (stay checked out) and
every MAKALE DURUMU path the C87 whole-set must hide. The clone root is
redirected via CC_CONTINUITY_LANES_ROOT (scrubbed in conftest) and the data
root via the cc_home fixture, so no test ever touches ~/.cc-lanes or
~/.claude-continuity.
"""

import json
import subprocess
from pathlib import Path

import pytest

from cc_continuity import cli, lane, project

_SRC_FILES = {
    "hello.py": "print('tool code')\n",
    "docs/specs/00.md": "pipeline spec (ARAC/KOD stays)\n",
    "memory/llm-test-mandatory.md": "tool knowledge\n",
    "memory/paperforge-pipeline-runger.md": "tool knowledge\n",
    "memory/paperforge-red-blocks-mandatory.md": "tool knowledge\n",
    "memory/user-info.md": "tool knowledge\n",
    "memory/MEMORY.md": "article 1 outline leak\n",
    "memory/paperforge-state-current.md": "article 1 state\n",
    "docs/local_mem/dump-1.md": "article 1 session dump\n",
    "experiments/plp/fullcampaign/paper_machines/paper.tex": "article source\n",
    "output/run/report.md": "report\n",
    "graphify-out/graph.json": "{}\n",
    "paper.tex": "root article tex\n",
    "docs/asama3-audit.md": "article eval\n",
    "docs/weekly-reports/2026-10-04.md": "advisor report\n",
}

#: must stay checked out: code + ARAC BILGISI (K1/K5 table)
_PRESENT = ("hello.py", "docs/specs/00.md", "memory/llm-test-mandatory.md",
            "memory/paperforge-pipeline-runger.md",
            "memory/paperforge-red-blocks-mandatory.md", "memory/user-info.md")
#: must be ABSENT: MAKALE DURUMU (C87 whole-set; weekly-reports per C93)
_ABSENT = ("memory/MEMORY.md", "memory/paperforge-state-current.md",
           "docs/local_mem/dump-1.md",
           "experiments/plp/fullcampaign/paper_machines/paper.tex",
           "output/run/report.md", "graphify-out/graph.json", "paper.tex",
           "docs/asama3-audit.md", "docs/weekly-reports/2026-10-04.md")


def _git(cwd, *args):
    r = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True,
                       text=True)
    assert r.returncode == 0, f"git {args}: {r.stderr}"
    return r.stdout.strip()


@pytest.fixture
def src(tmp_path):
    root = tmp_path / "connector"
    root.mkdir()
    for rel, body in _SRC_FILES.items():
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(body, encoding="utf-8")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "-c", "user.name=probe", "-c", "user.email=probe@local",
         "commit", "-q", "-m", "init")
    return root


@pytest.fixture
def lane_env(cc_home, tmp_path, monkeypatch, src):
    """Project-file flag ON (Design 8.1b) + clone root redirected; cwd
    inside the repo."""
    d = src / ".claude"
    d.mkdir(parents=True, exist_ok=True)
    (d / "continuity.json").write_text(json.dumps({"lanes_enabled": True}),
                                       encoding="utf-8")
    monkeypatch.setenv("CC_CONTINUITY_LANES_ROOT", str(tmp_path / "cc-lanes"))
    monkeypatch.chdir(src)
    return src


# ---------------------------------------------------------------- the gate


def test_gate_off_refuses_single_line_and_touches_nothing(cc_home, tmp_path,
                                                          monkeypatch, src,
                                                          capsys):
    # no flag file: every `lane` subcommand prints the one line (Design 8.2)
    monkeypatch.setenv("CC_CONTINUITY_LANES_ROOT", str(tmp_path / "cc-lanes"))
    monkeypatch.chdir(src)
    assert cli.main(["lane", "add", "alpha"]) == 1
    out = capsys.readouterr().out
    assert out == lane.DISABLED_MSG + "\n"
    assert cli.main(["lane", "list"]) == 1
    assert capsys.readouterr().out == lane.DISABLED_MSG + "\n"
    # nothing was created anywhere
    assert not (tmp_path / "cc-lanes").exists()
    assert not (cc_home / "lanes").exists()


# ----------------------------------------------------------------- slugs


@pytest.mark.parametrize("bad", ["Alpha", "ab_c", "a1", "pdf-042", "-lead",
                                 "trail-", "x" * 23, "has space", "", "1"])
def test_slug_guard(bad, lane_env):
    with pytest.raises(lane.LaneError) as ei:
        lane.lane_add(Path.cwd(), bad)
    assert "invalid lane slug" in str(ei.value)
    # the guard fires before anything is created
    assert not lane.lanes_clone_root().exists()


@pytest.mark.parametrize("good", ["a", "alpha", "pdf-042a", "alpha-retry-b"])
def test_slug_guard_accepts(good, lane_env):
    assert lane.validate_slug(good) == good


# ------------------------------------------------------------------ add


def test_add_core(lane_env, src, cc_home, tmp_path):
    meta = lane.lane_add(Path.cwd(), "alpha")
    cl = lane.clone_dir("connector", "alpha")
    dr = lane.lane_data_root("connector", "alpha")
    # Design 1: single-hyphen clone dir + data root under the state root
    assert cl == tmp_path / "cc-lanes" / "connector" / "connector-alpha"
    assert dr == cc_home / "lanes" / "connector" / "alpha"
    # Design 5.1: pinned at the recorded base-sha on lane/<slug>
    head = _git(src, "rev-parse", "HEAD")
    assert meta["base_sha"] == head
    assert _git(cl, "rev-parse", "--abbrev-ref", "HEAD") == "lane/alpha"
    assert _git(cl, "rev-parse", "HEAD") == head
    # PROBE C60: origin points at the main repo (the name-source guard of
    # Design 4.5 relies on this - it must NOT flip to git-remote)
    assert _git(cl, "remote", "get-url", "origin") == str(src)
    # Design 2: the pattern persists in .git/info/sparse-checkout
    pat = (cl / ".git" / "info" / "sparse-checkout").read_text().split()
    assert pat == lane.SPARSE_PATTERN
    # the whole-set read seal (C87): code + tools on disk, article state gone
    for rel in _PRESENT:
        assert (cl / rel).is_file(), rel
    for rel in _ABSENT:
        assert not (cl / rel).exists(), rel
    # the clone stays clean; lane artifacts stay git-invisible (C71/C75)
    assert _git(cl, "status", "--porcelain") == ""
    excl = (cl / ".git" / "info" / "exclude").read_text().splitlines()
    assert ".claude/" in excl and "CLAUDE.local.md" in excl
    # Design 1/10: data root dirs + the article's own work repo
    for d in lane.DATA_ROOT_DIRS:
        assert (dr / d).is_dir(), d
    assert (dr / "work" / ".git").exists()
    # meta.json: the pilot schema (fields mirror the A/B capsule of record)
    on_disk = json.loads((dr / "meta.json").read_text(encoding="utf-8"))
    assert on_disk == meta
    assert on_disk["cc_project_key"] == project.project_key_for_root(cl)
    assert on_disk["session_id"] is None and on_disk["syncs"] == []
    assert on_disk["sparse_allowlist"] == lane.SPARSE_ALLOWLIST
    assert on_disk["sparse_denylist"] == lane.SPARSE_DENYLIST
    # Design 8.3: dir-is-lane resolves from the clone, never from the main
    # checkout
    assert lane.lane_meta(cl) == meta
    assert lane.lane_meta(src) is None


def test_add_no_reuse(lane_env):
    lane.lane_add(Path.cwd(), "alpha")
    with pytest.raises(lane.LaneError) as ei:
        lane.lane_add(Path.cwd(), "alpha")
    assert "retry-" in str(ei.value)


def test_add_failure_leaves_nothing_behind(lane_env):
    real = subprocess.run

    def runner(cmd, **kw):
        if "init" in cmd:  # the work-repo init fails (disk hiccup)
            class R:
                returncode, stdout, stderr = 1, "", "boom"
            return R()
        return real(cmd, **kw)

    with pytest.raises(lane.LaneError):
        lane.lane_add(Path.cwd(), "alpha", runner=runner)
    assert not lane.clone_dir("connector", "alpha").exists()
    assert not lane.lane_data_root("connector", "alpha").exists()
    # a retried call after the transient failure succeeds
    assert lane.lane_add(Path.cwd(), "alpha")["slug"] == "alpha"


def test_add_with_explicit_base(lane_env, src):
    head = _git(src, "rev-parse", "HEAD")
    # a second commit lands on main AFTER the chosen base: the pin holds
    (src / "later.py").write_text("x\n", encoding="utf-8")
    _git(src, "add", "-A")
    _git(src, "-c", "user.name=probe", "-c", "user.email=probe@local",
         "commit", "-q", "-m", "second")
    meta = lane.lane_add(Path.cwd(), "beta", base=head)
    assert meta["base_sha"] == head
    assert _git(lane.clone_dir("connector", "beta"), "rev-parse", "HEAD") == head


# ------------------------------------------------------------------- cli


def test_cli_add_and_list(lane_env, capsys):
    capsys.readouterr()
    assert cli.main(["lane", "add", "alpha"]) == 0
    out = capsys.readouterr().out
    assert "lane 'alpha' created" in out
    assert cli.main(["lane", "list"]) == 0
    out = capsys.readouterr().out
    # Design 8.5 VISIBILITY: effective value + the layer it came from
    assert "lanes_enabled: true (layer: project:" in out
    assert "base=" + _git(Path.cwd(), "rev-parse", "HEAD")[:8] in out
    assert "alpha" in out


def test_cli_list_empty(lane_env, capsys):
    capsys.readouterr()
    assert cli.main(["lane", "list"]) == 0
    assert "no lanes for connector" in capsys.readouterr().out


def test_cli_bad_slug_exits_1(lane_env, capsys):
    capsys.readouterr()
    assert cli.main(["lane", "add", "ends1"]) == 1
    assert "invalid lane slug" in capsys.readouterr().err
