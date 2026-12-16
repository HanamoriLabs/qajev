"""A play step's overlay limit: how long an overlay may hold the game before QAJev calls it a soft-lock (17 Dec 2026).

While a play step runs, an overlay the game's pilot works through (a dialogue, a QTE, a mini game: the adapter's
`state.overlay`) may hold the game's clock without being a soft-lock. Held past the step's overlay limit, it is one:
an S1 "stuck on <screen>" (native.play_for). The limit is 90 s unless the play step sets its own:

    - name: the bot plays a long run (up to 30 min)
      play: {seconds: 1800, overlay_limit: 150}      # I'M HIM!'s own limit for a mini game

A step may set 30 to 600 s. Any other value is refused when the suite loads, so no plan can turn the check off.
"""

DEFAULT_S = 90.0
MIN_S = 30.0
MAX_S = 600.0


def limit_of(play):
    """A play step's overlay limit in seconds: its own `overlay_limit`, else the default. check() has refused a value
    out of bounds when the suite loaded."""
    value = play.get("overlay_limit") if isinstance(play, dict) else None
    return DEFAULT_S if value is None else float(value)


def check(steps):
    """Each play step's `overlay_limit`, checked when the suite loads. -> the steps; NativeError names the step and
    the bounds."""
    from .native import NativeError  # native imports this module for its default, so not at the top

    for i, step in enumerate(steps or []):
        play = step.get("play") if isinstance(step, dict) else None
        if not isinstance(play, dict) or "overlay_limit" not in play:
            continue
        value = play["overlay_limit"]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not MIN_S <= value <= MAX_S:
            name = step.get("name") or f"step {i + 1}"
            raise NativeError(f"step {name!r}: play: overlay_limit takes {MIN_S:.0f} to {MAX_S:.0f} seconds (how long "
                              f"an overlay may hold the game before QAJev calls it a soft-lock), not {value!r}")
    return steps
