// QAJev adapter for I'M HIM! (its Electron desktop build). Which screen is up
// (from the game's own DOM overlays), the keys a player uses there, and the run's state: from the HUD in any
// build, and from window.__game plus the dev watchdog (window.__watch) in a dev-mode build. Read-only, except that
// speechSynthesis.speak is wrapped to count what the game reads aloud (it still speaks).
// Selectors and state paths: the game's src/ui/*.ts and src/game/Game.ts (surveyed 2026-09-30, main ec1d349+).
// SETTINGS › ACCESSIBILITY (a11y-plus, 42e6697): what is switched on, and what the transient aids showed since the
// session started. Captions (src/ui/captions.ts) and edge markers last a few seconds, so they are counted across
// looks; spoken menus (src/ui/narration.ts) are counted by wrapping speechSynthesis.speak, which still speaks.
const A11Y_CLASSES = ['high-contrast', 'font-readable', 'font-dyslexic', 'cue-shapes', 'reduce-motion', 'text-large',
  'text-xl'];
const A11Y_SETTINGS = ['assist', 'gameSpeed', 'qteTime', 'highContrast', 'captions', 'font', 'narration', 'textSize',
  'colourVision', 'reducedMotion'];
function a11y(g) {
  const acc = window.__qajevA11y || (window.__qajevA11y = {
    captionsSeen: 0, captionsLast: [], shown: new Set(), edgesSeen: 0, edgeLast: '', edgeText: ['', ''],
    spoken: 0, spokenLast: [], wrapped: false,
  });
  const clean = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  // a caption line counts once when it appears (the stack is redrawn as lines fade, so not by element)
  const now = new Set([...document.querySelectorAll('.captions .cap-line')].map((e) => clean(e.innerText)).filter(Boolean));
  for (const t of now) {
    if (acc.shown.has(t)) continue;
    acc.captionsSeen += 1;
    acc.captionsLast = [...acc.captionsLast, t].slice(-3);
  }
  acc.shown = now;
  ['left', 'right'].forEach((side, i) => {
    const e = document.querySelector('.cap-edge.' + side);
    const t = e && e.classList.contains('on') ? clean(e.textContent) : '';
    if (t && t !== acc.edgeText[i]) { acc.edgesSeen += 1; acc.edgeLast = t; }
    acc.edgeText[i] = t;
  });
  const synth = window.speechSynthesis;
  if (synth && !acc.wrapped) {
    const speak = synth.speak.bind(synth);
    synth.speak = (u) => {
      acc.spoken += 1;
      acc.spokenLast = [...acc.spokenLast, clean(u && u.text)].slice(-3);
      return speak(u);
    };
    acc.wrapped = true;
  }
  // Only what happened: every state line is also text Jev reads, and a long screen tipped it into DONE before.
  const out = {};
  if (acc.captionsSeen) Object.assign(out, { captions_seen: acc.captionsSeen, captions_last: acc.captionsLast });
  if (acc.edgesSeen) Object.assign(out, { edges_seen: acc.edgesSeen, edge_last: acc.edgeLast });
  if (acc.spoken) Object.assign(out, { spoken_count: acc.spoken, spoken_last: acc.spokenLast });
  const classes = A11Y_CLASSES.filter((c) => document.documentElement.classList.contains(c));
  if (classes.length) out.a11y_classes = classes;
  try { // the game's saved settings (src/core/Settings.ts SETTINGS_KEY), any build
    const s = JSON.parse(localStorage.getItem('shinobi.settings.v1') || '{}');
    for (const k of A11Y_SETTINGS) if (k in s) out['setting_' + k] = s[k];
  } catch (err) { out.settings_error = String(err); }
  if (g && g.engine) { // dev build: what the engine applies
    if (g.engine.post && typeof g.engine.post.contrast === 'number') out.contrast = g.engine.post.contrast;
    if (typeof g.engine.speedScale === 'number') out.speed = g.engine.speedScale;
  }
  return out;
}

// The dev menu (dev builds only): each section's <select> options as "<section>: <option>" (current one marked) and
// its buttons as "<section>: <button>", e.g. "Boss: Fight", "Enemies: Kunai thrower", "Enemies: Spawn ahead".
function devMenuItems() {
  const clean = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const out = [];
  for (const sec of document.querySelectorAll('.devmenu section')) {
    const h = sec.querySelector('h2');
    const title = h ? clean(h.textContent) : '';
    for (const s of sec.querySelectorAll('select')) {
      for (const o of s.options) {
        const k = (title ? title + ': ' : '') + clean(o.textContent);
        out.push({ kind: 'select', el: s, value: o.value, key: k, label: k + (s.value === o.value ? ' (current)' : '') });
      }
    }
    for (const b of sec.querySelectorAll('button')) {
      const k = (title ? title + ': ' : '') + clean(b.textContent);
      if (clean(b.textContent)) out.push({ kind: 'button', el: b, key: k, label: k });
    }
  }
  return out;
}

// Every option of every radio row in the open settings tab, scrolled into view or not (a hidden tab's rows are not
// visible at all): its row name, its own text, and the label Jev reads ("Vibration: OFF (current)").
function settingsOptions() {
  const clean = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const out = [];
  for (const b of document.querySelectorAll('.settings-screen.on [role="radio"]')) {
    if (!(b.checkVisibility && b.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }))) continue;
    const group = b.closest('[role="radiogroup"]');
    const name = group && document.getElementById(group.getAttribute('aria-labelledby') || '');
    const row = name ? clean(name.innerText || name.textContent) : '';
    const opt = clean(b.innerText || b.textContent);
    const key = (row ? row + ': ' : '') + opt;
    out.push({ el: b, row, opt, key, label: key + (b.getAttribute('aria-checked') === 'true' ? ' (current)' : '') });
  }
  return out;
}

// Which line of the open conversation is on show: counted as its whole text (.talk-sr) changes, from 1 when a talk
// opens. A line repeated word for word counts once; that only makes the number lower, never wrong about progress.
function noteTalkLine(line) {
  const t = window.__qajevTalk || (window.__qajevTalk = { last: null, n: 0 });
  if (line !== t.last) { t.last = line; t.n += 1; }
  return t.n;
}

// The game's own QA flags (window.__qaState, SideGame1 7 Oct) as state fields, so a step can wait on them:
// `until: {state: {kaigun_beaten: true}}`. Plain values only (a string up to 200 characters, a finite number, a
// boolean), at most 50 of them, and never one of the adapter's own fields, even when this look did not set it.
const QA_STATE_MAX_KEYS = 50, QA_STATE_MAX_CHARS = 200;
const OWN_FIELDS = new Set([
  'screen', 'talk_line', 'bag_tab', 'settings_tab', 'level_text', 'kills_text', 'timer', 'toast', 'phase', 'paused',
  'training', 'run_time', 'hp', 'alive', 'kills', 'level', 'stage', 'stage_mode', 'stage_name', 'enemies', 'boss',
  'physics_failed', 'game_over', 'state_error', 'autoplay', 'waiting_for', 'tick', 'settings_open', 'overlay',
  'captions_seen', 'captions_last', 'edges_seen', 'edge_last', 'spoken_count', 'spoken_last', 'a11y_classes',
  'settings_error', 'contrast', 'speed',
]);
function qaState(state) {
  const src = window.__qaState, out = {};
  if (!src || typeof src !== 'object') return out;
  let kept = 0;
  for (const k of Object.keys(src)) {
    if (kept >= QA_STATE_MAX_KEYS) break;
    if (OWN_FIELDS.has(k) || k.startsWith('setting_') || k in state) continue;
    const v = src[k];
    const plain = typeof v === 'boolean' || (typeof v === 'number' && Number.isFinite(v)) ||
      (typeof v === 'string' && v.length <= QA_STATE_MAX_CHARS);
    if (plain) { out[k] = v; kept += 1; }
  }
  return out;
}

// What is on show (opacity counts), an element's own text on one line, and a key as an action. This script runs in the
// page's global scope, so a function here is a window property too: none may take the name of one the page has.
function isOnShow(sel) {
  const e = document.querySelector(sel);
  return !!(e && e.checkVisibility && e.checkVisibility({ checkOpacity: true }));
}
function textAt(sel) {
  const e = document.querySelector(sel);
  return e ? String(e.innerText || '').replace(/\s+/g, ' ').trim() : '';
}
function keyAction(id, label, key) { return { id, label, kind: 'key', key }; }

// A screen's look, from the functions below: `screen` (its name) and `keys` (what a player presses there). When it
// has them: `decision` (the game waits for the player's pick), `twin` (the screen's own buttons that do what one of
// its keys does: one way each reads clearer to Jev), `root` (where its text is, when its name does not say), and
// `talkLine` and `talkHint` (where a conversation is).
function escLook(screen, id, label) { return { screen, keys: [keyAction(id, label, 'Escape')] }; }

// The dojo's four boxes are one element in the game (.tut-dialog, src/ui/TutorialPanel.ts dialog()), and Esc does
// something else in each (src/game/Tutorial.ts): it declines the first-day offer, keeps the keys as they are in HOW
// DO YOU FIGHT?, goes on with a TRAINING PAUSED training, and leaves for the title after GRADUATED!. So each box is
// named by its own title, and Esc is offered only on the offer: the other boxes' own buttons are their ways on and
// out. Before, every box read as DOJO OFFER with Esc as "go to the main menu", and in TRAINING PAUSED Jev pressed it
// 10 times and never left (I'M HIM! QA plan 72, 18 Dec 2026).
function dojoLook() {
  const root = '.tut-dialog'; // read from the box itself, under whichever name its title gives it
  const box = textAt('#tut-dialog-title').toUpperCase();
  if (box !== 'FIRST DAY?') return { screen: box || 'DOJO BOX', keys: [], root };
  // The game's JUST FIGHT and Esc both decline and go back to the title menu (Tutorial.offer on 9cf3bea); "Just
  // fight" read to Jev as starting a run, so a goal in the menu stopped here.
  return { screen: 'DOJO OFFER', // the name suites wait on
    root, twin: /^(just fight|train first)$/i,
    keys: [keyAction('just_fight', 'No thanks: go to the main menu (skip the dojo)', 'Escape'),
      keyAction('train_first', 'Train first (the dojo)', 'Enter')] };
}

function qteLook() {
  const moves = [['a', 'left attack (A)'], ['d', 'right attack (D)'], ['w', 'up attack (W)'], ['s', 'down attack (S)'],
    ['Space', 'jump (Space)']];
  return { screen: 'QTE', keys: moves.map(([k, l]) => keyAction('qte_' + k, 'QTE: ' + l, k)) };
}

function stallLook() {
  if (!isOnShow('.stall.on.verdict')) return { screen: 'STALL', keys: [] };
  return { screen: 'STALL VERDICT', keys: [keyAction('close_stall', 'Leave the stall', 'Enter')] };
}

// Where the conversation is, and that it ends by itself: pressing Continue many times read to a decision
// model as going nowhere (BLOCKED after 3-4 presses in the Hearing; a talk after a death read as a dead end).
// Tested on the real models, 2 Oct: Clef 0.55 -> 0.93 on the after-death talk, Jev no longer stuck there.
// Enter on a line still typing only finishes it (src/ui/DialogueScreen.ts next()), so the label says so.
function talkLook() {
  const typing = isOnShow('.talk.on .talk-box.typing');
  const talkLine = noteTalkLine(textAt('.talk.on .talk-sr'));
  const close = keyAction('talk_close', 'Close the conversation (Esc)', 'Escape');
  const twin = /^close conversation$/i; // the talk box's ✕ (its aria-label) does what talk_close does
  if (isOnShow('.talk.on .talk-choice')) {
    return { screen: 'TALK', keys: [close], twin, decision: true, talkLine,
      talkHint: `Conversation, line ${talkLine}: pick one of the replies.` };
  }
  const next = typing ? 'Continue: finish this line (Enter)' : 'Continue: the next line (Enter)';
  return { screen: 'TALK', keys: [keyAction('talk_next', next, 'Enter'), close], twin, talkLine,
    talkHint: `Conversation, line ${talkLine}: Continue shows the next line; it closes by itself after the last one.`
      + (typing ? ' This line is still typing: Continue shows all of it.' : '') };
}

function titleLook(titleEl) {
  const stage = titleEl.dataset.stage || (titleEl.classList.contains('quick') ? 'quick' : '');
  const names = { press: 'TITLE', menu: 'TITLE MENU', difficulty: 'DIFFICULTY', quick: 'TITLE' };
  const look = { screen: names[stage] || 'TITLE', keys: [] };
  if (stage === 'press' || stage === 'quick') {
    // Named for where it leads: "Press Enter to start" next to a goal that began "From the main menu" read to Jev
    // as no way forward (BLOCKED 0.65 on 9cf3bea).
    look.keys.push(keyAction('press_start', 'Go to the main menu (press Enter)', 'Enter'));
    look.twin = /^press any (key|button)$/i; // the title's own PRESS ANY KEY button does what press_start does
  }
  if (stage === 'difficulty') look.keys.push(keyAction('back', 'Back to the title menu', 'Escape'));
  return look;
}

function playingLook(hasDevMenu) {
  const keys = [keyAction('pause', 'Pause the game', 'Escape'), keyAction('bag', 'Open the bag (I)', 'i'),
    keyAction('character', 'Open the character sheet (C)', 'c'), keyAction('talents', 'Open the talents (T)', 't')];
  if (hasDevMenu) keys.push(keyAction('dev_menu', 'Open the dev menu (`): spawn foes, fight a boss', 'Backquote'));
  return { screen: 'PLAYING', keys };
}

// The screens that open over the title or a run, topmost first: the first one on show is the screen. Each is its
// element and its look, which is told whether the title is on underneath.
const OVERLAY_LOOKS = [
  ['#ui > .boot-splash:not(.out)', () => escLook('LOGOS', 'skip_logos', 'Skip the studio logos')],
  ['section.ecine.on', () => escLook('ENDING', 'skip_ending', 'Skip the ending cutscene')],
  ['.tut-dialog', dojoLook],
  ['.overlay.gameover.on', () => ({ screen: 'GAME OVER', keys: [] })],
  ['.levelup.on', () => ({ screen: 'LEVEL UP', keys: [], decision: true })], // the game waits for the card pick
  ['.qte.on', qteLook],
  ['.hero-cv.on:not(.stamped)', () => ({ screen: 'HERO CV', keys: [] })],
  ['.stall.on', stallLook],
  ['.talk.on', talkLook],
  // "Esc when done" (its own hint); also its DONE button
  ['.settings-screen.on', () => escLook('SETTINGS', 'close_settings', 'Close the settings (Esc)')],
  ['.controls-screen.on', () => escLook('CONTROLS', 'close_controls', 'Close the controls (Esc)')],
  // its open tab is state.bag_tab
  ['.inv.on', (titleOn) => escLook(titleOn ? 'CASE FILE' : 'BAG', 'close_bag', 'Close this screen')],
  ['.overlay.paused.on', () => escLook('PAUSED', 'resume', 'Resume the game (Esc)')],
  // Opened from the title, which stays .on underneath (inert): without this row it read as TITLE MENU, and a step
  // that "closed" it passed on a screen check while it was still open (I'M HIM! QA, 2 Oct, cb9661c).
  ['.outfits-screen.on', () => escLook('OUTFITS', 'close_outfits', 'Close the outfits screen (Esc)')],
  ['.credits-screen.on', () => escLook('CREDITS', 'close_credits', 'Close the credits (Esc)')],
];

function currentLook(g) {
  const devMenu = document.querySelector('.devmenu');
  if (devMenu && !devMenu.hidden) { // dev build: DEV TOOLS over the title or a run (src/dev/devMenu.ts)
    return escLook('DEV TOOLS', 'close_dev_menu', 'Close the dev menu (Esc)');
  }
  const titleEl = document.querySelector('.title-screen');
  const titleOn = !!(titleEl && titleEl.classList.contains('on'));
  const overlay = OVERLAY_LOOKS.find(([sel]) => isOnShow(sel));
  if (overlay) return overlay[1](titleOn);
  if (titleOn) return titleLook(titleEl);
  if (isOnShow('.hud-root')) return playingLook(!!(g && devMenu));
  return { screen: 'LOADING', keys: [] };
}

// SETTINGS: every ON/OFF row has buttons with the same text, and the generic look keeps only the first of each
// label, so "OFF" for Vibration was not offered at all. Each option becomes "<row>: <option>" here.
// Rows below the fold of the tab's scrolling list are offered too (Assist mode, Game speed... on
// ACCESSIBILITY): Jev picks them like any option, and act() scrolls one into view and clicks it in the page.
function settingsAction(o, i) {
  const r = o.el.getBoundingClientRect();
  const x = r.x + r.width / 2, y = r.y + r.height / 2;
  const onScreen = r.width > 2 && r.height > 2 && r.top >= 0 && r.bottom <= innerHeight
    && o.el.contains(document.elementFromPoint(x, y));
  const id = 'set:' + i + ':' + o.label.slice(0, 40), label = o.label.slice(0, 120);
  return onScreen ? { id, label, kind: 'click', x, y } : { id, label, kind: 'adapter', op: 'set_option', match: o.key };
}

function devMenuAction(it, i) {
  return { id: 'dev:' + i + ':' + it.key.slice(0, 40), label: it.label.slice(0, 120), kind: 'adapter', op: 'dev_item',
    match: it.key };
}

// Controls a QA run must not use: Twitch sign-in, and anything that uploads.
const DENIED_LABEL = /\b(connect|disconnect|twitch|workshop|upload|log ?in|sign ?in)\b/i;

// What can be done on this screen: its keys, its options, then the page's own buttons that neither repeats.
function lookActions(look, pageActions) {
  const allowed = (a) => !DENIED_LABEL.test(a.label);
  if (look.screen === 'DEV TOOLS') return [...look.keys, ...devMenuItems().map(devMenuAction)].filter(allowed);
  const rows = look.screen === 'SETTINGS' ? settingsOptions() : [];
  const offered = new Set(rows.map((o) => o.opt));
  return [...look.keys, ...rows.map(settingsAction), ...pageActions.filter((a) => allowed(a)
    && !(look.twin && look.twin.test(a.label)) && !offered.has(a.label))];
}

// The game's bot (dev build, ?autoplay) waits on every decision a player makes (level-up cards, dialogue
// choices, the bag, talents, stalls, the game-over card...) and lists its options: those are Jev's to pick.
const BOT_SCREENS = { levelup: 'LEVEL UP', dialogueChoice: 'TALK CHOICE', hire: 'HIRE', gameover: 'GAME OVER',
  bag: 'BAG', talents: 'TALENTS', stall: 'STALL', roster: 'STALL ROSTER' };
function botDecision(ap) {
  const id = 'decide:' + ap.decisionId + ':';
  return {
    screen: BOT_SCREENS[ap.waitingFor] || String(ap.waitingFor).toUpperCase(),
    actions: ap.options.map((o) => ({ id: id + o.index, kind: 'adapter', op: 'decide', index: o.index,
      label: (o.label + (o.detail ? ' (' + o.detail + ')' : '')).slice(0, 160) })),
    // The bot's own pick, by the build's rules: QAJev takes it when a play step asks no model (not one of Jev's).
    ownPick: { id: id + 'own', kind: 'adapter', op: 'decide_own', label: "the bot's own pick" },
  };
}

function hudTexts() { return { level: textAt('.lvl-badge'), kills: textAt('.kills'), timer: textAt('.timer') }; }

// What the page itself shows, in any build.
function pageState(screen, look, hud) {
  const state = { screen };
  if (look.talkLine) state.talk_line = look.talkLine;
  const tab = document.querySelector('.inv.on [id^="inv-tab-"].on, .inv.on [id^="inv-tab-"][aria-selected="true"]');
  if (tab) state.bag_tab = tab.id.replace('inv-tab-', '');
  const setTab = document.querySelector('.settings-screen.on [id^="set-tab-"][aria-selected="true"]');
  if (setTab) state.settings_tab = setTab.id.replace('set-tab-', '');
  if (hud.level) state.level_text = hud.level;
  if (hud.kills) state.kills_text = hud.kills;
  if (hud.timer) state.timer = hud.timer;
  const toast = textAt('.hud-root .toast.on');
  if (toast) state.toast = toast;
  return state;
}

// The run's own numbers, in a dev-mode build.
function runNumbers(g) {
  if (!g) return {};
  try {
    const st = g.testing && g.testing.stages ? g.testing.stages() : null;
    return {
      phase: g.phase, paused: !!g.paused, training: !!g.training, run_time: Math.round((g.time || 0) * 10) / 10,
      hp: g.player ? Math.round(g.player.hp) : null, alive: g.player ? !!g.player.alive : null,
      kills: g.player ? g.player.kills : null,
      level: g.progression ? g.progression.level : null,
      stage: st ? st.stage : null, stage_mode: st ? st.mode : null, stage_name: st && st.info ? st.info.name : null,
      enemies: g.enemies && g.enemies.alive ? g.enemies.alive.length : null,
      boss: !!(g.enemies && g.enemies.boss), physics_failed: !!(g.physics && g.physics.failed),
      game_over: g.phase === 'dead',
    };
  } catch (err) { return { state_error: String(err) }; }
}

// Whether the run goes on: the bot, the game's clock, and what the clock may be waiting for.
function clockState(g, ap) {
  const out = {};
  if (ap) out.autoplay = ap.state;
  if (ap && ap.waitingFor) out.waiting_for = ap.waitingFor;
  // The game's clock is its tick: a soft-lock is a clock that stops while nothing waits for the player.
  if (g && typeof g.time === 'number') out.tick = Math.round(g.time * 100);
  if (g && g.paused) out.settings_open = true; // the pause menu: waits for the player
  else if (g && !(g.streamCalm ? g.streamCalm() : true)) out.overlay = true; // a talk, QTE, stall, cutscene...
  else if (g && g.phase === 'title') out.overlay = true; // the clock waits while the bot starts a run
  return out;
}

// The dev watchdog's blockers (page errors, its own soft-lock and overlay timers), as the game's own findings.
function watchProblems() {
  const w = window.__watch;
  return w && w.blockers ? w.blockers.slice(-20).map((b) => ({ kind: b.kind, detail: b.detail, t: b.t })) : [];
}

// What the player reads: the open screen's own text, not the menu underneath it.
const SCREEN_ROOTS = {
  'LOGOS': '#ui > .boot-splash', 'ENDING': 'section.ecine.on',
  'GAME OVER': '.overlay.gameover.on', 'LEVEL UP': '.levelup.on', 'QTE': '.qte.on', 'HERO CV': '.hero-cv.on',
  'STALL': '.stall.on', 'STALL VERDICT': '.stall.on', 'TALK': '.talk.on', 'SETTINGS': '.settings-screen.on',
  'CONTROLS': '.controls-screen.on', 'BAG': '.inv.on', 'CASE FILE': '.inv.on', 'PAUSED': '.overlay.paused.on',
  'OUTFITS': '.outfits-screen.on', 'CREDITS': '.credits-screen.on',
  'DEV TOOLS': '.devmenu', 'TITLE': '.title-screen', 'TITLE MENU': '.title-screen', 'DIFFICULTY': '.title-screen',
};
function screenTexts(screen, look, hud, ap, pageTexts) {
  const root = look.root && screen === look.screen ? look.root : SCREEN_ROOTS[screen];
  const own = root ? textAt(root) : '';
  const texts = [];
  if (screen === 'LEVEL UP') texts.push('Level up! Pick one card.');
  if (ap && ap.waitingFor) texts.push('The game waits for your choice (' + ap.waitingFor + '). Pick one option.');
  const run = [hud.level, hud.kills, hud.timer].filter(Boolean).join(' · ');
  if (screen === 'PLAYING') texts.push('Playing a run. ' + run);
  if (look.talkHint) texts.push(look.talkHint);
  // Kept short: a long screen (1,400 characters of key bindings) tipped Jev into DONE; 600 kept it on task.
  texts.push((own || pageTexts[0] || '').slice(0, 600));
  return texts;
}

window.__qajevAdapter = {
  observe(base) {
    const g = window.__game, ap = window.__autoplay;
    const look = currentLook(g);
    if (look.screen !== 'TALK') window.__qajevTalk = null; // the next conversation counts its lines from 1
    const bot = ap && ap.waitingFor ? botDecision(ap) : null; // its decision is what the run waits on, on any screen
    const screen = bot ? bot.screen : look.screen;
    const hud = hudTexts();
    const state = Object.assign(pageState(screen, look, hud), runNumbers(g), a11y(g), clockState(g, ap));
    Object.assign(state, qaState(state)); // last: the adapter's own fields always win
    return { screen, decision: !!(bot || look.decision), actions: bot ? bot.actions : lookActions(look, base.actions),
      state, problems: watchProblems(), texts: screenTexts(screen, look, hud, ap, base.texts), replaceActions: true,
      ...(bot ? { own_pick: bot.ownPick } : {}) };
  },

  // An action QAJev hands back to the page: a decision, through the bot's own decide().
  act(action) {
    const ap = window.__autoplay;
    if (action.op === 'decide' && ap) return ap.decide(action.index);
    if (action.op === 'decide_own' && ap) return ap.decide(undefined, 'bot'); // no choice: the bot's own pick
    if (action.op === 'dev_item') { // pick a dev menu option, or press one of its buttons
      const it = devMenuItems().find((x) => x.key === action.match);
      if (!it) return { ok: false, error: 'that dev menu item is no longer there' };
      Element.prototype.scrollIntoView.call(it.el, { block: 'center' }); // the browser's own, never the element's
      if (it.kind === 'select') {
        it.el.value = it.value;
        it.el.dispatchEvent(new Event('change', { bubbles: true }));
      } else it.el.click();
      return { ok: true };
    }
    if (action.op === 'set_option') { // a settings row scrolled out of the list: bring it in, then click it
      const o = settingsOptions().find((x) => x.key === action.match);
      if (!o) return { ok: false, error: 'that setting is no longer on the screen' };
      Element.prototype.scrollIntoView.call(o.el, { block: 'center' });
      o.el.click();
      return { ok: true };
    }
    return { ok: false, error: 'unknown adapter action' };
  },

  // Real-time play: the game's own bot (dev build, ?autoplay) fights; QAJev turns it on and off.
  pilot(on) {
    const ap = window.__autoplay;
    if (!ap) return false;
    if (on) ap.start(); else ap.stop();
    return true;
  },
};
