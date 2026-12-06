"""lanes_enabled opt-in gate (lane-isolation spec Design 8, round-14-ek).

Spec tests T4 (fail-closed types), T5 (kill switch incl. the per-call
LANES_OFF stat), T7 (doctor layer report + invalid-type warning).
T1/T2 (hooks never enter a lane code path with the flag OFF) get their
hook-level coverage when the lane module lands; until then no lane code
exists at all, so the gate here is the flat DEFAULTS key plus fail-closed
reads. The global config.json NEVER carries the key by policy (8.1b);
lanes_status reports the layer so a violation stays visible.
"""

import json

import pytest

from cc_continuity import cli, config, doctor, install, paths
from test_install import FakeRun


@pytest.fixture
def proj(tmp_path):
    """Plain project dir (no git: the project-file probe consults cwd
    itself outside a repo, config.py walk rule)."""
    p = tmp_path / "proj"
    p.mkdir()
    return p


def _flag(proj, value):
    d = proj / ".claude"
    d.mkdir(parents=True, exist_ok=True)
    (d / "continuity.json").write_text(
        json.dumps({"lanes_enabled": value}), encoding="utf-8")


def _status(proj):
    cfg = config.load_config(cwd=proj)
    return config.lanes_status(cfg, cwd=proj)


def test_defaults_carry_flat_false_key():
    assert "lanes_enabled" in config.DEFAULTS
    assert config.DEFAULTS["lanes_enabled"] is False


def test_default_off(cc_home, proj):
    assert config.lanes_enabled(config.load_config(cwd=proj)) is False
    assert _status(proj) == (False, "default")


@pytest.mark.parametrize("bad", ["true", 1, "1", None, [], {}, 0])
def test_t4_fail_closed_types(cc_home, proj, bad):
    # True ONLY for a real bool True; anything else fails CLOSED.
    _flag(proj, bad)
    value, layer = _status(proj)
    assert value is False
    assert layer == (f"invalid:project:"
                     f"{proj / '.claude' / 'continuity.json'}")


def test_project_true(cc_home, proj):
    _flag(proj, True)
    value, layer = _status(proj)
    assert value is True
    assert layer == f"project:{proj / '.claude' / 'continuity.json'}"


def test_global_layer_then_project_override(cc_home, proj):
    (cc_home / "config.json").write_text(
        json.dumps({"lanes_enabled": True}), encoding="utf-8")
    assert _status(proj) == (True, "global")
    _flag(proj, False)
    value, layer = _status(proj)
    assert value is False
    assert layer.startswith("project:")


def test_t5_env_kill(cc_home, proj, monkeypatch):
    _flag(proj, True)
    assert _status(proj)[0] is True
    monkeypatch.setenv("CC_CONTINUITY_LANES", "0")
    assert _status(proj) == (False, "env")
    monkeypatch.delenv("CC_CONTINUITY_LANES")
    assert _status(proj)[0] is True  # back to the project layer


def test_t5_lanes_off_file_is_per_call(cc_home, proj):
    # The C76 reason: hooks of RUNNING sessions inherit the launching
    # claude's process env, so a later export cannot reach them - the
    # FILE must, at their NEXT call. Toggle the file between calls in
    # the same process: no restart involved.
    _flag(proj, True)
    off = paths.continuity_home() / "LANES_OFF"
    assert _status(proj)[0] is True
    off.write_text("", encoding="utf-8")
    assert _status(proj) == (False, "LANES_OFF")
    assert config.lanes_enabled(config.load_config(cwd=proj)) is False
    off.unlink()
    assert _status(proj)[0] is True


# --- T7: doctor layer report -----------------------------------------------------

def _lanes_check(h, cwd, monkeypatch):
    from test_doctor import _which_ok
    monkeypatch.chdir(cwd)
    checks = doctor.run_doctor(h, runner=FakeRun(), which=_which_ok)
    return next(c for c in checks if c.name == "lanes")


def test_t7_doctor_reports_value_and_layer(cc_home, proj, monkeypatch):
    c = _lanes_check(cc_home, proj, monkeypatch)
    assert c.ok and not c.warning
    assert "lanes_enabled=False (default)" in c.detail
    _flag(proj, True)
    c = _lanes_check(cc_home, proj, monkeypatch)
    assert c.ok and not c.warning
    assert "lanes_enabled=True (project:" in c.detail


def test_t7_doctor_warns_on_invalid_type(cc_home, proj, monkeypatch):
    _flag(proj, "true")
    c = _lanes_check(cc_home, proj, monkeypatch)
    assert c.warning
    assert "lanes_enabled must be bool; treated as false" in c.detail


# --- B6: doctor lane health (Design 4.1 + 4.5, read-only) --------------------

def _mk_lane_meta(h):
    d = h / ".claude-continuity" / "lanes" / "connector" / "alpha"
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({"slug": "alpha"}),
                                 encoding="utf-8")


def _named_checks(h, cwd, monkeypatch, names):
    from test_doctor import _which_ok
    monkeypatch.chdir(cwd)
    checks = {c.name: c for c in
              doctor.run_doctor(h, runner=FakeRun(), which=_which_ok)}
    return [checks[n] for n in names if n in checks]


def _cc_settings(h, obj):
    st = h / ".claude"
    st.mkdir(parents=True, exist_ok=True)
    (st / "settings.json").write_text(json.dumps(obj), encoding="utf-8")


def test_b6_cleanup_warns_when_lanes_short(cc_home, proj, monkeypatch):
    _flag(proj, True)
    _mk_lane_meta(cc_home)
    _cc_settings(cc_home, {"cleanupPeriodDays": 30})
    c, = _named_checks(cc_home, proj, monkeypatch, ["lanes.transcripts"])
    assert c.warning and "cleanupPeriodDays=30" in c.detail


def test_b6_cleanup_3650_ok(cc_home, proj, monkeypatch):
    _flag(proj, True)
    _mk_lane_meta(cc_home)
    _cc_settings(cc_home, {"cleanupPeriodDays": 3650})
    c, = _named_checks(cc_home, proj, monkeypatch, ["lanes.transcripts"])
    assert c.ok and not c.warning


def test_b6_missing_settings_warns(cc_home, proj, monkeypatch):
    _flag(proj, True)
    _mk_lane_meta(cc_home)
    c, = _named_checks(cc_home, proj, monkeypatch, ["lanes.transcripts"])
    assert c.warning and "None" in c.detail


def test_b6_name_source_warns_then_ok(cc_home, proj, monkeypatch):
    _flag(proj, True)
    _mk_lane_meta(cc_home)
    _cc_settings(cc_home, {"cleanupPeriodDays": 3650})
    monkeypatch.setenv("CLAUDE_MEM_PROJECT_NAME_SOURCE", "git-remote")
    c, = _named_checks(cc_home, proj, monkeypatch, ["lanes.name-source"])
    assert c.warning and "git-remote" in c.detail
    monkeypatch.setenv("CLAUDE_MEM_PROJECT_NAME_SOURCE", "path")
    c, = _named_checks(cc_home, proj, monkeypatch, ["lanes.name-source"])
    assert c.ok and not c.warning


def _cache_file(h, obj):
    st = h / ".claude"
    st.mkdir(parents=True, exist_ok=True)
    (st / "mcp-needs-auth-cache.json").write_text(json.dumps(obj),
                                                  encoding="utf-8")


def test_b6_cache_warns_on_stale_claude_mem(cc_home, proj, monkeypatch):
    # cp-312 fix 1 companion: a leftover claude-mem entry (a lane session
    # exited while nothing purged) must be VISIBLE in doctor.
    _flag(proj, True)
    _mk_lane_meta(cc_home)
    _cc_settings(cc_home, {"cleanupPeriodDays": 3650})
    _cache_file(cc_home, {"plugin:claude-mem:mcp-search": {"timestamp": 1,
                                                           "id": "x"}})
    found = _named_checks(cc_home, proj, monkeypatch, ["lanes.cache"])
    assert found and found[0].warning and "claude-mem" in found[0].detail


def test_b6_cache_ok_when_clean_or_missing(cc_home, proj, monkeypatch):
    _flag(proj, True)
    _mk_lane_meta(cc_home)
    _cc_settings(cc_home, {"cleanupPeriodDays": 3650})
    found = _named_checks(cc_home, proj, monkeypatch, ["lanes.cache"])
    assert found and found[0].ok  # missing file: clean
    _cache_file(cc_home, {"mcp__other__server": {"timestamp": 2, "id": "y"}})
    found = _named_checks(cc_home, proj, monkeypatch, ["lanes.cache"])
    assert found and found[0].ok and not found[0].warning


def test_b6_skipped_without_lanes(cc_home, proj, monkeypatch):
    _flag(proj, True)  # flag ON but no meta.json anywhere
    _cache_file(cc_home, {"plugin:claude-mem:mcp-search": {"timestamp": 1,
                                                           "id": "x"}})
    found = _named_checks(cc_home, proj, monkeypatch,
                          ["lanes.transcripts", "lanes.name-source",
                           "lanes.cache"])
    assert found == []


def test_b6_skipped_flag_off(cc_home, proj, monkeypatch):
    # 8.2: with the flag OFF doctor skips the lane checks entirely
    _mk_lane_meta(cc_home)
    _cc_settings(cc_home, {"cleanupPeriodDays": 30})
    _cache_file(cc_home, {"plugin:claude-mem:mcp-search": {"timestamp": 1,
                                                           "id": "x"}})
    monkeypatch.setenv("CLAUDE_MEM_PROJECT_NAME_SOURCE", "git-remote")
    found = _named_checks(cc_home, proj, monkeypatch,
                          ["lanes.transcripts", "lanes.name-source",
                           "lanes.cache"])
    assert found == []


# ------------------------------------------------- 8.1b persistence seal
# (0.3.91 finding): the installer materialized DEFAULTS into the global
# config.json, which put "lanes_enabled": false on disk and contradicted
# "never writes the flag into the global config". Every save of the global
# config must drop the key: the installer save, the configure save and the
# uninstall save. Read paths keep tolerating a stale key (lanes_status
# still reports the "global" layer for visibility).


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    """Full fake HOME for the installer save tests (test_install parity)."""
    home = tmp_path / "home"
    home.mkdir()
    (home / ".local" / "bin").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CC_CONTINUITY_HOME", str(home / ".claude-continuity"))
    return home


def _global_cfg(home):
    p = home / ".claude-continuity" / "config.json"
    if not p.is_file():
        return {}
    return json.loads(p.read_text(encoding="utf-8"))


def test_install_never_writes_lane_flag_to_global_config(fake_home):
    install.install(fake_home, window=262144, runner=FakeRun())
    cfg = _global_cfg(fake_home)
    assert "install" in cfg  # the save really happened
    assert "lanes_enabled" not in cfg


@pytest.mark.parametrize("stale", [False, True])
def test_install_drops_preexisting_lane_flag_on_save(fake_home, stale):
    store = fake_home / ".claude-continuity"
    store.mkdir(parents=True, exist_ok=True)
    (store / "config.json").write_text(
        json.dumps({"lanes_enabled": stale, "notify_enabled": True}),
        encoding="utf-8")
    install.install(fake_home, window=262144, runner=FakeRun())
    cfg = _global_cfg(fake_home)
    assert "lanes_enabled" not in cfg
    assert cfg["notify_enabled"] is True  # user keys survive the drop


def test_configure_save_drops_preexisting_lane_flag(cc_home):
    (cc_home / "config.json").write_text(
        json.dumps({"lanes_enabled": False, "window_tokens": 262144}),
        encoding="utf-8")
    assert cli.main(["configure", "--ntfy", "off"]) == 0
    cfg = json.loads((cc_home / "config.json").read_text(encoding="utf-8"))
    assert "lanes_enabled" not in cfg
    assert cfg["window_tokens"] == 262144


def test_uninstall_save_drops_preexisting_lane_flag(fake_home):
    install.install(fake_home, window=262144, runner=FakeRun())
    p = fake_home / ".claude-continuity" / "config.json"
    cfg = json.loads(p.read_text(encoding="utf-8"))
    cfg["lanes_enabled"] = False
    p.write_text(json.dumps(cfg), encoding="utf-8")
    install.uninstall(fake_home)
    assert "lanes_enabled" not in _global_cfg(fake_home)
