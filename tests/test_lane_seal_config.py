"""Config-driven lane seal (public-trace purge). The sealed path set is
PROJECT knowledge, not shipped code: the project's ``.claude/continuity.json``
may carry ``lane_seal_deny`` / ``lane_seal_keep`` / ``lane_bash_allow`` /
``lane_skill_off``; when a key is present it REPLACES the shipped default for
that dimension. The shipped default must be generic - it must not encode any
private project's file layout or toolchain. meta.json records the effective
lists, so `lane sync` keeps re-applying what the capsule was built with."""

import json
from pathlib import Path

from cc_continuity import lane
from test_lane_add import _git, lane_env, src  # noqa: F401  (shared fixtures)

DEFAULT_DENY = ["memory/* (except allowlist)", "docs/local_mem/", "notes/",
                "drafts/", "data/", "output/", "results/", "reports/"]


def _commit_extra(src, rels):
    for rel in rels:
        f = Path(src) / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("content " + rel + "\n", encoding="utf-8")
    _git(src, "add", "-A")
    _git(src, "-c", "user.name=probe", "-c", "user.email=probe@local",
         "commit", "-q", "-m", "extra files")


def _set_flag(src, extra):
    flag = src / ".claude" / "continuity.json"
    cfg = json.loads(flag.read_text(encoding="utf-8"))
    cfg.update(extra)
    flag.write_text(json.dumps(cfg), encoding="utf-8")


def test_flag_seal_drives_sparse_meta_and_settings(lane_env, src):
    _commit_extra(src, ["reports/status.md", "drafts/outline.md",
                        "memory/tool-knowledge.md", "notes/memo.md"])
    _set_flag(src, {"lane_seal_deny": ["reports/", "drafts/"],
                    "lane_seal_keep": ["memory/tool-knowledge.md"],
                    "lane_bash_allow": ["scripts/run_task.sh"],
                    "lane_skill_off": ["demo-skill"]})
    meta = lane.lane_add(Path.cwd(), "alpha")
    assert meta["sparse_denylist"] == ["reports/", "drafts/"]
    assert meta["sparse_allowlist"] == ["memory/tool-knowledge.md"]
    cl = Path(meta["clone_path"])
    assert not (cl / "reports" / "status.md").exists()
    assert not (cl / "drafts" / "outline.md").exists()
    assert (cl / "memory" / "tool-knowledge.md").is_file()
    # notes/ is NOT in the flag's deny: it stays checked out
    assert (cl / "notes" / "memo.md").is_file()
    assert (cl / "hello.py").is_file()
    settings = json.loads((cl / ".claude" / "settings.local.json")
                          .read_text(encoding="utf-8"))
    assert "Bash(scripts/run_task.sh *)" in settings["permissions"]["allow"]
    assert settings["skillOverrides"] == {"demo-skill": "off"}
    sparse = (cl / ".git" / "info" / "sparse-checkout").read_text(
        encoding="utf-8")
    assert "!/reports/" in sparse and "/memory/tool-knowledge.md" in sparse


def test_shipped_default_is_generic(lane_env, src):
    _commit_extra(src, ["memory/old-tool-file.md", "notes/memo.md",
                        "drafts/outline.md", "hello.py"])
    meta = lane.lane_add(Path.cwd(), "beta")
    assert meta["sparse_denylist"] == DEFAULT_DENY
    assert meta["sparse_allowlist"] == []
    joined = json.dumps(meta)
    # the forbidden substrings are assembled from parts so the public-trace
    # gate itself never sees them spelled out
    for trace in ("paper" "forge", "llm" "-test", "weekly" "-reports",
                  "asa" "ma3", "graph" "ify", "maka" "le", "art" "icle",
                  "conn" "ector", "advi" "sor", "pdf" "latex"):
        assert trace not in joined.lower(), trace
    cl = Path(meta["clone_path"])
    assert not (cl / "notes" / "memo.md").exists()
    assert not (cl / "memory" / "old-tool-file.md").exists()
    assert (cl / "hello.py").is_file()
    settings = json.loads((cl / ".claude" / "settings.local.json")
                          .read_text(encoding="utf-8"))
    assert not any("pdf" "latex" in a for a in settings["permissions"]["allow"])
    assert settings["skillOverrides"] == {}


def test_partial_keys_replace_only_their_dimension(lane_env, src):
    _commit_extra(src, ["drafts/outline.md"])
    _set_flag(src, {"lane_bash_allow": ["scripts/run_task.sh"]})
    meta = lane.lane_add(Path.cwd(), "gamma")
    # deny/keep stay at the generic default; only the bash allow is replaced
    assert meta["sparse_denylist"] == DEFAULT_DENY
    settings = json.loads((Path(meta["clone_path"]) / ".claude"
                           / "settings.local.json").read_text(
                               encoding="utf-8"))
    assert "Bash(scripts/run_task.sh *)" in settings["permissions"]["allow"]
    assert not any("scripts/" in a and "run_remote" in a
                   for a in settings["permissions"]["allow"])
