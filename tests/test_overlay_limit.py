"""A play step's overlay limit (qajev/overlay_limit.py): how long an overlay may hold the game before QAJev calls it a
soft-lock. It is 90 s unless the step sets 30 to 600 s, and any other value is refused when the suite loads, so no
plan can turn the soft-lock check off."""

import json

import pytest

from qajev import cli, native


class _Ledger:
    def spent(self):
        return 0.0


class _NoGame:
    """run_session's own reads of a game are all guarded (errors, output captures, renderer_gone): with play_for
    stubbed, the session never touches the game."""


class _HeldByOverlay:
    """A game held by an overlay its pilot works through (a mini game): the clock stands still, look after look."""

    errors = []

    def call(self, **_):
        return {"ok": True, "pilot": True}

    def observe(self):
        return {"screen": "STALL", "fps": 60, "perf": {"frame_ms": 2.0, "memory_mb": 50.0}, "texts": [],
                "state": {"tick": 7, "overlay": True, "game_over": False}, "actions": []}

    def act(self, action):
        raise AssertionError(f"nothing to act on: {action}")

    def shot(self, _path):
        return None


def _stub_play_for(monkeypatch):
    """play_for swapped for a stub. -> the overlay limit each play step was given, in order."""
    given = []

    def play_for(game, *, name, overlay_limit, **_):
        given.append(overlay_limit)
        return {"name": name, "outcome": "pass", "checks": [], "findings": [], "screens": []}

    monkeypatch.setattr(native, "play_for", play_for)
    return given


def _play(name, **fields):
    return {"name": name, "about": "x", "play": {"seconds": 60, **fields}}


def test_a_play_step_holds_overlays_for_90_s_unless_it_sets_its_own(monkeypatch, tmp_path):
    given = _stub_play_for(monkeypatch)
    steps = [_play("the default"), _play("a long mini game", overlay_limit=150), _play("the floor", overlay_limit=30),
             _play("the ceiling", overlay_limit=600)]
    results = native.run_session(_NoGame(), steps, ledger=_Ledger(), run_dir=tmp_path, shots=False)
    assert [r["outcome"] for r in results] == ["pass"] * 4
    assert given == [90.0, 150.0, 30.0, 600.0]


@pytest.mark.parametrize("value", [29.9, 0, -150, 600.5, 601, 3600, True, "150", None, float("nan"), float("inf")])
def test_the_suite_check_refuses_an_overlay_limit_out_of_bounds(value):
    with pytest.raises(native.NativeError, match=r"^step 'long run': play: overlay_limit takes 30 to 600 seconds"):
        native.check_overlay_limit([_play("long run", overlay_limit=value)])


def test_the_suite_check_names_a_step_with_no_name_by_its_place():
    with pytest.raises(native.NativeError, match=r"^step 'step 2': play: overlay_limit takes 30 to 600 seconds"):
        native.check_overlay_limit([_play("first"), {"play": {"seconds": 60, "overlay_limit": 10}}])


def test_a_session_refuses_an_out_of_bounds_limit_before_any_step_runs(monkeypatch, tmp_path):
    given = _stub_play_for(monkeypatch)
    steps = [_play("first"), _play("hangs hidden", overlay_limit=3600)]
    with pytest.raises(native.NativeError, match=r"overlay_limit takes 30 to 600 seconds \(.+\), not 3600$"):
        native.run_session(_NoGame(), steps, ledger=_Ledger(), run_dir=tmp_path, shots=False)
    assert given == []  # not even the first step ran


def test_qajev_play_and_plan_refuse_the_suite_when_it_loads(tmp_path, capsys):
    suite = tmp_path / "s.yaml"
    suite.write_text("about: x\nsteps:\n  - name: long run\n    about: x\n    play: {seconds: 60, overlay_limit: 20}\n")
    env = tmp_path / ".env"
    env.write_text("")
    assert cli.main(["play", str(tmp_path), "--suite", str(suite), "--json", "--env-file", str(env)]) == cli.EXIT_CONFIG
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert "step 'long run': play: overlay_limit takes 30 to 600 seconds" in out["error"]
    assert cli.main(["plan", str(suite), "--json"]) == cli.EXIT_CONFIG
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert "step 'long run': play: overlay_limit takes 30 to 600 seconds" in out["error"] and "not 20" in out["error"]


def test_qajev_plan_takes_a_limit_within_the_bounds(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("QAJEV_REQUIRE_PLAN", raising=False)
    suite = tmp_path / "s.yaml"
    suite.write_text("about: x\nsteps:\n  - name: long run\n    about: x\n"
                     "    play: {seconds: 60, overlay_limit: 150}\n")
    assert cli.main(["plan", str(suite), "--json"]) == 0
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert [it["name"] for it in out["plan"]] == ["long run"]


def test_an_overlay_held_past_the_limit_is_a_soft_lock_and_one_within_it_plays_on():
    held = native.play_for(_HeldByOverlay(), name="pet battle", seconds=30, sample=0.01, shots=False,
                           overlay_limit=0.05)
    assert held["stop"] == "stale" and [f["kind"] for f in held["findings"]] == ["soft-lock"]
    assert held["findings"][0]["detail"].startswith("stuck on STALL for 0s")
    within = native.play_for(_HeldByOverlay(), name="pet battle", seconds=0.3, sample=0.01, shots=False,
                             overlay_limit=5)
    assert within["stop"] == "played" and not any(f["kind"] == "soft-lock" for f in within["findings"])
