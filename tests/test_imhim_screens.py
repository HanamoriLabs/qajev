"""What the imhim adapter reports on each of the game's screens: its name, the keys a player uses there, the text it is
read from, and the run's state. A suite waits on these names and Jev picks from these keys, so they stay as they are
when the adapter's code moves. The adapter runs in Node on a stand-in page built from the game's own class names."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ADAPTER = HERE.parent / "qajev" / "bridges" / "web" / "adapters" / "imhim.js"
STAND_IN = HERE / "fixtures" / "web_adapters" / "stand_in_page.js"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(not NODE, reason="needs node to run the adapter")


def _el(cls, text="", kids=(), **more):
    return {"cls": cls, "text": text, "kids": list(kids), **more}


def _looks(*pages, buttons=(), setup=""):
    """The adapter's look at each page in turn, in one session. `setup` is JavaScript that runs before the first."""
    assert NODE
    code = f"""
      const {{ show }} = require({json.dumps(str(STAND_IN))});
      show([]);
      require({json.dumps(str(ADAPTER))});
      {setup}
      const base = {{ texts: ['THE WHOLE PAGE'], actions: {json.dumps(list(buttons))}.map((label, i) => (
        {{ id: 'dom:' + i + ':' + label, label, kind: 'click', x: 1, y: 1 }})) }};
      console.log(JSON.stringify({json.dumps(pages)}.map((page) => {{ show(page);
        return window.__qajevAdapter.observe(base); }})));
    """
    out = subprocess.run([NODE, "-e", code], capture_output=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _keys(look):
    return {a["key"]: a["label"] for a in look["actions"] if a["kind"] == "key"}


def _labels(look, kind):
    return [a["label"] for a in look["actions"] if a["kind"] == kind]


def _title(stage, **more):
    return _el("title-screen on", "I'M HIM!", data={"stage": stage} if stage else {}, **more)


HUD = _el("hud-root", "HUD", [_el("lvl-badge", "LV 3"), _el("kills", "12"), _el("timer", "1:05")])
MENU = _title("menu")
SPLASH = _el("", id="ui", kids=[_el("boot-splash", "HANAMORI LABS")])

# name: (the page, the screen's name, each key with a word of what it does, the text it is read from)
SCREENS = {
    "nothing yet": ([], "LOADING", {}, "THE WHOLE PAGE"),
    "studio logos": ([SPLASH], "LOGOS", {"Escape": "Skip"}, "HANAMORI LABS"),
    "ending": ([HUD, _el("ecine on", "THE END", tag="section")], "ENDING", {"Escape": "Skip"}, "THE END"),
    "game over": ([HUD, _el("overlay gameover on", "WASTED")], "GAME OVER", {}, "WASTED"),
    "level up": ([HUD, _el("levelup on", "PICK A CARD")], "LEVEL UP", {}, "PICK A CARD"),
    "qte": ([HUD, _el("qte on", "PRESS A")], "QTE",
            {"a": "left", "d": "right", "w": "up", "s": "down", "Space": "jump"}, "PRESS A"),
    "hero cv": ([HUD, _el("hero-cv on", "THE CV")], "HERO CV", {}, "THE CV"),
    "hero cv, stamped": ([HUD, _el("hero-cv on stamped", "THE CV")], "PLAYING", {
        "Escape": "Pause", "i": "bag", "c": "character", "t": "talents"}, "THE WHOLE PAGE"),
    "stall": ([HUD, _el("stall on", "SHELL GAME")], "STALL", {}, "SHELL GAME"),
    "stall verdict": ([HUD, _el("stall on verdict", "YOU LOST")], "STALL VERDICT", {"Enter": "Leave"}, "YOU LOST"),
    "settings": ([MENU, _el("settings-screen on", "SOUND")], "SETTINGS", {"Escape": "Close"}, "SOUND"),
    "controls": ([MENU, _el("controls-screen on", "MOVE")], "CONTROLS", {"Escape": "Close"}, "MOVE"),
    "bag, in a run": ([HUD, _el("inv on", "RING")], "BAG", {"Escape": "Close"}, "RING"),
    "bag, from the title": ([MENU, _el("inv on", "CHAPTER 2")], "CASE FILE", {"Escape": "Close"}, "CHAPTER 2"),
    "paused": ([HUD, _el("overlay paused on", "PAUSED")], "PAUSED", {"Escape": "Resume"}, "PAUSED"),
    "outfits": ([MENU, _el("outfits-screen on", "BOXERS")], "OUTFITS", {"Escape": "Close"}, "BOXERS"),
    "credits": ([MENU, _el("credits-screen on", "THANKS")], "CREDITS", {"Escape": "Close"}, "THANKS"),
    "title, press any key": ([_title("press")], "TITLE", {"Enter": "main menu"}, "I'M HIM!"),
    "title, quick start": ([_el("title-screen on quick", "I'M HIM!")], "TITLE", {"Enter": "main menu"}, "I'M HIM!"),
    "title menu": ([MENU], "TITLE MENU", {}, "I'M HIM!"),
    "difficulty": ([_title("difficulty")], "DIFFICULTY", {"Escape": "Back"}, "I'M HIM!"),
    "dev tools": ([MENU, _el("devmenu", "DEV")], "DEV TOOLS", {"Escape": "Close"}, "DEV"),
}


@pytest.mark.parametrize("name", SCREENS)
def test_each_screen_keeps_its_name_its_keys_and_its_own_text(name):
    page, screen, keys, text = SCREENS[name]
    [look] = _looks(page)
    assert look["screen"] == look["state"]["screen"] == screen
    got = _keys(look)
    assert list(got) == list(keys)  # these keys, in this order, and no other
    assert all(word in got[key] for key, word in keys.items()), got
    assert look["texts"][-1] == text
    assert look["decision"] is (screen == "LEVEL UP")  # the one screen here where the game waits for a pick


def test_a_screen_that_is_closed_or_hidden_is_not_the_screen():
    closed = [HUD, _el("settings-screen", "SOUND"), _el("inv on", "RING", hidden=True), _el("devmenu", hidden=True)]
    [look] = _looks(closed)
    assert look["screen"] == "PLAYING"
    assert look["texts"][0] == "Playing a run. LV 3 · 12 · 1:05"
    assert look["state"]["level_text"] == "LV 3" and look["state"]["timer"] == "1:05"


def test_the_topmost_screen_wins():
    dev, over, talk, bag = _el("devmenu"), _el("overlay gameover on"), _el("talk on"), _el("inv on")
    looks = _looks([HUD, bag, talk, over, dev], [HUD, bag, talk, over], [HUD, bag, talk], [HUD, bag])
    assert [look["screen"] for look in looks] == ["DEV TOOLS", "GAME OVER", "TALK", "BAG"]


def _talk(line, *inside, typing=False):
    box = _el("talk-box typing" if typing else "talk-box", kids=[_el("talk-sr", line), *inside])
    return [HUD, _el("talk on", kids=[box])]


def test_a_conversation_counts_its_lines_and_starts_again_with_the_next_one():
    looks = _looks(_talk("Hm.", typing=True), _talk("Hm."), _talk("You again."), [HUD], _talk("Order!"))
    assert [look["state"].get("talk_line") for look in looks] == [1, 1, 2, None, 1]
    assert [list(_keys(look)) for look in looks[:3]] == [["Enter", "Escape"]] * 3
    assert "finish this line" in _keys(looks[0])["Enter"] and "next line" in _keys(looks[1])["Enter"]
    assert "still typing" in looks[0]["texts"][0] and "still typing" not in looks[1]["texts"][0]


def test_a_reply_is_the_players_pick_and_the_box_has_one_way_out():
    [look] = _looks(_talk("Guilty?", _el("talk-choice", "NO")), buttons=["NO", "Close conversation"])
    assert look["decision"] is True and "pick one of the replies" in look["texts"][0]
    assert list(_keys(look)) == ["Escape"]
    assert _labels(look, "click") == ["NO"]  # its close button does what Esc does


def test_every_settings_row_is_offered_by_its_row_and_only_once():
    def row(name, top):
        radios = [_el("", opt, tag="button", top=top + 30 * i,
                      attrs={"role": "radio", "aria-checked": "true" if opt == "ON" else "false"})
                  for i, opt in enumerate(("ON", "OFF"))]
        return [_el("", name, id=name), _el("", kids=radios, attrs={"role": "radiogroup", "aria-labelledby": name})]

    page = [MENU, _el("settings-screen on", kids=[*row("Vibration", 100), *row("Assist", 2000)])]
    [look] = _looks(page, buttons=["ON", "OFF", "DONE"])
    rows = [a for a in look["actions"] if a["id"].startswith("set:")]
    assert [a["label"] for a in rows] == ["Vibration: ON (current)", "Vibration: OFF", "Assist: ON (current)",
                                          "Assist: OFF"]
    assert [a["kind"] for a in rows] == ["click", "click", "adapter", "adapter"]  # Assist is below the fold
    assert [a["label"] for a in look["actions"] if a["id"].startswith("dom:")] == ["DONE"]


def test_the_dev_menu_offers_its_own_items_and_not_the_page_under_it():
    section = _el("", tag="section", kids=[_el("", "Boss", tag="h2"), _el("", "Fight", tag="button"),
                                           _el("", "Upload a take", tag="button")])
    [look] = _looks([MENU, _el("devmenu", kids=[section])], buttons=["NEW GAME"])
    assert _labels(look, "adapter") == ["Boss: Fight"] and _labels(look, "click") == []


def test_sign_in_and_upload_buttons_are_never_offered():
    buttons = ["NEW GAME", "Connect Twitch", "Sign in", "Upload to the workshop", "PRESS ANY KEY"]
    menu, press = _looks([MENU], [_title("press")], buttons=buttons)
    assert _labels(menu, "click") == ["NEW GAME", "PRESS ANY KEY"]
    assert _labels(press, "click") == ["NEW GAME"]  # there the button does what Enter does


BOT = """window.__autoplay = { state: 'deciding', waitingFor: %s, decisionId: 7, options: [
  { index: 0, label: 'Iron Fist', detail: '+10%% damage' }, { index: 1, label: 'Skip' }] };"""


@pytest.mark.parametrize("waits,screen", [("levelup", "LEVEL UP"), ("dialogueChoice", "TALK CHOICE"),
                                          ("roster", "STALL ROSTER"), ("somethingNew", "SOMETHINGNEW")])
def test_a_decision_the_bot_waits_on_replaces_the_screen_and_its_actions(waits, screen):
    [look] = _looks([HUD], buttons=["PAUSE"], setup=BOT % json.dumps(waits))
    assert look["screen"] == look["state"]["screen"] == screen and look["decision"] is True
    assert [(a["op"], a["index"], a["label"]) for a in look["actions"]] == [
        ("decide", 0, "Iron Fist (+10% damage)"), ("decide", 1, "Skip")]
    assert look["own_pick"]["op"] == "decide_own"
    assert look["state"]["waiting_for"] == waits and look["state"]["autoplay"] == "deciding"


def test_a_dev_build_reports_the_runs_numbers_and_whether_its_clock_waits():
    game = """window.__game = { phase: 'play', time: 12.34, paused: false, player: { hp: 79.6, alive: true, kills: 4 },
      progression: { level: 3 }, enemies: { alive: [1, 2], boss: null }, streamCalm: () => calm };
      let calm = true; const later = window.__game;"""
    [look] = _looks([HUD], setup=game)
    state = look["state"]
    assert (state["hp"], state["alive"], state["kills"], state["level"], state["enemies"]) == (80, True, 4, 3, 2)
    assert state["run_time"] == 12.3 and state["tick"] == 1234 and state["boss"] is False
    assert "overlay" not in state and "settings_open" not in state
    [busy] = _looks([HUD], setup=game + "calm = false;")
    [paused] = _looks([HUD], setup=game + "calm = false; later.paused = true;")
    [title] = _looks([HUD], setup=game + "later.phase = 'title';")
    assert busy["state"]["overlay"] is True and title["state"]["overlay"] is True
    assert paused["state"]["settings_open"] is True and "overlay" not in paused["state"]


def test_a_game_that_throws_still_gives_a_look_and_the_watchdogs_blockers_are_problems():
    [look] = _looks([HUD], setup="""window.__game = { testing: { stages: () => { throw new Error('no stages'); } } };
      window.__watch = { blockers: Array.from({ length: 25 }, (_, i) => ({ kind: 'softlock', detail: 'd' + i, t: i,
        more: 1 })) };""")
    assert look["screen"] == "PLAYING" and "no stages" in look["state"]["state_error"] and "hp" not in look["state"]
    assert len(look["problems"]) == 20 and look["problems"][-1] == {"kind": "softlock", "detail": "d24", "t": 24}
