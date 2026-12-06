"""Design 3/9/13 artifacts written by `lane add`: the PERMANENT lane
settings file (byte-parity with the pilot A/B file that passed P1-P9), the
ek-11 routing note, the clone flag file, and the item 13b TWO-WAY sibling
Read denies. Fixtures come from test_lane_add (real-git capsule).
"""

import json
from pathlib import Path

from cc_continuity import lane, paths, project
from test_lane_add import lane_env, src  # noqa: F401  (shared fixtures)


def _settings(clone):
    return json.loads((clone / ".claude" / "settings.local.json")
                      .read_text(encoding="utf-8"))


def test_settings_matches_pilot_template(lane_env, src):  # noqa: F811
    meta = lane.lane_add(Path.cwd(), "alpha")
    cl = Path(meta["clone_path"])
    dr = Path(meta["data_root"])
    # pilot parity: 2-space indent, NO trailing newline
    raw = (cl / ".claude" / "settings.local.json").read_bytes()
    assert not raw.endswith(b"\n")
    obj = _settings(cl)
    deny = obj["permissions"]["deny"]
    assert deny[0] == f"Edit(//{cl}/**)"                 # capsule read-only
    assert deny[1] == f"Edit(//{src}/**)"                # main checkout
    assert deny[2] == f"Read(//{src}/**)"                # item 13
    # measured CC rule (2.1.209): '/' AND '.' both map to '-'
    cc_proj = str(src).replace("/", "-").replace(".", "-")
    assert deny[3] == (f"Read(//{Path.home() / '.claude' / 'projects' / cc_proj}/**)")
    assert deny[4] == f"Read(//{paths.projects_dir()}/{project.project_key_for_root(src)}/**)"
    tail = deny[-10:]
    assert tail[:6] == lane._CLAUDE_MEM_SEARCH_DENY      # K9 until 12c ships
    assert tail[6:] == lane._PIP_DENY                    # C43
    allow = obj["permissions"]["allow"]
    # M1/C91: the five data-root Edit allows come FIRST
    assert allow[:5] == [f"Edit(//{dr}/{d}/**)" for d in
                         ("artifacts", "automem", "notes", "local_mem", "work")]
    assert f"Bash(git -C {dr}/work *)" in allow           # work-repo commits
    # round-14-ek-7 C96: shell readers are OUT - any use = visible prompt
    for banned in ("Bash(cat *)", "Bash(cp *)", "Bash(mv *)", "Bash(ln -s *)"):
        assert banned not in allow
    assert allow[-4:] == lane._MCP_ALLOW
    assert obj["permissions"]["additionalDirectories"] == [
        str(dr / d) for d in ("artifacts", "automem", "notes", "local_mem",
                              "work")]
    assert obj["skillOverrides"] == {"graphify": "off"}   # G1/C72
    assert obj["autoMemoryDirectory"] == str(dr / "automem")  # explicit
    # pilot key order
    assert list(obj) == ["permissions", "skillOverrides", "autoMemoryDirectory"]
    assert list(obj["permissions"]) == ["deny", "allow", "additionalDirectories"]


def test_no_skills_dir_ever(lane_env):
    """round-14-ek-11 C102/C104: NO skills directory, ever, any form."""
    meta = lane.lane_add(Path.cwd(), "alpha")
    dot = Path(meta["clone_path"]) / ".claude"
    assert not (dot / "skills").exists()
    assert sorted(p.name for p in dot.iterdir()) == [
        "continuity.json", "settings.local.json"]


def test_clone_flag_file_pilot_parity(lane_env):
    """Design 8.1b: <clone>/.claude/continuity.json is one of the TWO files
    allowed to carry the flag (never the global config.json)."""
    meta = lane.lane_add(Path.cwd(), "alpha")
    raw = (Path(meta["clone_path"]) / ".claude" / "continuity.json").read_bytes()
    assert raw == b'{\n  "lanes_enabled": true\n}'


def test_local_md_routes_everything(lane_env):
    """Design 9/G3 + ek-11: routing + session dump + work -C + output-dir +
    anti git-show, all pointing at the data root."""
    meta = lane.lane_add(Path.cwd(), "alpha")
    text = (Path(meta["clone_path"]) / "CLAUDE.local.md").read_text(
        encoding="utf-8")
    dr = meta["data_root"]
    assert text.startswith(
        f"# Lane capsule routing (lane alpha, base-sha "
        f"{meta['base_sha'][:8]})\n")
    assert text.endswith("out of scope).\n")
    assert f"{dr}/notes/" in text
    assert f"{dr}/local_mem/{{TIMESTAMP}}.md" in text  # literal braces live
    assert f"`-C {dr}/work`" in text
    assert f"--output-dir {dr}/artifacts" in text
    assert "NO skills directory" in text
    assert "NEVER write docs/local_mem/ here" in text
    # reviewer (cp-312, (e)): the Qdrant corpus is a SHARED tool - a lane
    # must never index it (main chain owns corpus writes)
    assert "Qdrant" in text and "index_corpus" in text
    assert "git show" in text and "git log -p" in text


def test_two_way_sibling_denies(lane_env):
    """item 13b: every new lane carries the denies of every existing lane,
    and every existing lane gains the new lane's deny QUARTET (four dirs:
    clone, data root, cc-continuity bucket, CC transcripts - the fourth
    was missing until the cp-316 review)."""
    ma = lane.lane_add(Path.cwd(), "alpha")
    mb = lane.lane_add(Path.cwd(), "beta")
    a, b = Path(ma["clone_path"]), Path(mb["clone_path"])
    da = _settings(a)["permissions"]["deny"]
    db = _settings(b)["permissions"]["deny"]
    for deny in lane._lane_read_denies("connector", "beta"):
        assert deny in da
    for deny in lane._lane_read_denies("connector", "alpha"):
        assert deny in db
    # own capsule is denied for EDIT only, never for own-dir READ
    assert f"Edit(//{a}/**)" in da
    assert f"Read(//{a}/**)" not in da
    # deterministic position: the sibling quartet (clone, data root,
    # cc-continuity bucket, CC transcripts dir) sits after the base five
    assert da.index(f"Read(//{lane.clone_dir('connector', 'beta')}/**)") == 5
    assert da[6] == f"Read(//{lane.lane_data_root('connector', 'beta')}/**)"
    beta_cc = (str(lane.clone_dir("connector", "beta"))
               .replace("/", "-").replace(".", "-"))
    beta_cc_dir = Path.home() / ".claude" / "projects" / beta_cc
    assert da[8] == f"Read(//{beta_cc_dir}/**)"
    # a third lane rebuilds both files WITHOUT duplicate entries
    lane.lane_add(Path.cwd(), "gamma")
    da2 = _settings(a)["permissions"]["deny"]
    assert da2.count(f"Read(//{lane.lane_data_root('connector', 'beta')}/**)") == 1
    assert any("connector-gamma" in d for d in da2)
    db2 = _settings(b)["permissions"]["deny"]
    assert any("connector-alpha" in d for d in db2)
    assert any("connector-gamma" in d for d in db2)
    assert f"Edit(//{b}/**)" in db2


def test_handmade_capsule_never_rewritten(lane_env):
    """The pilot A/B capsules have no source_repo in meta: the two-way pass
    must leave their settings untouched (no guessing)."""
    legacy_dr = lane.lane_data_root("connector", "legacy")
    legacy_cl = lane.clone_dir("connector", "legacy")
    (legacy_dr).mkdir(parents=True)
    (legacy_dr / "meta.json").write_text(json.dumps({
        "slug": "legacy", "repo": "connector",
        "clone_path": str(legacy_cl), "data_root": str(legacy_dr)}),
        encoding="utf-8")
    (legacy_cl / ".claude").mkdir(parents=True)
    marker = legacy_cl / ".claude" / "settings.local.json"
    marker.write_text("HAND", encoding="utf-8")
    meta = lane.lane_add(Path.cwd(), "alpha")
    assert marker.read_text(encoding="utf-8") == "HAND"
    # the new lane still carries the hand-made lane's deny quartet
    da = _settings(Path(meta["clone_path"]))["permissions"]["deny"]
    for deny in lane._lane_read_denies("connector", "legacy"):
        assert deny in da
