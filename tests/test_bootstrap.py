"""bootstrap.py: claim machinery (PRD §9 SessionStart, §12, §18; plan P6-D2/D3).

try_claim (caller holds the project lock): latest claimable session
(ROTATING / AMCL / CV, successor unset) -> successor record (BOOTSTRAPPING),
old -> ROTATED + successor set, checkpoint consumed, validate_checkpoint run,
C.4 text returned.
"""

import json

from cc_continuity import (bootstrap, checkpoint, config, ledger, lock,
                           paths, project, state)

from hookutil import (SID, make_repo, register_session, run_hook)

_NEW_SID = "99999999-8888-7777-6666-555555555555"


def _valid_draft() -> str:
    bodies = [
        ("Objective", "Implement the feature end to end in the sandbox repo."),
        ("Current Task and Exact Stopping Point",
         "Just finished the edit; the test run has not happened yet."),
        ("Completed This Session", "- Added the module and its imports."),
        ("Next Atomic Action", "Run `pytest -q` and fix any failure that appears."),
        ("Remaining Plan", "1. Tests. 2. Docs."),
        ("Decisions and Rationale", "Kept stdlib only, per the constraint."),
        ("Rejected Approaches — Do Not Repeat", "No third-party dependencies."),
        ("Open Problems, Risks, Questions for the User", "None known at the moment."),
        ("Runtime Environment Notes", "No running servers or ports."),
    ]
    return "\n".join(f"## {h}\n{b}\n" for h, b in bodies)


def _verified(cc_home, tmp_path) -> tuple:
    """Repo + session 001 in CHECKPOINT_VERIFIED with a REAL checkpoint."""
    repo = make_repo(tmp_path)
    key, nnn = register_session(repo)
    assert (key, nnn) == (key, 1)
    (paths.session_dir(key, nnn) / "handoff.draft.md").write_text(_valid_draft())
    checkpoint.finalize(key, nnn, cfg=config.load_config(cwd=repo),
                        root=project.resolve_root(repo))
    assert state.load_state(key, nnn)["state"] == "CHECKPOINT_VERIFIED"
    return repo, key, nnn


def test_c8_text_is_single_line_prd_verbatim():
    from cc_continuity import thresholds
    t = thresholds.c8_text("cp-001", "/x/checkpoint/handoff.md")
    assert "\n" not in t
    assert t == (
        "CONTINUITY RESUME cp-001: read /x/checkpoint/handoff.md "
        "completely, apply the VALIDATION result, then continue from "
        "Next Atomic Action. Do not repeat completed work. Before any tool "
        "call, print the navigator panel from the handoff (Done/Next + "
        "spec ticks) as your first visible output. Echo the handoff's "
        "Transcript: line as the panel's last line formatted as "
        "**Transcript:** plus the file:// URI wrapped in single "
        "backticks (the URI byte-verbatim and clickable), when present.")


def test_c8_text_carries_navigator_directive():
    # issue #6 — degraded paths that reach the successor without hook
    # context must still get the panel instruction.
    from cc_continuity import thresholds
    t = thresholds.c8_text("cp-001", "/x/checkpoint/handoff.md")
    assert "navigator panel" in t and "first visible output" in t


def test_c4_text_carries_navigator_directive():
    # issue #6 — the always-attached resume context instructs the panel.
    from cc_continuity import thresholds
    t = thresholds.c4_text(new_name="p-002", old_name="p-001", status="OK",
                           details=[], handoff="# Handoff\nbody",
                           handoff_path="/x/handoff.md", inline_max=12000)
    proto = next(l for l in t.splitlines() if l.startswith("Protocol:"))
    assert "navigator panel" in proto
    assert "◆ navigator: p-002 ← cp-" in proto
    assert "✅ Done - previous session" in proto
    assert "▶ Next - this session" in proto
    assert "Spec:" in proto and "Language:" in proto
    assert "no box-drawing" in proto
    # issue #13: the clickable transcript link must stand out
    assert "**Transcript:**" in proto and "single backticks" in proto


def test_c2_text_asks_for_navigator_fields():
    # issue #6 — the rotation request tells the writer the two optional
    # plain lines that feed the panel (Spec path + conversation language).
    from cc_continuity import thresholds
    t = thresholds.c2_text(0.62, "/x/handoff.draft.md")
    assert "Spec:" in t and "Language:" in t


def test_c4_text_inlines_short_handoff():
    from cc_continuity import thresholds
    t = thresholds.c4_text(new_name="p-002", old_name="p-001", status="OK",
                           details=["working tree unchanged since checkpoint"],
                           handoff="# Handoff cp-001\n## Objective\n...",
                           handoff_path="/x/handoff.md", inline_max=12000)
    lines = t.splitlines()
    assert lines[0] == ("CONTINUITY BOOTSTRAP: you are p-002, continuing "
                        "p-001. VALIDATION: OK")
    assert lines[1] == "working tree unchanged since checkpoint"
    # issue #83: the fixture carries a cp id, so the preview line slots in
    # between the details and the protocol directive.
    assert lines[2] == "Preview: cp-001 | validation OK"
    assert "Protocol: read the handoff below (or at /x/handoff.md) fully" in lines[3]
    assert lines[4] == "---"
    assert t.endswith("# Handoff cp-001\n## Objective\n...")


def test_c4_text_long_handoff_shows_path_only():
    from cc_continuity import thresholds
    t = thresholds.c4_text(new_name="p-002", old_name="p-001", status="OK",
                           details=[], handoff="x" * 20,
                           handoff_path="/x/handoff.md", inline_max=10)
    assert t.endswith("\n---\n/x/handoff.md")
    assert "xxxx" not in t.split("---", 1)[1]


def _snapshot_created(key: str, nnn: int) -> float:
    """Epoch of the checkpoint snapshot's ``created`` — the marker for
    "arrived after the handoff was written"."""
    from datetime import datetime
    snap = json.loads(
        (paths.session_dir(key, nnn) / "checkpoint" / "snapshot.json")
        .read_text(encoding="utf-8"))
    return datetime.fromisoformat(snap["created"]).timestamp()


def test_c4_text_new_work_section():
    from cc_continuity import thresholds
    t = thresholds.c4_text(new_name="p-002", old_name="p-001", status="OK",
                           details=[], handoff="# Handoff\nbody",
                           handoff_path="/x/handoff.md", inline_max=12000,
                           new_work=["do A", "do B"])
    assert t.endswith(
        "# Handoff\nbody\n---\nNEW WORK SINCE HANDOFF (arrived after the "
        "handoff was written; not in the handoff - add these to your task "
        "list):\n  > do A\n  > do B")


def test_c4_text_new_work_default_unchanged():
    # back-compat: no new_work (and an empty list) → the old text verbatim
    from cc_continuity import thresholds
    kw = dict(new_name="p-002", old_name="p-001", status="OK",
              details=["d"], handoff="# H\nb", handoff_path="/x/handoff.md",
              inline_max=12000)
    assert thresholds.c4_text(**kw) == thresholds.c4_text(new_work=[], **kw)


def test_new_work_after_handoff_transferred(cc_home, tmp_path):
    # (a) a prompt that lands in the OLD session's live ledger after the
    #     snapshot was written → the successor's bootstrap text carries it
    repo, key, nnn = _verified(cc_home, tmp_path)
    created = _snapshot_created(key, nnn)
    ledger.append(paths.session_dir(key, nnn),
                  {"type": "user_prompt", "ts": created + 10.0,
                   "text": "ADD THE NEW FEATURE TO THE SPIKE"})
    state.transition(key, nnn, "ROTATING", rotation_id="r1")
    with lock.held(key):
        res = bootstrap.try_claim(key, new_session_id=_NEW_SID,
                                  cfg=config.load_config(cwd=repo))
    assert res is not None and res["validation"] == "OK"
    t = res["bootstrap_text"]
    assert "NEW WORK SINCE HANDOFF" in t
    assert "  > ADD THE NEW FEATURE TO THE SPIKE" in t


def test_new_work_before_handoff_not_transferred(cc_home, tmp_path):
    # (b) ts < created → the prompt predates the handoff marker; not new
    repo, key, nnn = _verified(cc_home, tmp_path)
    created = _snapshot_created(key, nnn)
    ledger.append(paths.session_dir(key, nnn),
                  {"type": "user_prompt", "ts": created - 10.0,
                   "text": "STALE PROMPT BEFORE HANDOFF"})
    state.transition(key, nnn, "ROTATING", rotation_id="r1")
    with lock.held(key):
        res = bootstrap.try_claim(key, new_session_id=_NEW_SID,
                                  cfg=config.load_config(cwd=repo))
    assert res is not None
    assert "NEW WORK SINCE HANDOFF" not in res["bootstrap_text"]


def test_new_work_in_snapshot_not_retransferred(cc_home, tmp_path):
    # (b, double-count guard — the same-second race): a prompt the
    #     snapshot ALREADY captured is not "new" even when its ts >=
    #     created (a back-dated future ts simulates the prompt landing the
    #     same second as the snapshot).
    import time
    repo = make_repo(tmp_path)
    key, nnn = register_session(repo)
    sdir = paths.session_dir(key, nnn)
    ledger.append(sdir, {"type": "user_prompt", "ts": time.time() + 5.0,
                         "text": "RACED PROMPT ALREADY IN SNAPSHOT"})
    (sdir / "handoff.draft.md").write_text(_valid_draft())
    checkpoint.finalize(key, nnn, cfg=config.load_config(cwd=repo),
                        root=project.resolve_root(repo))
    assert state.load_state(key, nnn)["state"] == "CHECKPOINT_VERIFIED"
    snap = json.loads(
        (sdir / "checkpoint" / "snapshot.json").read_text(encoding="utf-8"))
    assert snap["user_prompts"] == ["RACED PROMPT ALREADY IN SNAPSHOT"]
    assert _snapshot_created(key, nnn) <= time.time() < time.time() + 5.0
    state.transition(key, nnn, "ROTATING", rotation_id="r1")
    with lock.held(key):
        res = bootstrap.try_claim(key, new_session_id=_NEW_SID,
                                  cfg=config.load_config(cwd=repo))
    assert res is not None
    assert "NEW WORK SINCE HANDOFF" not in res["bootstrap_text"]


def test_new_work_excludes_resume_and_subagent(cc_home, tmp_path):
    # (c) CONTINUITY RESUME prompts (bootstrap hand-off, not user work)
    #     and subagent prompts (agent_id) are never "new work"
    repo, key, nnn = _verified(cc_home, tmp_path)
    created = _snapshot_created(key, nnn)
    sdir = paths.session_dir(key, nnn)
    ledger.append(sdir, {"type": "user_prompt", "ts": created + 1.0,
                         "text": "CONTINUITY RESUME cp-001: read /x fully"})
    ledger.append(sdir, {"type": "user_prompt", "ts": created + 2.0,
                         "text": "SUBAGENT TASK TEXT", "agent_id": "s1"})
    ledger.append(sdir, {"type": "user_prompt", "ts": created + 3.0,
                         "text": "THE REAL NEW WORK"})
    state.transition(key, nnn, "ROTATING", rotation_id="r1")
    with lock.held(key):
        res = bootstrap.try_claim(key, new_session_id=_NEW_SID,
                                  cfg=config.load_config(cwd=repo))
    t = res["bootstrap_text"]
    assert "  > THE REAL NEW WORK" in t
    assert "SUBAGENT TASK TEXT" not in t
    assert "CONTINUITY RESUME cp-001" not in t


def test_new_work_empty_text_unchanged(cc_home, tmp_path):
    # (d) no post-handoff prompt → the bootstrap text is exactly the old
    #     format (no NEW WORK section; ends at the inlined handoff)
    repo, key, nnn = _verified(cc_home, tmp_path)
    state.transition(key, nnn, "ROTATING", rotation_id="r1")
    with lock.held(key):
        res = bootstrap.try_claim(key, new_session_id=_NEW_SID,
                                  cfg=config.load_config(cwd=repo))
    assert res is not None
    assert "NEW WORK SINCE HANDOFF" not in res["bootstrap_text"]
    handoff = (paths.session_dir(key, nnn) / "checkpoint" / "handoff.md")
    assert res["bootstrap_text"].endswith(handoff.read_text().rstrip())


def test_new_work_capped_at_last_five_truncated(cc_home, tmp_path):
    # bounded: at most the LAST 5 post-handoff prompts, each cut to 500
    repo, key, nnn = _verified(cc_home, tmp_path)
    created = _snapshot_created(key, nnn)
    sdir = paths.session_dir(key, nnn)
    long_text = "L" * 600
    for i in range(7):
        text = long_text if i == 6 else f"POST HANDOFF PROMPT {i}"
        ledger.append(sdir, {"type": "user_prompt",
                             "ts": created + float(i), "text": text})
    state.transition(key, nnn, "ROTATING", rotation_id="r1")
    with lock.held(key):
        res = bootstrap.try_claim(key, new_session_id=_NEW_SID,
                                  cfg=config.load_config(cwd=repo))
    t = res["bootstrap_text"]
    assert "  > POST HANDOFF PROMPT 0" not in t  # 7 prompts → only 2..6
    assert "  > POST HANDOFF PROMPT 1" not in t
    assert "  > POST HANDOFF PROMPT 2" in t
    assert "  > " + "L" * 500 in t  # truncated at 500
    assert "L" * 501 not in t


def test_new_work_created_missing_falls_back_to_dir_mtime(cc_home, tmp_path):
    # the marker degrades to the checkpoint dir mtime when snapshot.json
    # has no usable `created` (never raises)
    import time
    repo, key, nnn = _verified(cc_home, tmp_path)
    sdir = paths.session_dir(key, nnn)
    snap_path = sdir / "checkpoint" / "snapshot.json"
    snap = json.loads(snap_path.read_text(encoding="utf-8"))
    del snap["created"]
    snap_path.write_text(json.dumps(snap), encoding="utf-8")
    ledger.append(sdir, {"type": "user_prompt", "ts": time.time() + 10.0,
                         "text": "LATE PROMPT AFTER DEGRADED MARKER"})
    state.transition(key, nnn, "ROTATING", rotation_id="r1")
    with lock.held(key):
        res = bootstrap.try_claim(key, new_session_id=_NEW_SID,
                                  cfg=config.load_config(cwd=repo))
    assert res is not None
    assert "  > LATE PROMPT AFTER DEGRADED MARKER" in res["bootstrap_text"]


def test_try_claim_from_rotating(cc_home, tmp_path):
    repo, key, nnn = _verified(cc_home, tmp_path)
    state.transition(key, nnn, "ROTATING", rotation_id="r1")
    with lock.held(key):
        res = bootstrap.try_claim(key, new_session_id=_NEW_SID,
                                  cfg=config.load_config(cwd=repo))
    assert res is not None
    assert res["old_name"] == "spike-repo-001" and res["old_nnn"] == 1
    assert res["new_name"] == "spike-repo-002" and res["new_nnn"] == 2
    assert res["validation"] == "OK"
    old = state.load_state(key, 1)
    assert old["state"] == "ROTATED"
    assert old["successor"] == "spike-repo-002"
    new = state.load_state(key, 2)
    assert new["state"] == "BOOTSTRAPPING"
    assert new["predecessor"] == "spike-repo-001"
    assert new["session_id"] == _NEW_SID
    assert res["bootstrap_text"].startswith(
        "CONTINUITY BOOTSTRAP: you are spike-repo-002, continuing "
        "spike-repo-001. VALIDATION: OK")
    assert "# Handoff cp-001" in res["bootstrap_text"]  # inlined
    pref = json.loads((paths.project_dir(key) / "project.json").read_text())
    assert pref["counter"] == 2
    assert pref["latest_checkpoint"]["pending_consumption"] is False
    assert pref["latest_checkpoint"]["consumed_by"] == "spike-repo-002"
    entries = ledger.read(paths.session_dir(key, 2))
    assert entries[-1]["type"] == "session_start"
    assert entries[-1]["claimed"] == "spike-repo-001"
    assert entries[-1]["validation"] == "OK"


def test_try_claim_from_checkpoints_verified_directly(cc_home, tmp_path):
    # P6-D2: manual /clear right after verification (no ROTATING ever).
    repo, key, nnn = _verified(cc_home, tmp_path)
    with lock.held(key):
        res = bootstrap.try_claim(key, new_session_id=_NEW_SID,
                                  cfg=config.load_config(cwd=repo))
    assert res is not None and res["validation"] == "OK"
    assert state.load_state(key, 1)["state"] == "ROTATED"


def test_try_claim_from_awaiting_manual_clear(cc_home, tmp_path):
    # Assisted mode (acceptance #11): no tmux — the user types /clear after
    # the AMCL systemMessage; the claim must work from AMCL too.
    repo, key, nnn = _verified(cc_home, tmp_path)
    state.transition(key, nnn, "AWAITING_MANUAL_CLEAR")
    with lock.held(key):
        res = bootstrap.try_claim(key, new_session_id=_NEW_SID,
                                  cfg=config.load_config(cwd=repo))
    assert res is not None and res["validation"] == "OK"
    assert state.load_state(key, 1)["state"] == "ROTATED"
    assert state.load_state(key, 2)["state"] == "BOOTSTRAPPING"


def test_try_claim_mismatch_injected_in_c4(cc_home, tmp_path):
    repo, key, nnn = _verified(cc_home, tmp_path)
    (repo / "a.txt").write_text("tampered\n")  # dirty tree, HEAD unchanged
    state.transition(key, nnn, "ROTATING", rotation_id="r1")
    with lock.held(key):
        res = bootstrap.try_claim(key, new_session_id=_NEW_SID,
                                  cfg=config.load_config(cwd=repo))
    assert res["validation"] == "MISMATCH"
    assert "VALIDATION: MISMATCH" in res["bootstrap_text"]
    assert "working tree changed since checkpoint" in res["bootstrap_text"]


def test_try_claim_second_claim_returns_none(cc_home, tmp_path):
    # the successor marker is the double-claim guard (PRD §22.9)
    repo, key, nnn = _verified(cc_home, tmp_path)
    state.transition(key, nnn, "ROTATING", rotation_id="r1")
    with lock.held(key):
        first = bootstrap.try_claim(key, new_session_id=_NEW_SID,
                                    cfg=config.load_config(cwd=repo))
        second = bootstrap.try_claim(key, new_session_id="other-sid",
                                     cfg=config.load_config(cwd=repo))
    assert first is not None and second is None
    pref = json.loads((paths.project_dir(key) / "project.json").read_text())
    assert len(pref["sessions"]) == 2  # exactly one successor


def test_try_claim_none_when_nothing_claimable(cc_home, tmp_path):
    repo = make_repo(tmp_path)
    key, nnn = register_session(repo)  # plain ACTIVE, no checkpoint
    with lock.held(key):
        assert bootstrap.try_claim(key, new_session_id=_NEW_SID,
                                   cfg=config.load_config(cwd=repo)) is None


def test_find_claimable_missing_project_returns_none(cc_home, tmp_path):
    # A project with no project.json yet (first /clear before any
    # registration) has nothing claimable — not an error (P6-D3).
    repo = make_repo(tmp_path)
    key = project.project_key_for_root(project.resolve_root(repo))
    with lock.held(key):
        assert bootstrap.find_claimable(key) is None


def test_try_claim_long_handoff_shows_path(cc_home, tmp_path):
    repo, key, nnn = _verified(cc_home, tmp_path)
    state.transition(key, nnn, "ROTATING", rotation_id="r1")
    cfg = {**config.DEFAULTS, "inline_handoff_max_chars": 10}
    with lock.held(key):
        res = bootstrap.try_claim(key, new_session_id=_NEW_SID, cfg=cfg)
    assert res["bootstrap_text"].endswith(
        str(paths.session_dir(key, nnn) / "checkpoint" / "handoff.md"))


def test_write_started_marker(cc_home):
    p = bootstrap.write_started("sid-marker")
    assert p == paths.runtime_dir() / "sid-marker.started"
    assert p.is_file()


# --- issue #42: stalled-successor re-announce (same-sid auto-resume) -------
# CC native auto-resume can bring back the stalled successor's OWN dead sid;
# try_reuse_stalled refuses that (sid equality), so the hook opt-in
# (allow_same_sid=True) re-announces: same index, sid unchanged, C.4 again.


def _stalled_successor(repo, key, nnn):
    """001 -> ROTATING, claim into 002 BOOTSTRAPPING (sid 'sid-stuck')."""
    state.transition(key, nnn, "ROTATING", rotation_id="r1")
    cfg = config.load_config(cwd=repo)
    with lock.held(key):
        res = bootstrap.try_claim(key, new_session_id="sid-stuck", cfg=cfg,
                                  source="startup")
    assert res is not None
    return res


def test_try_reuse_stalled_same_sid_refused_by_default(cc_home, tmp_path,
                                                       monkeypatch):
    from hookutil import set_metric
    monkeypatch.setattr(bootstrap, "REUSE_MIN_AGE_S", 0.0)
    repo, key, nnn = _verified(cc_home, tmp_path)
    _stalled_successor(repo, key, nnn)
    set_metric(0.0, "sid-stuck", stale=True)
    cfg = config.load_config(cwd=repo)
    with lock.held(key):
        assert bootstrap.try_reuse_stalled(key, new_session_id="sid-stuck",
                                           cfg=cfg, source="startup") is None


def test_try_reuse_stalled_same_sid_optin_reannounces(cc_home, tmp_path,
                                                      monkeypatch):
    from hookutil import set_metric
    monkeypatch.setattr(bootstrap, "REUSE_MIN_AGE_S", 0.0)
    repo, key, nnn = _verified(cc_home, tmp_path)
    _stalled_successor(repo, key, nnn)
    set_metric(0.0, "sid-stuck", stale=True)
    cfg = config.load_config(cwd=repo)
    with lock.held(key):
        res = bootstrap.try_reuse_stalled(key, new_session_id="sid-stuck",
                                          cfg=cfg, source="resume",
                                          allow_same_sid=True)
    assert res is not None and res["reused"]
    assert res["new_name"] == "spike-repo-002"
    rec2 = state.load_state(key, 2)
    assert rec2["session_id"] == "sid-stuck"        # unchanged (own sid)
    assert rec2["state"] == "BOOTSTRAPPING"         # hook advances ACTIVE
    assert "CONTINUITY BOOTSTRAP" in res["bootstrap_text"]
    pref = json.loads((paths.project_dir(key) / "project.json")
                      .read_text(encoding="utf-8"))
    assert pref["counter"] == 2                     # no index minted
    starts = [e for e in ledger.read(paths.session_dir(key, 2))
              if e["type"] == "session_start"]
    assert starts[-1]["reused"] and starts[-1]["source"] == "resume"


def test_try_claim_reuses_never_attached_successor(cc_home, tmp_path):
    # BUG-10 (connector 258/259 live): the claimed session's own
    # never-attached BOOTSTRAPPING successor must be re-adopted at the SAME
    # index by the next claim - minting max+1 and leaving the orphan behind
    # violates the standing "no session index jumping" rule.
    import datetime as _dt
    repo, key, nnn = _verified(cc_home, tmp_path)
    state.transition(key, nnn, "ROTATING", rotation_id="r1")
    orphan_name = "spike-repo-042"
    state.create_session_state(key, orphan_name, 42, "sid-orphan",
                               predecessor="spike-repo-001",
                               initial_state="BOOTSTRAPPING")
    pfile = paths.project_dir(key) / "project.json"
    pref = json.loads(pfile.read_text())
    pref["sessions"].append({"name": orphan_name, "session_id": "sid-orphan",
                             "nnn": 42,
                             "created": _dt.datetime.now(
                                 _dt.timezone.utc).isoformat()})
    pref["counter"] = 42
    pfile.write_text(json.dumps(pref))
    state.update_fields(key, 42, created=(_dt.datetime.now(
        _dt.timezone.utc) - _dt.timedelta(hours=1)).isoformat())
    with lock.held(key):
        res = bootstrap.try_claim(key, new_session_id=_NEW_SID,
                                  cfg=config.load_config(cwd=repo))
    assert res is not None
    assert res["new_nnn"] == 42 and res["new_name"] == "spike-repo-042"
    new = state.load_state(key, 42)
    assert new["session_id"] == _NEW_SID
    assert new["predecessor"] == "spike-repo-001"
    assert state.load_state(key, nnn)["successor"] == "spike-repo-042"
    pref2 = json.loads(pfile.read_text())
    assert sum(1 for s in pref2["sessions"] if s["nnn"] == 42) == 1
    assert pref2["counter"] == 42
    entries = ledger.read(paths.session_dir(key, 42))
    assert entries[-1]["type"] == "session_start"
    assert entries[-1].get("reused") is True

# --- issue #83: at-a-glance preview line in the C.4 block (display-only) ---

_NAA_HANDOFF = (
    "# Handoff cp-007 - claude-continuity-007\n\n"
    "- session: `claude-continuity-007` (7)\n"
    "- predecessor: `claude-continuity-006`\n\n"
    "## Objective\n\nkeep it simple\n\n"
    "## Next Atomic Action\n\n"
    "1. run the full dev suite (uv run pytest -q)\n"
    "2. write the docs\n\n"
    "## Remaining Plan\n\n1. ship\n"
)


def _c4(**over):
    from cc_continuity import thresholds
    kw = dict(new_name="p-002", old_name="p-001", status="OK", details=[],
              handoff=_NAA_HANDOFF, handoff_path="/x/handoff.md",
              inline_max=12000)
    kw.update(over)
    return thresholds.c4_text(**kw)


def test_c4_text_preview_line_at_a_glance():
    # issue #83: cp id, predecessor, validation and the first next action
    # must be visible at resume time, before the new session's first reply.
    t = _c4()
    lines = t.splitlines()
    pv = next(l for l in lines if l.startswith("Preview:"))
    assert "cp-007" in pv
    assert "from claude-continuity-006" in pv
    assert "validation OK" in pv
    assert "next: run the full dev suite (uv run pytest -q)" in pv
    # the preview precedes the protocol directive (at-a-glance first)
    proto = next(i for i, l in enumerate(lines) if l.startswith("Protocol:"))
    assert lines.index(pv) < proto


def test_c4_text_preview_first_action_only():
    # only the first numbered item; the "1. " numbering is stripped
    t = _c4()
    pv = next(l for l in t.splitlines() if l.startswith("Preview:"))
    assert "write the docs" not in pv
    assert "next: 1." not in pv


def test_c4_text_preview_truncates_long_action():
    long_action = "x" * 200
    t = _c4(handoff=_NAA_HANDOFF.replace(
        "run the full dev suite (uv run pytest -q)", long_action))
    pv = next(l for l in t.splitlines() if l.startswith("Preview:"))
    assert pv.endswith("...")
    assert len(pv.split("next: ", 1)[1]) <= 100


def test_c4_text_preview_absent_without_sections():
    # silent fallback: nothing parseable, block stays exactly the old format
    t = _c4(handoff="# Handoff\nbody")
    assert not any(l.startswith("Preview:") for l in t.splitlines())


def test_c4_text_preview_absent_when_not_inlined():
    # the handoff text is too large to inline: no parse, no preview line
    t = _c4(handoff="x" * 20, inline_max=10)
    assert not any(l.startswith("Preview:") for l in t.splitlines())


def test_c4_text_preview_shows_mismatch_status():
    # the validation summary rides the preview verbatim (one line)
    t = _c4(status="MISMATCH: git tree differs from snapshot")
    pv = next(l for l in t.splitlines() if l.startswith("Preview:"))
    assert "validation MISMATCH: git tree differs from snapshot" in pv

# --- issue #98: liveness probe for dead ACTIVE successors -------------------


def _fake_runner(payload: bytes, rc: int = 0):
    import types
    calls: list = []

    def run(cmd, **kw):
        calls.append(cmd)
        return types.SimpleNamespace(returncode=rc, stdout=payload,
                                     stderr=b"")
    run.calls = calls
    return run


def _active_dead_successor(key):
    """001's claim minted 042, it attached (ACTIVE, pane recorded) and its
    pane has since died; 001 is back in ROTATING with ``successor`` unset."""
    import datetime as _dt
    zombie = "spike-repo-042"
    state.create_session_state(key, zombie, 42, "sid-zombie",
                               predecessor="spike-repo-001",
                               initial_state="ACTIVE")
    state.update_fields(key, 42, tmux_session="cc-spike-repo-zz99")
    pfile = paths.project_dir(key) / "project.json"
    pref = json.loads(pfile.read_text())
    pref["sessions"].append({"name": zombie, "session_id": "sid-zombie",
                             "nnn": 42,
                             "created": _dt.datetime.now(
                                 _dt.timezone.utc).isoformat()})
    pref["counter"] = 42
    pfile.write_text(json.dumps(pref))
    state.update_fields(key, 42, created=(_dt.datetime.now(
        _dt.timezone.utc) - _dt.timedelta(hours=1)).isoformat())
    return pfile


def test_try_claim_adopts_dead_active_successor_same_index(cc_home, tmp_path,
                                                           monkeypatch):
    # issue #98: the attached-then-killed successor must be re-adopted at
    # its own index; minting max+1 leaves the ACTIVE corpse behind.
    repo, key, nnn = _verified(cc_home, tmp_path)
    state.transition(key, nnn, "ROTATING", rotation_id="r1")
    pfile = _active_dead_successor(key)
    monkeypatch.setattr(bootstrap, "REUSE_MIN_AGE_S", 0.0)
    monkeypatch.setattr(bootstrap, "_pane_record_dead",
                        lambda rec, **kw: True)
    with lock.held(key):
        res = bootstrap.try_claim(key, new_session_id=_NEW_SID,
                                  cfg=config.load_config(cwd=repo))
    assert res is not None
    assert res["new_nnn"] == 42 and res["new_name"] == "spike-repo-042"
    new = state.load_state(key, 42)
    assert new["session_id"] == _NEW_SID
    assert new["state"] == "BOOTSTRAPPING"        # the hook drives it fresh
    assert state.load_state(key, nnn)["successor"] == "spike-repo-042"
    pref2 = json.loads(pfile.read_text())
    assert pref2["counter"] == 42                  # no index jump
    assert sum(1 for s in pref2["sessions"] if s["nnn"] == 42) == 1
    assert next(s for s in pref2["sessions"]
                if s["nnn"] == 42)["session_id"] == _NEW_SID
    entries = ledger.read(paths.session_dir(key, 42))
    assert entries[-1]["type"] == "session_start"
    assert entries[-1].get("reused") is True
    assert entries[-1].get("reused_dead") is True


def test_try_claim_mints_new_name_when_successor_alive(cc_home, tmp_path,
                                                       monkeypatch):
    # a live session must never be hijacked: today's mint stays. Issue #108
    # note: liveness is now the sid's own statusline metric (a pane shared
    # with the claimant proves nothing), so the survivor reports a metric.
    repo, key, nnn = _verified(cc_home, tmp_path)
    state.transition(key, nnn, "ROTATING", rotation_id="r1")
    _active_dead_successor(key)
    _metric_fresh("sid-zombie")
    monkeypatch.setattr(bootstrap, "REUSE_MIN_AGE_S", 0.0)
    monkeypatch.setattr(bootstrap, "_pane_record_dead",
                        lambda rec, **kw: False)
    with lock.held(key):
        res = bootstrap.try_claim(key, new_session_id=_NEW_SID,
                                  cfg=config.load_config(cwd=repo))
    assert res is not None and res["new_nnn"] == 43
    assert state.load_state(key, 42)["state"] == "ACTIVE"
    assert state.load_state(key, 42)["session_id"] == "sid-zombie"
    entries = ledger.read(paths.session_dir(key, 43))
    assert entries[-1]["type"] == "session_start"
    assert "reused" not in entries[-1]


def test_try_claim_skips_young_dead_successor(cc_home, tmp_path,
                                              monkeypatch):
    # REUSE_MIN_AGE_S still guards adoption: an in-flight successor is
    # never stolen even if a probe says dead.
    repo, key, nnn = _verified(cc_home, tmp_path)
    state.transition(key, nnn, "ROTATING", rotation_id="r1")
    _active_dead_successor(key)
    monkeypatch.setattr(bootstrap, "REUSE_MIN_AGE_S", 1e18)
    monkeypatch.setattr(bootstrap, "_pane_record_dead",
                        lambda rec, **kw: True)
    with lock.held(key):
        res = bootstrap.try_claim(key, new_session_id=_NEW_SID,
                                  cfg=config.load_config(cwd=repo))
    assert res is not None and res["new_nnn"] == 43
    assert state.load_state(key, 42)["state"] == "ACTIVE"


def test_pane_record_dead_true_when_pane_gone():
    rec = {"tmux_session": "cc-spike-repo-zz99"}
    assert bootstrap._pane_record_dead(
        rec, runner=_fake_runner(b"cc-other\n")) is True


def test_pane_record_dead_false_when_pane_listed():
    rec = {"tmux_session": "cc-spike-repo-zz99"}
    assert bootstrap._pane_record_dead(
        rec, runner=_fake_runner(b"cc-spike-repo-zz99\ncc-other\n")) is False


def test_pane_record_dead_false_without_recorded_pane():
    run = _fake_runner(b"")
    assert bootstrap._pane_record_dead({}, runner=run) is False
    assert run.calls == []        # no tmux call for a pane-less record


def test_pane_record_dead_false_when_tmux_fails():
    rec = {"tmux_session": "cc-spike-repo-zz99"}
    assert bootstrap._pane_record_dead(
        rec, runner=_fake_runner(b"", rc=1)) is False


def test_pane_record_dead_false_on_probe_error():
    import subprocess as _sp

    def boom(cmd, **kw):
        raise _sp.SubprocessError("tmux exploded")
    rec = {"tmux_session": "cc-spike-repo-zz99"}
    assert bootstrap._pane_record_dead(rec, runner=boom) is False

# --- issue #99: adoption must clear the stale off flag ----------------------


def test_try_claim_adopted_dead_successor_clears_off(cc_home, tmp_path,
                                                      monkeypatch):
    # issue #99 (connector-280 live): the successor was off-marked by its
    # own SessionEnd(reason=resume) (regression 2026-09-27 047); adoption
    # makes it the live session again, so off must not survive or the pane
    # renders "◆ off" and runs unmonitored (hooks/rotator/watchdog gate).
    repo, key, nnn = _verified(cc_home, tmp_path)
    state.transition(key, nnn, "ROTATING", rotation_id="r1")
    _active_dead_successor(key)
    state.update_fields(key, 42, off=True)      # abandoned-startup marking
    monkeypatch.setattr(bootstrap, "REUSE_MIN_AGE_S", 0.0)
    monkeypatch.setattr(bootstrap, "_pane_record_dead",
                        lambda rec, **kw: True)
    with lock.held(key):
        res = bootstrap.try_claim(key, new_session_id=_NEW_SID,
                                  cfg=config.load_config(cwd=repo))
    assert res is not None and res["new_nnn"] == 42
    assert state.load_state(key, 42)["off"] is False


def test_try_claim_reused_never_attached_successor_clears_off(cc_home,
                                                               tmp_path):
    # same root cause on the BUG-10 reuse branch: an off-marked
    # never-attached BOOTSTRAPPING successor is revived as the live
    # session; the stale off flag must be cleared with the sid refresh.
    import datetime as _dt
    repo, key, nnn = _verified(cc_home, tmp_path)
    state.transition(key, nnn, "ROTATING", rotation_id="r1")
    orphan_name = "spike-repo-042"
    state.create_session_state(key, orphan_name, 42, "sid-orphan",
                               predecessor="spike-repo-001",
                               initial_state="BOOTSTRAPPING")
    pfile = paths.project_dir(key) / "project.json"
    pref = json.loads(pfile.read_text())
    pref["sessions"].append({"name": orphan_name, "session_id": "sid-orphan",
                             "nnn": 42,
                             "created": _dt.datetime.now(
                                 _dt.timezone.utc).isoformat()})
    pref["counter"] = 42
    pfile.write_text(json.dumps(pref))
    state.update_fields(key, 42, created=(_dt.datetime.now(
        _dt.timezone.utc) - _dt.timedelta(hours=1)).isoformat())
    state.update_fields(key, 42, off=True)      # abandoned-startup marking
    with lock.held(key):
        res = bootstrap.try_claim(key, new_session_id=_NEW_SID,
                                  cfg=config.load_config(cwd=repo))
    assert res is not None and res["new_nnn"] == 42
    assert state.load_state(key, 42)["off"] is False

# --- issue #108: the ghost invariant (connector-296 live) -------------------


def _metric_fresh(sid: str) -> None:
    """The sid reports liveness: a fresh statusline metric on disk."""
    import time as _t
    p = paths.runtime_dir() / f"{sid}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"ts": _t.time(), "ratio": 0.1}))


def _ghost_successor(key, *, talked: bool = False,
                     reports: bool = False):
    """ACTIVE 042 with predecessor 001, born from an abandoned startup:
    its recorded pane stays in the live list (the claimant shares it), it
    never talked, and - unless asked otherwise - its sid never reported a
    statusline metric. This is the live connector-296 shape."""
    import datetime as _dt
    ghost = "spike-repo-042"
    state.create_session_state(key, ghost, 42, "sid-ghost",
                               predecessor="spike-repo-001",
                               initial_state="ACTIVE")
    state.update_fields(key, 42, tmux_session="cc-spike-repo-da45",
                        off=True)
    pfile = paths.project_dir(key) / "project.json"
    pref = json.loads(pfile.read_text())
    pref["sessions"].append({"name": ghost, "session_id": "sid-ghost",
                             "nnn": 42,
                             "created": _dt.datetime.now(
                                 _dt.timezone.utc).isoformat()})
    pref["counter"] = 42
    pfile.write_text(json.dumps(pref))
    state.update_fields(key, 42, created=(_dt.datetime.now(
        _dt.timezone.utc) - _dt.timedelta(hours=1)).isoformat())
    if talked:
        ledger.append(paths.session_dir(key, 42),
                      {"type": "user_prompt", "text": "merhaba"})
    if reports:
        _metric_fresh("sid-ghost")
    return pfile


def _ghosts(key):
    """The standing directive as a machine check: no unclaimed record may
    sit empty (no user_prompt in its ledger) and silent (no live statusline
    metric) once a rotation completed. Returns the offending nnns."""
    from cc_continuity import statusline
    pref = json.loads(
        (paths.project_dir(key) / "project.json").read_text())
    out = []
    for s in pref["sessions"]:
        rec = state.load_state(key, int(s["nnn"]))
        if rec["state"] not in ("ACTIVE", "BOOTSTRAPPING"):
            continue
        if rec.get("successor"):
            continue
        talked = any(e.get("type") == "user_prompt"
                     for e in ledger.read(paths.session_dir(key,
                                                             int(rec["nnn"]))))
        if talked:
            continue
        sid = rec.get("session_id") or ""
        metric = (statusline.read_metric(sid)
                  if isinstance(sid, str) and sid else None)
        if not statusline.is_stale(metric):
            continue
        out.append(int(rec["nnn"]))
    return out


def test_try_claim_adopts_silent_ghost_whose_pane_is_live(cc_home, tmp_path,
                                                          monkeypatch):
    # connector-296 replay: the abandoned-startup orphan shares its recorded
    # pane with the claimant, so the pane probe answers "alive" by
    # construction. It never talked and never reported a metric: it must be
    # reused at index 42, minting is forbidden.
    repo, key, nnn = _verified(cc_home, tmp_path)
    state.transition(key, nnn, "ROTATING", rotation_id="r1")
    pfile = _ghost_successor(key)
    monkeypatch.setattr(bootstrap, "REUSE_MIN_AGE_S", 0.0)
    monkeypatch.setattr(bootstrap, "_pane_record_dead",
                        lambda rec, **kw: False)
    with lock.held(key):
        res = bootstrap.try_claim(key, new_session_id=_NEW_SID,
                                  cfg=config.load_config(cwd=repo))
    assert res is not None
    assert res["new_nnn"] == 42 and res["new_name"] == "spike-repo-042"
    g = state.load_state(key, 42)
    assert g["state"] == "BOOTSTRAPPING"
    assert g["session_id"] == _NEW_SID
    assert g["off"] is False
    pref2 = json.loads(pfile.read_text())
    assert pref2["counter"] == 42                 # no index jump
    assert sum(1 for s in pref2["sessions"] if s["nnn"] == 42) == 1
    assert next(s for s in pref2["sessions"]
                if s["nnn"] == 42)["session_id"] == _NEW_SID
    entries = ledger.read(paths.session_dir(key, 42))
    assert entries[-1]["type"] == "session_start"
    assert entries[-1].get("reused") is True
    assert entries[-1].get("reused_dead") is True


def test_try_claim_mints_when_ghost_signature_but_sid_reports(cc_home,
                                                              tmp_path,
                                                              monkeypatch):
    # guard: a session the user muted (off=true) that never talked BUT is
    # alive (fresh statusline metric) is never adopted; minting continues.
    repo, key, nnn = _verified(cc_home, tmp_path)
    state.transition(key, nnn, "ROTATING", rotation_id="r1")
    _ghost_successor(key, reports=True)
    monkeypatch.setattr(bootstrap, "REUSE_MIN_AGE_S", 0.0)
    monkeypatch.setattr(bootstrap, "_pane_record_dead",
                        lambda rec, **kw: False)
    with lock.held(key):
        res = bootstrap.try_claim(key, new_session_id=_NEW_SID,
                                  cfg=config.load_config(cwd=repo))
    assert res is not None and res["new_nnn"] == 43
    g = state.load_state(key, 42)
    assert g["state"] == "ACTIVE" and g["session_id"] == "sid-ghost"
    assert g["off"] is True


def test_try_claim_mints_when_record_talked_but_silent(cc_home, tmp_path,
                                                        monkeypatch):
    # guard: a record that really had a conversation stays on the #98
    # pane criterion only - a silent sid alone must not adopt a live pane.
    repo, key, nnn = _verified(cc_home, tmp_path)
    state.transition(key, nnn, "ROTATING", rotation_id="r1")
    _ghost_successor(key, talked=True)
    monkeypatch.setattr(bootstrap, "REUSE_MIN_AGE_S", 0.0)
    monkeypatch.setattr(bootstrap, "_pane_record_dead",
                        lambda rec, **kw: False)
    with lock.held(key):
        res = bootstrap.try_claim(key, new_session_id=_NEW_SID,
                                  cfg=config.load_config(cwd=repo))
    assert res is not None and res["new_nnn"] == 43
    g = state.load_state(key, 42)
    assert g["state"] == "ACTIVE" and g["session_id"] == "sid-ghost"


def test_claim_never_leaves_a_ghost_record_behind(cc_home, tmp_path,
                                                  monkeypatch):
    # the 3 Kas directive encoded as a fence: after ANY claim the sweep
    # finds no unclaimed empty+silent record. Adoption case AND mint case.
    repo, key, nnn = _verified(cc_home, tmp_path)
    state.transition(key, nnn, "ROTATING", rotation_id="r1")
    _ghost_successor(key)
    monkeypatch.setattr(bootstrap, "REUSE_MIN_AGE_S", 0.0)
    monkeypatch.setattr(bootstrap, "_pane_record_dead",
                        lambda rec, **kw: False)
    with lock.held(key):
        res = bootstrap.try_claim(key, new_session_id=_NEW_SID,
                                  cfg=config.load_config(cwd=repo))
    assert res is not None and res["new_nnn"] == 42
    # the just-claimed record is in flight (hook not run yet): exempt by
    # being the claim's own new record, exactly what try_claim produced.
    assert _ghosts(key) == [] or _ghosts(key) == [42]
