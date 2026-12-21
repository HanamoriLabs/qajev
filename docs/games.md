# Testing games

Besides websites, QAJev tests games: made with **Godot**, or web games shipped as **Electron** desktop apps (the
usual way to put a web game on Steam). The graphics engine (Metal, DirectX, Vulkan, WebGL) does not matter:
QAJev talks to the game itself, not to its pixels.

## How it works

For a web game in headless Chrome, QAJev activates the receiving tab before each mouse press, including
Jev's direct actions and scripted clicks. Chrome otherwise rejects pointer lock in a background document
even when focus emulation says it is focused. The game still needs a trusted input event and must acquire
real pointer lock; QAJev does not fake a successful lock or grant extra permissions. This does not enable
raw mouse movement where the platform does not support it. Headed Chrome keeps its existing focus policy.

Pointer lock belongs to the active document. A different tab taking the foreground can release it; tests
that require an uninterrupted lock should use their own Chrome rather than share it with other scenarios.

- **Jev reads text, never pixels.** A small **bridge** inside the game describes each screen as text plus labelled
  actions ("PLAY", "Settings", "Pause the game (Esc)"), and the game's own state (score, level, health...). Jev picks
  among those actions, just as on a web page.
- **QAJev starts its own copy** of the game with a **throwaway save folder** (or a kept test folder with
  `--game-profile`, [below](#a-save-kept-between-runs-electron)), so a player's real saves (and cloud saves) are
  never touched. Nothing is written into the game's project. For Godot, `user://` (saves, settings,
  logs) is moved there by giving the game its own `HOME`, and QAJev's boot script refuses to start the game when
  `user://` is anywhere else. A game that keeps files outside `user://` can read the folder from `QAJEV_USER_DIR`.
- **Input goes into the game only**, never to your real mouse or keyboard.
- **Verdicts come from the game's state**: which screen is up, what it says, state values (`game_over=false`,
  `kills=">= 20"`), frame rate, memory, and script or engine errors.
- **Never offered to Jev**: quit, exit to desktop, buy, delete or reset saves or progress, plus anything the game's
  adapter hides (for example online play). A suite can hide more labels (`hide: [...]`), or let an exact label
  through when the test needs it (`allow: [QUIT]`, see [Quitting on purpose](#quitting-on-purpose)).

## One check

```bash
# A Godot project folder (the one with project.godot)
qajev play path/to/my-godot-game \
  --goal "Start a new game, then pause it. Stop when the pause menu is open." \
  --expect-screen PAUSED

# Invisible and fastest (no window, no screenshot)
qajev play path/to/my-godot-game --headless --goal "..." --expect-text "Playing"

# An Electron game: the .app, or the Electron project folder
qajev play MyGame.app --adapter my-game.js --goal "Open the settings. Stop when they are open." --expect-screen SETTINGS
```

## A whole session: menus and real-time play

A **suite** plays one game session in steps, in order. Each step is either:

- a **goal** step: Jev works the menus, as above. It ends as soon as its `expect` holds; with `stop: end` Jev plays
  the goal to DONE or its budget first, and the checks judge only then (for "open OUTFITS and browse five", whose
  check comes true at the first click). Checks that already held before the goal's first action prove nothing about
  it: the step is unverified, never passed. Check a state the goal changes;
- a **play** step: the game is played in real time for a while. The adapter's **pilot** steers (usually the
  game's own bot or autopilot), and Jev makes every **decision** the game stops for (level-up cards, dialogue
  choices, which item to wear...). QAJev samples frames per second, frame time, memory and the game's state every
  half second; or
- an **idle** step (`idle: 90`): nobody touches the game for that many seconds, then the step's checks run. It
  needs no pilot, so it works on a release build, for example to leave the game running while something outside
  watches it (a `--game-arg=--log-net-log=...` network log). If the game crashes or closes meanwhile, the step
  stops with an S1 finding and the rest of the session is skipped. The step's time includes the idle, and the
  report says "idled 90 s, no input from QAJev". To prove something plays out by itself for a given time (a
  cutscene, a countdown), give it `before:` and `lasted:` (below);
- a **js** step (`js: "<expression>"`, Electron only): runs the expression in the game's page (a promise is
  awaited) and records its value as `js_result`, plus any page error in the next half second as `page_errors`. An
  error the script schedules (`setTimeout(() => { throw new Error('probe') }, 0)`) reaches the page uncaught, as a
  real one would, for proving an error reporter. Later steps then see that error: give them
  `expect: {no_errors: false}`; or
- a **pad** step (`pad: A`, or a press, stick or trigger as in a web suite's
  [`pad` hook](writing-tests.md), Electron only): works a virtual gamepad in the game's page, then runs the step's
  `expect`. The game's page loads before QAJev connects, so the pad appears at the first pad step, with a
  `gamepadconnected` event. A game that reads `navigator.getGamepads()` as it plays sees it, and so does a game that
  keeps the pad from that event. `qajev play` and `qajev plan` refuse a bad button or bound (exit 3); or
- a **crash_renderer** step (`crash_renderer: true`, Electron only): crashes the game's page renderer on purpose
  (CDP `Page.crash`) so the app's crash reporter writes and sends its report. It passes when the renderer is gone
  and the app runs on. After it, `idle` steps watch the app's process (there is no page left to read) and other
  steps are skipped.

Any step, and the suite itself, can say what it proves with `about:` ("the build's rules hold: no banned jutsu is
picked"). The report and the dashboard show it under the step's name, so a pass says what it means.

```yaml
# my-game.yaml;  run: qajev play path/to/my-game --suite my-game.yaml
name: my game
adapter: my-game            # a bundled adapter name, or a path to one
headless: false             # true: invisible, no screenshots
env: {MY_GAME_TEST_MODE: "1"}   # environment settings for the game (also --game-env KEY=VALUE)
steps:
  - name: the title gives way to the menu
    goal: Get past the splash screen. Stop when the main menu is visible.
    expect: {screen: MENU}
  - name: a player starts a run
    goal: Start a new game. Stop when you are playing.
    expect: {screen: GAME, state: {game_over: false}}
  - name: 90 seconds of play, Jev picks the upgrades
    play:
      seconds: 90
      decide: Pick the upgrade that best helps you survive.   # Jev's goal at each decision
    expect: {state: {kills: ">= 30"}, min_fps: 30, max_memory_growth_mb: 80}
  - name: the run pauses
    goal: Pause the game. Stop when the pause menu is open.
    expect: {screen: PAUSED}
  - name: playing on until the game ends (up to 5 minutes)
    play: {seconds: 300, until: {game_over: true}}
    expect: {min_fps: 30}
  - name: the game over screen stays put for a minute
    idle: 60
    expect: {screen: GAME OVER}
```

A play step **fails** on a **soft-lock** (the game stops advancing while nothing waits for the player), engine or
script errors, a frame rate whose slowest 10% is under `min_fps`, or memory growing more than
`max_memory_growth_mb`. A game that closes mid-play gets an S1 "game crashed or closed" finding. One still running that
stops answering QAJev is measured for 3 s: when its renderer is using most of a CPU core, the game froze (an endless
loop: S1 "game froze"); when it idles, the debugger link is the likely cause (S2 "game stopped answering"). The finding gives the number ("renderer
CPU 1.04 cores over 3 s") so a person can judge. Two known limits: a game frozen in a deadlock waits at about 0% CPU,
so it is filed S2; and a game busy at 80% of a core or more when the debugger link stalls could be filed S1. Either way the step is a harness stop: never a pass, even
when the frame rate and memory held until then. A game left paused
by the step before also stops the step as a harness problem, instead of "playing" a frozen screen. While a play step runs, [`qajev top`](jobs-and-top.md) shows the live numbers.

An overlay the game's pilot works through (a dialogue, a QTE, a mini game: the adapter's `state.overlay`) may hold
the game's clock without being a soft-lock, but not for good. Held over the step's `overlay_limit` (90 seconds unless
the step sets it), it is an S1 soft-lock "stuck on <screen>". A game whose mini games can honestly run longer sets the
limit on the play step, from 30 to 600 seconds. Any other value is refused when the suite loads (`qajev play` and
`qajev plan`), so no plan can turn the check off:

```yaml
  - name: the bot plays a long run (up to 30 minutes)
    play: {seconds: 1800, overlay_limit: 150}
```

`until` is what the step sets out to see: it ends the step early when the game's state matches (a key the state does
not have, such as `screen`, is read from the game's look), and the step gets a check "reached game_over = true".
Not met by the time cap, or the game over first, that check fails, with each key's last value in the detail. A soak
that only wants to stop early, and passes on the cap too, says so:

```yaml
  - name: playing on, up to 5 minutes or until the core falls
    play: {seconds: 300, until: {game_over: true}, until_optional: true}
    expect: {min_fps: 30}
```

A play step with no `decide` asks no model. At each decision the game's own bot picks, when its adapter offers one
(I'M HIM!: the bot's choice under the build's rules), and the step's reason counts those picks; a game with no bot
pick gets the first offer and an S3 "decision not made by a model". When the model does not make a decision it was
asked for (it answered DONE or BLOCKED, or picked something not on screen), the game's bot picks, or else the first
offer, and QAJev files an S3 "decision not made by" the model, by name (Jev, Clef). For a run that must be the
model's own route, set `strict_decisions: true` on the play step: the first such decision then fails the step there,
nothing clicked, with the screen and the model's answer in the reason.

### Where a step starts, and how long a state lasts

`before:` (any step but a relaunch) is the state the step must start from: `screen`, `text` and `state`, as in
`expect`. QAJev checks it before the step does anything. If it does not hold, the step fails at once ("at the
start: screen is ENDING (on PLAYING); the step did not run"). Without it, a cutscene that never opened passes the
same way as one that played out.

`lasted: {min: S, max: S}` (an `idle` step with `before:`) measures how long the `before:` state held once nobody
touched the game. QAJev looks at the game every half second. It records the last look that saw the state and the
first look that did not, so it knows when the state ended to within those two looks:

- both inside the window: the check passes ("ended between 31.0 and 31.5 s");
- both outside it: the check fails (a cutscene that closed after 0.1 s, or one still on screen at the max);
- one inside and one outside: the machine was too slow to tell (the looks were far apart). The step is harness,
  not the game's fail.

The `expect` checks after a `lasted:` idle are judged at once, with no grace period, so a state that comes true
only later does not pass. When the suite loads (`qajev play`, `qajev plan`), QAJev refuses (exit 3) a `lasted:`
without `before:` and `idle:`, a min above the max, and an idle that is not longer than the max.

```yaml
- name: the ending cutscene plays out by itself
  about: The ending cutscene starts, runs about 30 s with no input, and the game goes on.
  before: {screen: ENDING}
  idle: 45
  lasted: {min: 25, max: 40}
  expect: {screen: PLAYING}
```

### Looking at the screen (Clef)

With Clef as the decision model (it reads images; see [Configuration](configuration.md#keys)), a step can use the
game's screenshot:

- **Vision is on by default for games**: with Clef deciding and a window to look at (Electron, a mobile app, a Godot
  game run without `--headless`), Clef sees the game's screen with every decision (goal steps, and a play step's
  `decide`), not only the adapter's labels: card art, icons, a map. With Jev, or a headless Godot game, decisions use
  the labels only, without complaint. `vision: false` on a step or on the suite, or `--no-vision`, turns it off;
  `vision: true` or `--vision` asks for it and refuses to run without Clef and a window. Websites stay text-only
  unless asked (`qajev check --vision`).
- `looks` in a step's `expect` (or `--expect-looks "..."`, repeatable): statements judged by Clef from the screenshot
  at the end of the step, each passing at a probability of 0.5 or more.

```yaml
steps:
  - name: the level-up cards can be read
    play: {seconds: 60, decide: Pick the upgrade that best helps you survive.}
    vision: true
    expect: {min_fps: 30, looks: ["The health bar is visible in the top left and is not covered by a menu"]}
```

Asked for (`vision: true`, `--vision`, or `looks`), both need the game's window: QAJev refuses them with
`--headless` (MCP: `headless=false`), since a headless Godot game draws nothing to look at. They also refuse to start
without Clef.

### A goal step judged by later steps

Sometimes Jev's step has no end state of its own: Jev does what the scenario asks (talk, give the item, hire), and
the steps after it ask the game whether the scenario worked. Name those steps in `judged_by:`:

```yaml
steps:
  - name: jev gives
    about: Jev gives granny the cake
    goal: Give granny the cake. Stop when she has it.
    judged_by: [verdict]         # later steps whose result proves this one
  - name: verdict
    about: the scenario says it passed
    js: window.scenario.verdict === "pass"
```

The goal step passes only when Jev took at least one action and every named step passed; the report says "judged
by: verdict". Jev saying DONE without acting is never a pass (unverified). If a judge fails, is skipped or ends as
harness, the goal step is unverified, not failed: the judge's own result already counts what went wrong, and it
cannot tell Jev's part from the game's. The names must be later steps of the suite (never the step itself or an
earlier one), checked before anything runs; `--only` on the goal step brings its judges too.

### Running some steps only

A long session need not run whole to check one part of it. `--only STEP` (repeatable; MCP `only`) runs the named
steps, in the suite's order, in one fresh launch:

```yaml
steps:
  - name: verify helpers
    js: "window.__game !== undefined"
    setup: true                  # always runs, also with --only
  - name: boss 1
    play: {seconds: 120}
  - name: boss 2
    play: {seconds: 120}
    depends_on: [boss 1]         # --only "boss 2" runs boss 1 first
```

`qajev play GAME --suite session.yaml --only "boss 2"` runs `verify helpers`, `boss 1` and `boss 2`. A step with no
name is `step N`, its place in the whole suite. To run only what failed last time: `qajev rerun JOB --failed`
([CLI](cli.md#qajev-rerun)).

### A person's step: handoff

Some steps belong to a person alone: a GitHub device login, a sign-in to their own account. QAJev never signs in for
anyone, so the suite hands that step over and waits:

```yaml
  - name: GitHub sign-in on the box
    about: The box's setup waits for its owner to authorize GitHub, then goes on by itself.
    handoff:
      who: José                                 # the person who does it
      does: Authorize GitHub on the box with the code it shows
      until: {github_signed_in: true}           # the app's state once it is done, as a play step's until
      minutes: 10                               # how long to wait, 1 to 30 (default 10)
```

The step sends no input at all: no click, no key, no pilot. It sends a `handoff` event (the run's live page,
`qajev top` and `qa_job` show "waiting for José: ..."), then reads the state every 2 s until `until` holds. Done in
time: pass. Not done in time: **stuck**, never fail, because a person who did not come proves nothing about the
product. QAJev never reads, types or records a code or a password in this step. A handoff step cannot also have a
`goal`, `play`, `js`, `pad`, `idle`, `relaunch` or `open`: put those in a step of their own. It takes no `expect:`
either: `until` is its one check, and other checks go in the next step.

### Real keys on a cloud Mac: keys

Input pushed into an app through its bridge skips macOS, so it cannot prove a paste, a shortcut or focus. A `keys:`
step sends real macOS key presses and clicks instead:

```yaml
  - name: Paste a box name
    about: A name copied elsewhere pastes into the new box's name field with a real Cmd+V.
    keys:
      app: com.hanamorilabs.twinbox             # the app that gets the keys (its bundle id)
      clipboard: qa-paste-7f3                   # first, this text on the clipboard (optional)
      click: new-box.name                       # then a real click on this control (optional)
      press: [cmd+v]                            # keys and chords in order; {type: "text"} types text key by key
    expect:
      state: {new_box_name: qa-paste-7f3}
```

The keys come from one small helper, `qajev-keys`, that a QAJev Cloud per-run Mac builds and trusts for Accessibility.
The step runs only where that helper is found and trusted. Anywhere else, your own Mac too, it presses nothing and is
**harness**. Each part is a check: the app was in front, the clipboard held the text, the control was clicked, the
keys were pressed. The first one that fails ends the step, then the `expect` checks judge what the keys did. The
helper presses each key only while `app` is the frontmost app. A click needs the app to report `state.window`
{x, y, zoom}: the top-left of its drawing area in macOS screen points, and screen points per bridge point. The
control's x and y are its centre from that top-left.

Keys are names as in a `key` hook (letters, digits, punctuation, Enter, Tab, Space, Escape, Backspace, Delete, the
arrows), with Cmd, Ctrl, Alt or Shift (`cmd+k`, `shift+Tab`). `type:` types letters, digits, space and plain
punctuation, with Shift for capitals, on a US keyboard. The suite is refused when it loads if a key is a system
shortcut (quit, close, hide, minimize, hide the Dock, switch apps or Spaces, Spotlight, force quit), or if `app` is
one of Apple's own apps (any `com.apple.` id), a browser, a terminal or a password manager, in any case. When the
suite's `app:` command sits in a .app on the machine that loads it, a keys step may name only that app's bundle id.
A helper too old to know a command answers with its usage, and the step is harness. A keys step cannot also have a
`goal`, `play`, `js`, `pad`, `idle`, `relaunch` or `handoff`.

### A page the app opened: open_url

An app that sends its person to a web page (a Stripe checkout, a sign-in page, a help page) keeps the URL in its
state. An `open_url` step reads it there and checks that page in QAJev's own Chrome:

```yaml
  - name: The checkout is a test session for Twinbox Hobby
    about: The app opened a Stripe test checkout for the Hobby plan at $10.00 a month.
    open_url:
      from: new_box.upgrade.checkout_url           # the state field with the URL (a.b for a nested one)
      url_regex: ^https://checkout\.stripe\.com/c/pay/cs_test_   # nothing opens unless the URL matches
      says: the app opened a Stripe test checkout
      expect:                                      # as a suite scenario's expect
        text: ["Twinbox Hobby: 3,700 credits a month", "$10.00"]
      guard:                                       # as a suite's guard
        allow_requests: ["^https://api\.stripe\.com/v1/payment_pages/{last}/init$"]
      settle: 3
```

The first check is the URL itself: when the state has no URL, or it does not match `url_regex`, or its host is not
the one `url_regex` names, or it is not https or holds a user name or password, the step fails and nothing opens.
`url_regex` starts `^https://`, then the host written out (`\.` between its parts, no other regex) and a `/`. The
step's `guard` takes `allow_requests` only, and each pattern is one https address from `^` to `$`, its host written
out the same way, with `{last}` in it: payment and password fields stay disabled, and nothing else may post. Then QAJev runs the page as one scenario of `qajev run`, on
this machine, on desktop, with a throwaway profile and every rule a suite has: production is read-only, and a POST
goes only where `allow_requests` names it. `{last}` there is the URL path's last part, escaped, so the guard lets
through one session's own request and no other's. The page's checks join the step as "page: ...", and its report
sits in a new folder of the play run's `open-url/` for each step. A page check that could not judge (harness, stuck) makes the step
harness. The play run already holds this machine's browser slot, so the page check takes it from its parent run
instead of queueing behind it. An open_url step does nothing else and has no `expect:` of its own.

### Quitting on purpose

QUIT is hidden from Jev, because quitting ends the session. To test a normal quit (say, that the game sends its
session-end event), the suite allows the exact label and expects the game to close:

```yaml
allow: [QUIT]                # exact label, as the game shows it
steps:
  - name: quit from the main menu
    goal: Get past the intro screens and offers to the main menu, then choose QUIT. Stop when the game has closed.
    expect: {closed: true}
```

Without a suite: `qajev play GAME --goal "... choose QUIT ..." --allow QUIT --expect-closed`, or from MCP
`qa_play(..., allow=["QUIT"], expect_closed=true)`.

`closed: true` passes only when the game's process exits by itself with code 0; a crash, or a game still running
at the end of the step, does not pass. Steps after a quit are skipped, until a `relaunch` step (below).

### Saves: starting from one, and Continue (Godot)

Every launch gets its own empty throwaway save folder. Two suite keys work with saves inside it:

```yaml
seed: qa/fixtures/legacy-save    # copied into user:// before the first launch reads it
steps:
  - name: an old save still loads
    goal: Choose Continue. Stop when you are playing.
    expect: {screen: GAME}
  - name: the run is saved
    goal: Save from the pause menu. Stop when it says saved.
  - name: Continue after a restart
    relaunch: true               # quit the game and start it again on the same saves
    goal: Choose Continue. Stop when you are playing.
    expect: {screen: GAME}
```

`seed` is a folder inside the game's own `qa/` folder (anything else, symlinks leading out of it included, is
refused); its files are copied into `user://` once, on the first launch, after QAJev has checked that `user://` is
the throwaway folder. A `relaunch` step restarts the game on the same throwaway folder, then runs its own goal and
checks, if it has any; it also brings back a game an earlier step closed.

### A save kept between runs (Electron)

By default an Electron game gets a throwaway save folder, deleted when the run ends. To prove that a save survives
from one run to the next (a setting kept, a long plan run in parts), name a kept **test** profile:

```bash
qajev play games/mygame/desktop --game-profile plan-71          # ~/.qajev/game-profiles/plan-71, kept
qajev play games/mygame/desktop --game-profile plan-71 --reset-game-profile   # start that profile empty
```

In a suite, `game_profile: plan-71` (and `reset_game_profile: true`) does the same; `qa_play` takes `game_profile`
and `reset_game_profile`. A suite's own `--profile=` or `--user-data-dir=` switch in `args:` is used as the kept
folder too (for both switches), if it is allowed. A kept profile lives in one of two places only:

- `~/.qajev/game-profiles/<name>`: the name is lowercase letters, digits and `-`, up to 40;
- a folder inside the game's own repo that git ignores (`git check-ignore`), so a test save is never committed.

Anything else is refused before anything is created: a folder under `~/Library` or any Application Support folder
(where real saves live; Steam syncs them), a path with `..`, or a symlink anywhere on the path. QAJev also marks
each folder it keeps (a `.qajev-game-profile` file, written on first use) and refuses a folder that already holds
files without that mark: naming a git-ignored `node_modules/left-pad` never uses or empties it. Name an empty or new
folder. QAJev never deletes a kept profile (`--reset-game-profile` empties it, after the same checks, and keeps the
mark), and the report says which folder was used and that it was kept.

## Any native app with a bridge

A native app that is not a Godot or Electron game (a Rust app, a desktop client) can carry its own QAJev bridge
and be played the same way. The bridge speaks the Godot bridge's protocol: on `127.0.0.1:$QAJEV_BRIDGE_PORT` it
answers one JSON line per request, `{"op":"observe"}` with `screen`, `texts`, `actions` and `state` as in the adapter
below, `{"op":"act","click":[x,y]}` or `{"op":"act","key":"Escape"}`, `{"op":"shot","path":"/abs/x.png"}` and
`{"op":"quit"}`. It opens the port once its first frame is drawn. A suite's `app:` names how to start it:

```yaml
# run: qajev play path/to/the-app --suite app.yaml
app:
  command: ["target/debug/my-app", "--some-switch"]   # relative to the app's folder, or absolute
  env: {MY_APP_API: "http://127.0.0.1:8790"}          # e.g. a stand-in API on this machine
  home_env: MY_APP_HOME                               # QAJev sets it to a throwaway folder
  start_wait: 60                                      # seconds for the bridge to answer (1-600)
  bridge_key: true                                    # optional: a new key each launch (see below)
steps:
  - name: Home shows signed out
    about: With no token the app says so, and calls nothing.
    expect: {screen: home, text: ["Not signed in"], state: {boxes_loaded: false}}
```

- **A throwaway home.** The app starts with `HOME` (and the XDG folders) in a throwaway folder, and `home_env`, if
  given, names a folder inside it. The app never reads the person's real settings or tokens. A `relaunch` step keeps
  the folder, so a setting saved before it must still be there after it. It is deleted when the run ends.
- **A bridge key** (`bridge_key: true`). QAJev makes a new `QAJEV_BRIDGE_KEY` (64 hex characters) for each launch,
  gives it only to the app, and sends it as the first line on the bridge, before any request. A bridge that checks it
  closes on a wrong key, so no other process on the machine can drive the app. The key never appears in the report,
  the logs or the JSON.
- **A test token for the app** (`files:`). A narrow exception: it hands a seeded TEST account's token to the app
  under test, and never lets QAJev's browser sign in anywhere.

  ```yaml
  app:
    home_env: TWINBOX_DESKTOP_HOME
    test_domains: [twinbox.invalid]                   # the test accounts' email domains
    files:                                            # a path in home_env's folder: seed:FILE#KEY
      .twinbox/token@twinbox-staging.example: seed:fixtures/staging-test.json#token
  ```

  Each value comes only from a seed fixture that says `"test_account": true` and names its `account`, an email at
  one of `test_domains`. Any other fixture is refused when the suite loads (exit 3). A suite may only narrow the test
  domains: each must be a name reserved for testing (`.invalid`, `.test`, `.example`, `example.com`, `.net`,
  `.org`), or listed in `QAJEV_TEST_DOMAINS` (comma-separated) in `~/.qajev/.env`. Neither the shell, a project nor
  a run's `--env-file` can add one. The run's approved test plan
  must name app.files, or the run is refused. The file is written 0600 (its folders 0700) inside the throwaway home,
  never through a symbolic link, and a path that is absolute or holds `.` or `..` is refused. The report shows only
  the file and its fixture ("test token from staging-test.json"). The value is redacted from the report, the logs
  and the JSON. The home and the file go when the run ends, on a crash or a stop too, and a run killed outright has
  its home removed by the next run's reaper, even when another process has its pid by then. A web suite has no
  `app:`, so its pages never get one.
- **Errors.** A log line at `ERROR` or `FATAL`, and a Rust panic (`panicked at`), fail the step's `no_errors` check.
  A line that only mentions the word "error" does not.
- **What stays the Godot driver's:** Jev's choices among the app's actions, the guard's hidden labels (sign in, buy,
  quit...), state checks, `relaunch`, shots and `looks`.
- `app:` wins over the guess from the folder's name: a folder named `Something.app` with an `app:` suite is not
  taken for an Electron game. `adapter`, `seed`, `headless` and `game_profile` are for Godot and Electron games and
  are refused next to `app:`.

## Adapters

Games built from standard UI controls (Godot `Button`s and `Label`s, HTML buttons) work without an adapter: the
bridge finds them. An **adapter** is a small script that describes what a game draws itself, reads its state, and
optionally pilots it. Three real ones ship with QAJev as examples:

| Adapter | Game | Shows how to |
|---|---|---|
| `qajev/bridges/godot/adapters/suho.gd` | a Godot horde-survival game | describe a menu the game draws itself; level-up decisions; pilot with touch input |
| `qajev/bridges/godot/adapters/hypervolley.gd` | a Godot racket game | read match state; pilot with the game's own autopilot; hide online screens |
| `qajev/bridges/web/adapters/imhim.js` | an Electron brawler | screens from DOM overlays; keys; label settings options by their row, including rows scrolled out of view (the adapter scrolls to them); count short-lived aids across looks (captions, edge markers, menus read aloud) and report saved settings; in a dev build, open the dev menu and offer its options and buttons ("Boss: Fight"); hand every decision the game's bot waits on to Jev, or, with no `decide`, to the bot's own pick; report the game's own QA flags (`window.__qaState`) as state fields, so a step can wait on one (`until: {kaigun_beaten: true}`): strings up to 200 characters, numbers and booleans, at most 50, never over the adapter's own fields; name four boxes that are one element in the game by their own title |

Three lessons from these adapters:

- **Name an action for where it leads.** Jev picks by meaning: "Go to the main menu (press Enter)" gets chosen
  for a goal in the menus, while "Press Enter to start" next to the same goal reads as no way forward.
- **Give same-text buttons their context.** The generic look keeps only the first of identical labels, so a
  settings screen with several ON/OFF rows offers one "OFF". The I'M HIM! adapter turns them into
  "Vibration: OFF" and marks the selected one "(current)", which an `expect: {text: ...}` can check.
- **Offer a key only where it does what its label says.** One element in a game can be several boxes. I'M HIM!'s
  dojo opens its offer, its keys question, its pause and its graduation card as one element, and Esc leaves only
  two of them. Offered on all four as "go to the main menu", Esc went on with a paused training, and Jev pressed
  it 10 times. The adapter now names each box by its title and offers that key on the offer alone.

When the game opens on a title screen, logos or a first-launch offer, say so in the goal ("Get past the intro
screens and offers to the main menu, then open SETTINGS ..."). A goal that starts "From the main menu" can leave
Jev answering BLOCKED on a pop-up it was not told to expect.

### A Godot adapter

A GDScript `RefCounted` with:

```gdscript
func observe(main: Node, viewport_size: Vector2) -> Dictionary:
    return {
        "screen": "MENU",                        # what the checks compare
        "texts": ["Main menu"],                  # what Jev reads
        "actions": [                             # what Jev may do
            {"id": "play", "label": "PLAY", "kind": "click", "x": 640, "y": 360},
            {"id": "pause", "label": "Pause the game (Esc)", "kind": "key", "key": "Escape"},
        ],
        "state": {"score": 0, "game_over": false},   # values the checks read
        "decision": false,                       # true while the game waits for the player's choice
        "hide": ["PLAY ONLINE"],                 # labels Jev must never be offered
    }

# Optional, for real-time play: return {target, cursor, input: "mouse" | "touch"} to steer,
# or null when the pilot moved the player itself (then add pilot_off to hand the controls back).
func pilot(main: Node, delta: float):
    return null
```

`main` is the game's current scene. Coordinates are in the game's canvas; QAJev converts them.

### An Electron (web) adapter

A script that sets `window.__qajevAdapter` in the page:

```js
window.__qajevAdapter = {
  observe(base) {          // base: the visible buttons, text, fps and memory QAJev already found
    const g = window.game;
    return { screen: g.paused ? 'PAUSED' : 'GAME', state: { score: g.score },
             actions: [{ id: 'pause', label: 'Pause the game (Esc)', kind: 'key', key: 'Escape' }] };
  },
  pilot(on) { return false; },     // optional: start or stop the game's own bot; true if it has one
  act(action) { return { ok: false } },   // optional: actions of kind "adapter", carried out in the page
};
```

Electron apps get switches with `--game-arg` (or `args:` in a suite), e.g. `--game-arg=--query=autoplay=1`.

## Tips

- Give the game a **test hook** if you can: one function that returns the state as plain values (screen,
  health, score, open menus). Adapters then stay tiny, and checks read facts instead of guessing.
- A game's own **bot or autopilot** makes the best pilot: Jev is quick at decisions but is not built for twitch
  gameplay.
- Prefer **headless** for games that grab the mouse or pause when their window loses focus.
- Games that read the operating system's mouse position directly cannot be steered by injected input; use their
  touch or controller mode for piloted play.

## Not yet

Unreal and Unity bridges; mobile builds; a fallback that reads any window from its pixels.
