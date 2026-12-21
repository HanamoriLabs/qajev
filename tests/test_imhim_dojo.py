"""The imhim adapter tells the dojo's four boxes apart. In the game they are one element (.tut-dialog, with the box's
title in #tut-dialog-title), and Esc does something else in each: it declines the first-day offer, keeps the keys in
HOW DO YOU FIGHT?, goes on with a paused training, and leaves for the title after graduation. So only the offer may
offer Esc as "go to the main menu". The adapter runs in Node with a stand-in page, as it runs in the game's page."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ADAPTER = Path(__file__).resolve().parent.parent / "qajev" / "bridges" / "web" / "adapters" / "imhim.js"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(not NODE, reason="needs node to run the adapter")

# The game's boxes, as its src/game/Tutorial.ts opens them: the title, then the buttons in their order.
OFFER = ("FIRST DAY?", ["TRAIN FIRST", "JUST FIGHT"])
LAYOUT = ("HOW DO YOU FIGHT?", ["WASD MOVE · ARROWS HIT", "ARROWS MOVE · WASD HIT"])
PAUSED = ("TRAINING PAUSED",
          ["KEEP TRAINING", "SKIP THIS LESSON", "CONTROLS", "MOVES", "START THE RUN", "BACK TO TITLE"])
GRADUATED = ("GRADUATED!", ["START THE RUN", "BACK TO TITLE"])

# A page with one dojo box up, over the game. QAJev's generic look (bridges/web/observe.js) hands the adapter the
# visible buttons as click actions and the whole page's text; the box's own text is its title, body and buttons.
PAGE = """
global.window = global;
const [title, buttons] = %s;
const el = (text) => ({ innerText: text, textContent: text, checkVisibility: () => true,
                        classList: { contains: () => false }, dataset: {} });
const page = { '.tut-dialog': el([title, 'The sensei speaks.', ...buttons].join(' ')) };
if (title !== null) page['#tut-dialog-title'] = el(title);
global.document = { querySelector: (sel) => page[sel] || null, querySelectorAll: () => [],
                    documentElement: { classList: { contains: () => false } }, body: null };
global.localStorage = { getItem: () => null };
global.location = { href: 'http://localhost/' };
require(%s);
const base = { texts: ['THE WHOLE PAGE'], actions: buttons.map((label, i) => (
  { id: 'dom:' + i + ':' + label, label, kind: 'click', x: 100, y: 100 + 40 * i })) };
console.log(JSON.stringify(window.__qajevAdapter.observe(base)));
"""


def _look(box):
    """What the adapter reports with `box` (its title, its buttons) on the screen."""
    assert NODE
    code = PAGE % (json.dumps(box), json.dumps(str(ADAPTER)))
    # Node writes UTF-8 (a button here holds a middle dot), whatever this machine's locale is.
    out = subprocess.run([NODE, "-e", code], capture_output=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _keys(look):
    return {a["key"]: a["label"] for a in look["actions"] if a["kind"] == "key"}


def _clicks(look):
    return [a["label"] for a in look["actions"] if a["kind"] == "click"]


def test_the_first_day_offer_keeps_its_name_and_offers_esc_as_the_way_to_the_menu():
    look = _look(OFFER)
    assert look["screen"] == "DOJO OFFER" and look["state"]["screen"] == "DOJO OFFER"  # the name suites wait on
    keys = _keys(look)
    assert set(keys) == {"Escape", "Enter"}
    assert "main menu" in keys["Escape"] and "Train first" in keys["Enter"]
    assert _clicks(look) == []  # its two buttons do what the two keys do: one way each reads clearer


def test_training_paused_is_not_the_offer_and_esc_is_not_offered_there():
    """Esc goes on with the training there. Offered as "go to the main menu", Jev pressed it 10 times and never left
    the dojo (I'M HIM! QA plan 72, 18 Dec 2026)."""
    look = _look(PAUSED)
    assert look["screen"] == "TRAINING PAUSED" and look["state"]["screen"] == "TRAINING PAUSED"
    assert _keys(look) == {}
    assert not [a for a in look["actions"] if "main menu" in a["label"]]
    assert _clicks(look) == PAUSED[1]  # every button of the box, BACK TO TITLE among them, and nothing else


@pytest.mark.parametrize("box", [LAYOUT, GRADUATED], ids=["the layout question", "graduation"])
def test_the_other_boxes_take_their_own_title_and_offer_only_their_own_buttons(box):
    look = _look(box)
    assert look["screen"] == box[0] and look["state"]["screen"] == box[0]
    assert _keys(look) == {}
    assert _clicks(look) == box[1]


@pytest.mark.parametrize("box", [OFFER, LAYOUT, PAUSED, GRADUATED], ids=["offer", "layout", "paused", "graduated"])
def test_a_dojo_box_is_read_from_the_box_and_not_from_the_page_under_it(box):
    look = _look(box)
    assert look["texts"][-1] == " ".join([box[0], "The sensei speaks.", *box[1]])


def test_a_box_with_no_title_is_not_taken_for_the_offer():
    look = _look((None, ["SOMETHING NEW"]))
    assert look["screen"] == "DOJO BOX"
    assert _keys(look) == {}
    assert _clicks(look) == ["SOMETHING NEW"]
