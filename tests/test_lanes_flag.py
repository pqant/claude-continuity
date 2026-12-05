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

from cc_continuity import config, doctor, paths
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
