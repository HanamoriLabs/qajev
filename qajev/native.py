"""Native: QA a game (or any app with a QAJev bridge) instead of a web page.

The game runs from its own project, unchanged, in its own process: QAJev adds its bridge next to the game's main
scene (bridges/godot) and talks to it over 127.0.0.1. Jev reads text only, so the bridge (and a per-game adapter
for screens the game draws itself) describes each screen as text plus labelled actions; Jev picks among those
actions with the same chooser it uses on web pages. Input is pushed into the game's own viewport and input map,
never the machine's real mouse or keyboard. Verdicts come from the game's own state, not from Jev's "done".
"""

import contextlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from . import chrome, config, verdict
from .config import HOME
from .ledger import CostCapReached
from .lowprio import niced
from .overlay_limit import DEFAULT_S as OVERLAY_LIMIT_S
from .overlay_limit import check as check_overlay_limit
from .overlay_limit import limit_of as overlay_limit_of

BRIDGES = Path(__file__).parent / "bridges"
ADAPTERS = BRIDGES / "godot" / "adapters"
STATE = HOME / "native"
PORTS = range(9400, 9450)
GODOT = os.environ.get("QAJEV_GODOT") or shutil.which("godot") or "/Applications/Godot.app/Contents/MacOS/Godot"
ERROR_LINE = re.compile(r"^(SCRIPT ERROR|ERROR|USER ERROR|Parse Error)\b")
HARMLESS = re.compile(r"resources still in use at exit|ObjectDB instances leaked at exit")
OUTPUT_DRAIN_S = 2.0
# Hidden from Jev in a game, on top of the web guard's list (sign out, delete account, buy, billing...): quitting
# ends the test, and wiping saves or progress is not something a QA run should ever do.
# Native apps and games are not web pages: QAJev cannot block their network writes, so more is hidden by name.
# Signing in is the person's job; restoring purchases can raise a store sign-in; a record button listens through the
# host's real microphone (the iOS simulator records from the Mac's).
NATIVE_DENY = [r"\b(sign|log)\s*-?\s*(in|up|on)\b", r"\bcontinue\s+with\s+(google|apple|facebook|email|microsoft)\b",
               r"\bcreate\s+(an\s+)?account\b", r"\brestore\s+purchases?\b",
               r"^\W*(start\s+|stop\s+)?record(ing)?\b(?!s)", r"\bvoice\s+(capture|note|memo)\b",
               # A device's own accounts: "Continue as me@...", sync offers, account pickers (seen on Android Chrome's
               # welcome screen, which offered to sign the browser into the owner's Google account)
               r"^\W*continue\s+as\b", r"\bturn\s+on\s+sync\b", r"\bsync\s+and\s+personali[sz]e\b",
               r"\byes,?\s+i'?m\s+in\b", r"\b(choose|add|switch|use\s+another)\s+(an\s+)?account\b",
               r"[\w.+-]+@[\w-]+\.[\w.-]+"]
GAME_DENY = [r"^\W*(quit|exit)\b", r"\b(quit|exit)\s+(the\s+)?(game|to\s+desktop)\b",
             r"\b(delete|erase|wipe|reset)\s+(the\s+|my\s+|all\s+)?(save|saves|progress|data|profile)\b"]


class NativeError(RuntimeError):
    pass


def with_lists(obs, hide=(), allow=()):
    """A suite's own `hide` and `allow` labels, on top of the adapter's. `allow` lets an exact label past the
    built-in lists (e.g. QUIT, for a test that closes the game on purpose)."""
    if hide:
        obs["hide"] = [*(obs.get("hide") or []), *hide]
    if allow:
        obs["allow"] = [*(obs.get("allow") or []), *allow]
    return obs


def closed_cleanly(game, wait=5.0):
    """The game's process ended by itself with exit code 0 (a quit, not a crash)."""
    proc = getattr(game, "proc", None)
    if proc is None:
        return False
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=wait)
    return proc.poll() == 0


class NoPilot(NativeError):
    """Real-time play needs the adapter's pilot (a game's own bot, say); not a crash."""


FROZEN_CPU = 0.8  # a renderer using this much of a CPU core while it does not answer is stuck in a loop


class NoAnswer(NativeError):
    """The game is still running but did not answer in time. `cpu`: the share of a core its renderer used meanwhile
    (None: not measured). A pegged renderer is a frozen game; an idle one points at the debugger link."""

    def __init__(self, message, cpu=None, window=None):
        super().__init__(message)
        self.cpu, self.window = cpu, window

    @property
    def frozen(self):
        return self.cpu is not None and self.cpu >= FROZEN_CPU


def free_port():
    for port in PORTS:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    raise NativeError(f"no free port in {PORTS.start}-{PORTS.stop - 1}")


GODOT_BRIDGE_PORT = "QAJEV_GODOT_BRIDGE_PORT"


def godot_bridge_port(env=None):
    """The port a Godot game's bridge listens on: QAJEV_GODOT_BRIDGE_PORT when it is set (a machine whose firewall
    opens only that one loopback port), else the first free port in PORTS. A fixed port that is in use is an error,
    never a quiet move to another port: the firewall would block that one."""
    env = os.environ if env is None else env
    raw = (env.get(GODOT_BRIDGE_PORT) or "").strip()
    if not raw:
        return free_port()
    if not re.fullmatch(r"[0-9]{1,5}", raw) or not 1024 <= int(raw) <= 65535:
        raise NativeError(f"{GODOT_BRIDGE_PORT} must be a port number from 1024 to 65535, not {raw[:20]!r}")
    port = int(raw)
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", port)) == 0:
            raise NativeError(f"{GODOT_BRIDGE_PORT}={port}: another program listens on that port. "
                              f"Stop it, or unset {GODOT_BRIDGE_PORT} to use a free port")
    return port


PROC = "/proc"


def listener_inodes(port):
    """The socket inodes that listen on TCP `port` on any local address, from PROC/net/tcp and tcp6 (every user may
    read them, on Linux). None where there are no such tables (macOS, Windows): nothing can be told there."""
    found, read = set(), False
    for table in ("tcp", "tcp6"):
        try:
            with open(f"{PROC}/net/{table}") as f:
                rows = f.read().splitlines()[1:]
        except OSError:
            continue
        read = True
        for row in rows:
            cols = row.split()
            if len(cols) > 9 and cols[3] == "0A" and int(cols[1].rpartition(":")[2], 16) == port:  # 0A: LISTEN
                found.add(cols[9])
    return found if read else None


def socket_inodes(pid):
    """The inodes of the sockets process `pid` holds open (PROC/<pid>/fd: readable for this user's own processes)."""
    out = set()
    try:
        fds = os.listdir(f"{PROC}/{pid}/fd")
    except OSError:
        return out
    for fd in fds:
        with contextlib.suppress(OSError):
            link = os.readlink(f"{PROC}/{pid}/fd/{fd}")
            if link.startswith("socket:[") and link.endswith("]"):
                out.add(link[8:-1])
    return out


def bridge_impostor(port, pid):
    """'' when every socket that listens on `port` is the game's own (process `pid`), else why not. On a fixed port, a
    firewall lets this user connect, but any user may listen first: the bridge must be the game QAJev started, or a
    run could pass on a game that never ran. '' too where the system cannot tell (no PROC tables)."""
    listening = listener_inodes(port)
    if listening is None:
        return ""
    if not listening:
        return f"nothing listens on port {port}, yet QAJev connected to it"
    others = listening - socket_inodes(pid)
    if others:
        return (f"another program listens on port {port} ({len(others)} socket(s) that are not the game's): "
                "QAJev will not play against it")
    return ""


def adapter_path(adapter):
    """A bundled adapter by name (suho) or a path to one."""
    if not adapter:
        return None
    path = Path(adapter).expanduser()
    if path.suffix == ".gd" and path.is_file():
        return path.resolve()
    bundled = ADAPTERS / f"{adapter}.gd"
    if bundled.is_file():
        return bundled
    known = sorted(p.stem for p in ADAPTERS.glob("*.gd"))
    raise NativeError(f"no adapter {adapter!r}: give a .gd path or one of {known}")


SAVE_NOT_ISOLATED = "QAJEV_SAVE_NOT_ISOLATED"


def seed_folder(project, seed):
    """A suite's `seed:` (saves to start from, e.g. a legacy save) as a folder inside the game's own `qa/` folder;
    anything else is refused, symlinks that lead out of it included. qajev_boot.gd copies its contents into
    user:// once, on the first launch, after it has checked user:// is the throwaway folder."""
    qa = (Path(project) / "qa").resolve()
    folder = (Path(project) / seed).resolve()
    if not folder.is_relative_to(qa) or not folder.is_dir():
        raise NativeError(f"seed {seed!r} must be a folder inside the game's qa/ folder ({qa})")
    for path in folder.rglob("*"):
        if not path.resolve().is_relative_to(qa):
            raise NativeError(f"seed {seed!r}: {path.relative_to(folder)} leads outside the game's qa/ folder")
    return folder


def save_isolation(user_dir):
    """The environment that puts a Godot game's user:// (saves, settings) inside `user_dir`. Godot 4 has no
    --user-data-dir: it derives user:// from HOME (macOS: ~/Library/Application Support/..., also with a custom
    user dir; Linux: XDG_DATA_HOME, else ~/.local/share). qajev_boot.gd checks the result before the game runs.
    QAJEV_USER_DIR names the folder for a game that keeps files elsewhere."""
    home = str(Path(user_dir) / "home")
    Path(home).mkdir(parents=True, exist_ok=True)
    return {"HOME": home, "XDG_DATA_HOME": f"{home}/.local/share", "XDG_CONFIG_HOME": f"{home}/.config",
            "XDG_CACHE_HOME": f"{home}/.cache", "QAJEV_USER_DIR": str(user_dir)}


class GodotGame:
    """A Godot game started by QAJev, with its bridge. Use as a context manager."""

    def __init__(self, project, *, adapter=None, headless=False, size=(1280, 720), start_wait=60.0, env=None,
                 hide=None, allow=None, seed=None):
        self.project = Path(project).expanduser().resolve()
        if not (self.project / "project.godot").is_file():
            raise NativeError(f"{self.project} is not a Godot project (no project.godot)")
        self.seed = seed_folder(self.project, seed) if seed else None
        self.adapter = adapter_path(adapter)
        self.hide, self.allow = list(hide or []), list(allow or [])
        self.headless, self.size, self.start_wait = headless, size, start_wait
        self.env = dict(env or {})  # extra settings for the game, e.g. SUHO_FORCE_MOBILE=1
        self.proc = self.sock = self.file = None
        self.errors, self.log = [], []
        self._output_captures: list[dict] = []
        self.user_dir = None

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.close()

    def start(self):
        self.port = godot_bridge_port()
        self.fixed_port = bool((os.environ.get(GODOT_BRIDGE_PORT) or "").strip())
        # A throwaway save folder: a test never touches the player's real save. The owner pid is in its name,
        # so the reaper can find what a dead run left behind. A relaunch keeps it: the saves of the first launch
        # are what the next one continues from; the seed goes in only once, on the first launch.
        STATE.mkdir(parents=True, exist_ok=True)
        (HOME / "tmp").mkdir(parents=True, exist_ok=True)
        first = self.user_dir is None
        if first:
            self.user_dir = tempfile.mkdtemp(prefix=f"qajev-native-{os.getpid()}-", dir=HOME / "tmp")
        godot_dir = BRIDGES / "godot"
        env = {**os.environ, **self.env, **save_isolation(self.user_dir), "QAJEV_BRIDGE_PORT": str(self.port),
               "QAJEV_BRIDGE_SCRIPT": str(godot_dir / "qajev_bridge.gd"),
               "QAJEV_ADAPTER": str(self.adapter or ""), "QAJEV_WINDOW": f"{self.size[0]}x{self.size[1]}",
               "QAJEV_SEED_DIR": str(self.seed) if first and self.seed else ""}
        self.errors, self.log = [], []
        args = [GODOT, "--path", str(self.project), "--script", str(godot_dir / "qajev_boot.gd")]
        args += ["--headless"] if self.headless else ["--resolution", f"{self.size[0]}x{self.size[1]}"]
        self.proc = subprocess.Popen(niced(args), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                     stdin=subprocess.DEVNULL, start_new_session=True)
        self._start_output()
        self.record = {"pid": self.proc.pid, "owner_pid": os.getpid(), "engine": "godot", "project": str(self.project),
                       "adapter": self.adapter.stem if self.adapter else None, "port": self.port,
                       "headless": self.headless, "started_at": time.time(), "user_dir": self.user_dir,
                       "identity": chrome.identity(self.proc.pid)}  # the reaper kills only this very process
        (STATE / f"{self.proc.pid}.json").write_text(json.dumps(self.record))
        return self._wait_for_bridge()

    def _exited(self, code):
        """Why the process ended before its bridge came up: a refusal it printed, else its exit code and last lines."""
        refused = next((line for line in self.log if line.startswith(SAVE_NOT_ISOLATED)), None)
        if refused:
            return ("refused to start the game: its save folder would be the player's real one ("
                    + refused[len(SAVE_NOT_ISOLATED):].strip(" :") + ")")
        unseeded = next((line for line in self.log if line.startswith("QAJEV_SEED_FAILED")), None)
        if unseeded:
            return f"could not seed the save folder: {unseeded.split(':', 1)[1].strip()}"
        return f"the game exited with {code} before its bridge came up: " + " | ".join(self.log[-5:])

    def _wait_for_bridge(self):
        proc = self.proc
        if proc is None:
            raise NativeError("the game was not started")
        deadline = time.monotonic() + self.start_wait
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                time.sleep(0.2)  # its last lines
                raise NativeError(self._exited(proc.returncode))
            try:
                self.sock = socket.create_connection(("127.0.0.1", self.port), timeout=1)
                why = bridge_impostor(self.port, proc.pid) if getattr(self, "fixed_port", False) else ""
                if why:
                    self.close()
                    raise NativeError(f"{GODOT_BRIDGE_PORT}={self.port}: {why}")
                break
            except OSError:
                time.sleep(0.2)
        else:
            self.close()
            raise NativeError(f"no bridge on port {self.port} within {self.start_wait:.0f} s")
        self.sock.settimeout(15)
        self.file = self.sock.makefile("rw")
        self.boot_seconds = round(time.monotonic() - (deadline - self.start_wait), 2)
        return self

    error_line, harmless = ERROR_LINE, HARMLESS

    def _start_output(self):
        assert self.proc is not None
        capture: dict = {"proc": self.proc, "stream": self.proc.stdout, "errors": self.errors, "log": self.log,
                   "eof": False, "failure": None, "results": []}
        reader = threading.Thread(target=self._read_output, daemon=True)
        capture["reader"] = reader
        self._output_captures.append(capture)
        reader.start()

    def _read_output(self):
        capture = next((item for item in self._output_captures
                        if item["reader"] is threading.current_thread()), None)
        if capture is None:
            return
        stream, errors, log = capture["stream"], capture["errors"], capture["log"]
        if stream is None:
            capture["failure"] = "native output capture has no stream"
            return
        try:
            for line in stream:
                line = line.rstrip()
                log.append(line)
                del log[:-200]
                if self.error_line.search(line) and not self.harmless.search(line):
                    errors.append(config.redact(line))
            capture["eof"] = True
        except UnicodeError:
            capture["failure"] = "native output capture could not be decoded"
        except (OSError, ValueError):
            capture["failure"] = "native output capture could not be read"
        finally:
            with contextlib.suppress(OSError, ValueError):
                stream.close()

    def _drain_output(self):
        deadline = time.monotonic() + OUTPUT_DRAIN_S
        for capture in reversed(self._output_captures):
            reader = capture["reader"]
            if reader is not threading.current_thread():
                reader.join(max(0.0, deadline - time.monotonic()))
            if reader.is_alive():
                capture["failure"] = (capture["failure"] or
                                      f"native output capture did not finish within {OUTPUT_DRAIN_S:g} s")
            elif not capture["eof"]:
                capture["failure"] = capture["failure"] or "native output capture ended before EOF"
            if capture["proc"].poll() is None:
                capture["failure"] = (capture["failure"] or
                                      "native output capture is incomplete: owned process did not stop")

    def call(self, **request):
        if self.file is None:
            raise NativeError("the game is not running")
        try:
            self.file.write(json.dumps(request) + "\n")
            self.file.flush()
            line = self.file.readline()
        except OSError as e:
            raise NativeError(f"lost the game: {e}") from None
        if not line:
            raise NativeError("the game closed its bridge (crashed or quit)")
        return json.loads(line)

    def observe(self):
        return with_lists(self.call(op="observe"), self.hide, self.allow)

    def act(self, action):
        if action.get("kind") == "key" or "key" in action and "x" not in action:
            return self.call(op="act", key=action["key"])
        return self.call(op="act", click=[action["x"], action["y"]])

    def shot(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        answer = self.call(op="shot", path=str(path.resolve()))
        return path if answer.get("ok") else None

    def relaunch(self):
        """Quit the game and start it again on the same save folder (save, relaunch, Continue)."""
        self.close(keep_saves=True)
        self.proc = None
        return self.start()

    def close(self, keep_saves=False):
        if self.file is not None:
            with contextlib.suppress(Exception):
                self.file.write(json.dumps({"op": "quit"}) + "\n")
                self.file.flush()
        for closer in (self.file, self.sock):
            if closer is not None:
                with contextlib.suppress(Exception):
                    closer.close()
        self.file = self.sock = None
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.wait(3)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(self.proc.pid, signal.SIGTERM)
                try:
                    self.proc.wait(5)
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(ProcessLookupError, PermissionError):
                        os.killpg(self.proc.pid, signal.SIGKILL)
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        self.proc.wait(1)
        self._drain_output()
        finalize_output(self)
        if self.proc is not None:
            (STATE / f"{self.proc.pid}.json").unlink(missing_ok=True)
        if self.user_dir and not keep_saves:
            shutil.rmtree(self.user_dir, ignore_errors=True)


PAGE_CRASHED = "the page crashed"  # electron.App, on Inspector.targetCrashed


def _crash_grade(game, result):
    """A page that crashed during this step ("Aw, Snap": electron.App hears Inspector.targetCrashed) fails the step,
    whatever stopped it: a crash is the product's fault, never harness. A crash the suite asked for (crash_renderer:)
    is taken out of game.errors, so it is not graded."""
    errors = getattr(game, "errors", None)
    if not isinstance(errors, list):
        return
    seen, (graded_list, graded) = errors.count(PAGE_CRASHED), getattr(game, "crashes_graded", (None, 0))
    graded = graded if graded_list is errors else 0  # a new launch has a new list
    game.crashes_graded = (errors, seen)
    if seen <= graded:
        return
    step = result.get("name")
    result.update(outcome="fail", stop="page_crashed", page_crashed={"url": None, "last_step": step},
                  reason=f"the page crashed during the step {step!r}" + (f"; {result['reason']}"
                                                                         if result.get("reason") else ""))


def _track_output(game, result, *, check_errors=None, capture=None):
    captures = getattr(game, "_output_captures", [])
    if not captures:
        return
    capture = captures[-1] if capture is None else capture
    if all(item[0] is not result for item in capture["results"]):
        if check_errors is None:
            check_errors = any(c.get("check") == "no engine or script errors" for c in result.get("checks", []))
        capture["results"].append((result, check_errors, result.get("outcome") in {"pass", "unverified"}))


def finalize_output(game, results=None, *, steps=None):
    """Refresh closed launches' results before publication; never close a live interactive session here."""
    captures = getattr(game, "_output_captures", [])
    if not captures:
        return
    linked = {}
    for launch, capture in enumerate(captures, 1):
        if capture["proc"].poll() is None and capture["failure"] is None:
            continue
        if not capture["results"] and results is not None:
            incomplete = capture["failure"] or not capture["eof"] or capture["reader"].is_alive()
            if not capture["errors"] and not incomplete:
                continue
            target = _step_result(f"Native launch {launch} shutdown diagnostics", "checked", [
                {"check": "no engine or script errors", "ok": not capture["errors"],
                 "detail": capture["errors"][0] if capture["errors"] else None}])
            results.append(target)
            _track_output(game, target, check_errors=True, capture=capture)
        for result, check_errors, eligible in capture["results"]:
            entry = linked.setdefault(id(result), [result, check_errors, eligible, []])
            entry[3].append(capture)
    for result, check_errors, eligible, sources in linked.values():
        errors = [error for source in sources for error in list(source["errors"])]
        reasons = list(dict.fromkeys(source["failure"] for source in sources if source["failure"]))
        complete = all(source["eof"] and not source["reader"].is_alive() for source in sources) and not reasons
        reason = "; ".join(reasons) or (None if complete else "native output capture has not finished")
        result["diagnostics"] = {"complete": complete, "errors": list(errors), "reason": reason}
        checks = result.setdefault("checks", [])
        if check_errors:
            engine: dict | None = next((c for c in checks if c.get("check") == "no engine or script errors"), None)
            if engine is None:
                engine = {"check": "no engine or script errors"}
                checks.append(engine)
            engine.update(ok=not errors and complete, detail=errors[0] if errors else reason)
            if not errors and not complete:
                engine["broke"] = True
            else:
                engine.pop("broke", None)
        findings = result.setdefault("findings", [])
        known = {f.get("detail") for f in findings if f.get("kind") == "engine error"}
        for error in errors[:10]:
            if error not in known:
                findings.append({"severity": "S2", "kind": "engine error", "detail": error,
                                 "scenario": result["name"], "url": None})
                known.add(error)
        if errors and check_errors and (eligible or result.get("outcome") == "pass"):
            result.update(outcome="fail", reason=f"no engine or script errors ({errors[0]})")
        if not complete:
            assert reason is not None
            if not any(c.get("check") == "native output capture completed" for c in checks):
                checks.append({"check": "native output capture completed", "ok": False, "broke": True,
                               "detail": reason})
            if result.get("outcome") in {"pass", "unverified"}:
                result.update(outcome="harness", reason=reason)
            elif reason not in (result.get("reason") or ""):
                result["reason"] = f"{result.get('reason') or ''}; {reason}".lstrip("; ")
    if steps:
        _judge(results or [], steps)


def running():
    """QAJev's native games that are up now (for `qajev top` and the reaper)."""
    out = []
    for path in STATE.glob("*.json") if STATE.exists() else []:
        try:
            record = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        record["alive"] = chrome.alive(record["pid"])
        record["owner_alive"] = chrome.alive(record.get("owner_pid", 0))
        out.append(record)
    return out


def reap():
    """Stop games whose QAJev run died, and forget records of games that are gone."""
    reaped = []
    for record in running():
        path = STATE / f"{record['pid']}.json"
        if record.get("udid") and not record["owner_alive"]:  # an iOS simulator clone: it outlives any process
            for verb in ("shutdown", "delete"):
                with contextlib.suppress(OSError, subprocess.SubprocessError):
                    subprocess.run(["xcrun", "simctl", verb, record["udid"]], capture_output=True, timeout=60)
            reaped.append(f"ios simulator clone {record['udid']} ({record.get('project')})")
        elif record["alive"] and not record["owner_alive"]:
            if chrome.still(record["pid"], record.get("identity")):
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(record["pid"], signal.SIGKILL)
                reaped.append(f"game {record['pid']} ({Path(record['project']).name})")
            else:  # the pid now belongs to another process (or this record never said whose it was): never kill it
                reaped.append(f"stale pid {record['pid']}, not ours: left alone")
        if not record["alive"] or not record["owner_alive"]:
            path.unlink(missing_ok=True)
            if not (record.get("profile") or {}).get("kept"):  # a kept test profile outlives its run (game_profile)
                shutil.rmtree(record.get("user_dir") or "/nonexistent", ignore_errors=True)
    from . import app, mobile  # clones whose run died before it could write a record; app homes, with their files

    reaped += app.reap_homes()
    return reaped + [r for r in mobile.reap_clones() if r.split(" (")[0] not in {x.split(" (")[0] for x in reaped}]


# ---- Jev on a game ----

def guarded(label):
    from . import guard as guard_mod

    return any(re.search(p, label or "", re.I) for p in [*guard_mod.DENY, *guard_mod.MIC, *NATIVE_DENY, *GAME_DENY])


# The device browser's own controls (Safari, Chrome): not part of the site under test. Live, Jev found no page link,
# tapped Safari's address bar and typed a made-up URL.
BROWSER_CHROME = (
    r"^address$", r"^search or (enter website name|type web address)$", r"\btabs?\b", r"^share$", r"bookmarks?",
    r"^page (menu|settings)$", r"^clear text$", r"^customi[sz]e and control", r"^reader\b", r"^reload\b",
)


def visible_actions(obs):
    """The actions Jev may take: everything the game offers except guarded ones. -> (allowed, hidden count)."""
    actions = obs.get("actions") or []
    hide = {str(h).strip().lower() for h in obs.get("hide") or []}  # the game's own no-go list (e.g. online play)
    # An exact label a suite allows past the built-in lists (e.g. "See plans and subscribe" only opens a view).
    allow = {str(h).strip().lower() for h in obs.get("allow") or []}
    allowed = [a for a in actions if str(a.get("label")).strip().lower() not in hide
               and (not guarded(a.get("label")) or str(a.get("label")).strip().lower() in allow)]
    if obs.get("readonly"):  # a website on a device: no write guard in the page, so hide what looks like a write
        from . import guard as guard_mod

        allowed = [a for a in allowed if not any(re.search(p, a.get("label") or "", re.I)
                                                 for p in (*guard_mod.MUTATING, *BROWSER_CHROME))]
    return allowed, len(actions) - len(allowed)


def game_name(game):
    """What Jev may call the game in its URLs: the adapter's name or the app's, never the step's (a step named
    "... back to the title" reads to Jev as already being there)."""
    source = getattr(game, "adapter", None) or getattr(game, "project", None)
    stem = Path(source).stem if source else "game"
    return re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-") or "game"


def jev_state(obs, name):
    """The observation as the web-page shape Jev's chooser reads: text plus labelled actions."""
    actions = []
    for i, a in enumerate(visible_actions(obs)[0]):
        label = a["label"]
        if label.strip().upper() in ("DONE", "BLOCKED"):  # Jev's own signals: a button named so reads as "finished"
            label = f"the '{label.strip()}' button" + (" (closes this screen)" if label.strip().upper() == "DONE"
                                                       else "")
        # Every action is a "click" to Jev, except a text field ("fill", so it can choose to type): its chooser knows
        # web kinds only, and an unknown kind (a key, say) made it answer DONE instead (measured on I'm Him's
        # settings: DONE 0.53 -> the action 0.64). QAJev maps the choice back by id and sends the real input.
        if a.get("kind") == "fill":
            item = {"id": a["id"], "kind": "fill", "label": label, "node": i, "role": "textbox",
                    "value": a.get("value", "")}
        else:
            item = {"id": a["id"], "kind": "click", "label": label, "node": i}
            if "checked" in a:
                item["checked"] = a["checked"]
        actions.append(item)
    state_lines = [f"{k}: {v}" for k, v in (obs.get("state") or {}).items()]
    text = "\n".join([f"Screen: {obs.get('screen')}", *(obs.get("texts") or []), *state_lines])
    return {"url": f"game://{name}/{obs.get('screen', '').lower().replace(' ', '-')}", "title": obs.get("screen"),
            "text": text[:6000], "actions": actions}


def native_checks(expect, obs, errors):
    """Checks from the game's own state: screen, texts, state values, frame rate, errors."""
    out = []
    if "screen" in expect:
        want = expect["screen"]
        ok = obs.get("screen") == want
        out.append({"check": f"screen is {want}", "ok": ok, "detail": None if ok else f"on {obs.get('screen')}"})
    # What the screen shows, as a person reads it: its texts and what its buttons say.
    haystack = " \n".join([*(obs.get("texts") or []), *(a.get("label", "") for a in obs.get("actions") or [])])
    for t in expect.get("text") or []:
        ok = t in haystack
        what = "page" if obs.get("readonly") else "game"  # readonly: a website in a device's browser
        out.append({"check": f"{what} shows '{t}'", "ok": ok, "detail": None if ok else haystack[:200]})
    for key, want in (expect.get("state") or {}).items():
        have = (obs.get("state") or {}).get(key)
        ok = compare(have, want)
        out.append({"check": f"state {key} {want}", "ok": ok, "detail": None if ok else f"is {have!r}"})
    if expect.get("min_fps") is not None:
        fps = obs.get("fps") or 0
        ok = fps >= float(expect["min_fps"])
        out.append({"check": f"at least {expect['min_fps']} fps", "ok": ok, "detail": None if ok else f"{fps} fps"})
    if expect.get("no_errors", True):
        out.append({"check": "no engine or script errors", "ok": not errors,
                    "detail": errors[0] if errors else None})
    if expect.get("closed"):  # a game that still answers has not closed (play() records a clean exit itself)
        out.append({"check": "the game closed", "ok": False, "detail": "still running"})
    return out


def compare(have, want):
    """want is a value (equal) or a string with an operator: ">= 3", "< 100", "!= 0"."""
    if isinstance(want, str):
        m = re.fullmatch(r"\s*(>=|<=|!=|==|>|<)\s*(-?[\d.]+)\s*", want)
        if m:
            try:
                a, b = float(have), float(m.group(2))
            except (TypeError, ValueError):
                return False
            return {">=": a >= b, "<=": a <= b, "!=": a != b, "==": a == b, ">": a > b, "<": a < b}[m.group(1)]
    return have == want


def game_image(game, *, max_bytes=None):
    """The game's screen as a data URL, for Clef (vision.py). A headless Godot game draws nothing to show."""
    from . import vision

    fd, name = tempfile.mkstemp(suffix=".png", prefix="qajev-look-")
    os.close(fd)
    try:
        shot = game.shot(Path(name))
        if not shot:
            raise vision.VisionError("no picture of the game: it runs headless (vision and looks need its window)")
        with Path(shot).open("rb") as stream:
            raw = stream.read((max_bytes or vision.MAX_BYTES) + 1)
    except NativeError as e:
        raise vision.VisionError(f"no picture of the game: {e}") from None
    finally:
        for leftover in {Path(name), Path(name).with_suffix(".png")}:
            leftover.unlink(missing_ok=True)
    return vision.data_url(raw, max_bytes=max_bytes or vision.MAX_BYTES)


def looks_checks(game, statements, ledger, obs, *, folder=None, evidence_dir=None):
    """`expect: {looks: [...]}` on a game or app screen: each statement judged by Clef from its screenshot."""
    from . import session as session_mod
    from . import vision

    jev = session_mod.load(ledger)
    structured = any(isinstance(entry, dict) for entry in statements)
    image = game_image(game, max_bytes=32 * 1024 * 1024 if structured else vision.MAX_BYTES)
    return vision.look(jev.model.post_json, image, statements,
                       {"game": game_name(game), "screen": obs.get("screen")},
                       folder=folder, evidence_dir=evidence_dir)


def check_looks(steps, folder=None):
    from . import vision

    for i, step in enumerate(steps):
        expect = step.get("expect") if isinstance(step, dict) else None
        if not isinstance(expect, dict) or "looks" not in expect:
            continue
        try:
            expect["looks"] = vision.normalize(expect["looks"])
            if expect["looks"] and (any(step.get(key) is not None for key in ("js", "handoff", "open_url"))
                                    or step.get("crash_renderer")):
                raise vision.VisionError("looks needs a separate check/goal/play step; this step cannot judge it")
            vision.reference_files(expect["looks"], folder)
        except vision.VisionError as e:
            raise NativeError(f"steps[{i}].expect.looks: {e}") from None


def _fingerprint(obs):
    return obs.get("screen"), json.dumps(obs.get("state"), sort_keys=True, default=str)


def _step(emit, name, ledger, doing, **extra):
    """A progress event: what is happening right now and the money spent so far (qajev top, MCP progress)."""
    if callable(emit):
        emit({"event": "step", "scenario": name, "doing": doing, "at": time.time(),
              "spent_usd": round(ledger.spent(), 5) if ledger is not None else None, **extra})


def _decided(emit, name, decision, actions, screen):
    """Each decision as it is made, for qajev top's decisions view: what it chose (by label), how sure, the
    runner-up, how many options it had and how long the model took."""
    if not callable(emit):
        return
    labels = {a["id"]: a["label"] for a in actions}
    probs = decision.get("probabilities") or {}
    chose = decision.get("choice")
    runner = next(((k, p) for k, p in sorted(probs.items(), key=lambda kv: kv[1] or 0, reverse=True) if k != chose),
                  (None, None))
    emit({"event": "decision", "scenario": name, "at": time.time(), "screen": screen,
          "chose": labels.get(chose, chose), "p": probs.get(chose), "runner_up": labels.get(runner[0], runner[0]),
          "runner_up_p": runner[1], "options": len(actions), "ms": decision.get("latency_ms")})


def _playing(t, obs):
    state = obs.get("state") or {}
    parts = [f"{k.replace('_', ' ')} {round(state[k]) if isinstance(state[k], float) else state[k]}"
             for k in TIMELINE_KEYS if k in state]
    if isinstance(state.get("core_hp"), (int, float)) and state.get("core_max_hp"):
        parts = [x if not x.startswith("core hp") else f"core {round(state['core_hp'])}/{round(state['core_max_hp'])}"
                 for x in parts]
    return f"playing {t:.0f}s: " + " · ".join(parts + [f"{round(obs.get('fps') or 0)} fps"])


def stop_at_end(step):
    """A goal step's `stop:` "end" (play the goal to DONE or its budget, then judge) or "early" (the default)."""
    value = step.get("stop", "early")
    if value not in ("early", "end"):
        raise NativeError(f"step {step.get('name')!r}: stop is 'end' (judge when the goal ends) or 'early' "
                          f"(when the checks hold), not {value!r}")
    return value == "end"


def play(game, *, name, goal, expect, budget, ledger, run_dir=None, shots=True, settle=0.4, emit=None, wait=10.0,
         poll=0.5, vision=False, about=None, stop_at_end=False, prior=(), looks_folder=None):
    """One scenario on a running game: Jev pursues `goal` (if any), then the checks judge the game's state.
    vision: Clef sees the game's screenshot with every decision. about: what the test proves, for its result.
    prior: checks made before this ran (a step's `before:` and `lasted:`), judged with its own.
    stop_at_end (a step's `stop: end`): Jev plays the goal to DONE or its budget, and the checks judge only then;
    by default the step ends as soon as its checks hold. Either way, checks that already held before the goal's
    first action prove nothing about the goal: the step is unverified, never passed (SideGame1, 6 Oct)."""
    from . import session as session_mod
    from . import vision as vision_mod

    os.environ.setdefault("BU_NAME", f"qajev-native-{os.getpid()}")  # the jev modules read it at import
    started = time.monotonic()
    result = {"name": name, "url": f"game://{name}", "goal": goal, "mode": "native", "checks": [], "findings": [],
              "screens": [], "history": [], "jev": None, "shot": None, **({"about": about} if about else {})}
    decisions, history, stop, detail = [], [], None, None
    held_at_start = False  # the goal's checks held before its first action: they prove nothing about it
    where = game_name(game)
    obs = game.observe()
    # looks are judged once, at the end (a model call each): never a reason to stop early
    early = {k: v for k, v in (expect or {}).items() if k != "looks"}
    seeing = vision_mod.seeing((lambda: game_image(game)) if vision else None)
    seeing.__enter__()
    try:
        if goal:
            jev = session_mod.load(ledger)
            reasks = 0
            held_at_start = bool(early) and verdict.all_ok(native_checks(early, obs, game.errors))
            while True:
                if not stop_at_end and early and (held_at_start and not history
                                                  or verdict.all_ok(native_checks(early, obs, game.errors))):
                    stop = "reached"
                    break
                if len(history) >= budget["actions"]:
                    stop, detail = "budget_actions", f"{len(history)} actions"
                    break
                if time.monotonic() - started > budget["seconds"]:
                    stop, detail = "budget_seconds", f"{budget['seconds']:.0f} s"
                    break
                state = jev_state(obs, where)
                decision = jev.model.choose(state, goal, history)
                decisions.append(decision)
                _decided(emit, name, decision, visible_actions(obs)[0], obs.get("screen"))
                choice = decision["choice"]
                p = (decision.get("probabilities") or {}).get(choice)
                if choice == "DONE":
                    _step(emit, name, ledger, f"said DONE on {obs.get('screen')}", p=p, n=len(history) + 1)
                    stop = "done"
                    break
                if choice == "BLOCKED":
                    _step(emit, name, ledger, f"said BLOCKED on {obs.get('screen')}; looking again", p=p)
                    if reasks < 2:  # a screen mid-transition: look again
                        reasks += 1
                        time.sleep(1.0)
                        obs = game.observe()
                        continue
                    stop = "blocked"
                    break
                allowed, hidden = visible_actions(obs)
                result["guard_hidden"] = max(result.get("guard_hidden", 0), hidden)
                action = next((a for a in allowed if a["id"] == choice), None)
                if action is None:
                    stop, detail = "browser_error", f"Jev chose {choice!r}, not on the screen"
                    break
                typed = None
                if action.get("kind") == "fill":  # what to type: Jev's own text helper, from the goal
                    page = {"title": state["title"], "text": state["text"]}
                    typed, _helper = jev.model.field_text(jev.model.field_context(goal, action, page, history))
                    _step(emit, name, ledger, f"type {typed!r} into {action['label']!r}", p=p, n=len(history) + 1)
                    action = {**action, "text": typed}
                else:
                    _step(emit, name, ledger, f"{action.get('kind', 'click')} {action['label']!r} on "
                                              f"{obs.get('screen')}", p=p, n=len(history) + 1)
                before = _fingerprint(obs)
                game.act(action)
                time.sleep(settle)
                obs = game.observe()
                history.append({"step": len(history) + 1, "action": action["label"],
                                "kind": action.get("kind", "click"), "text": typed,
                                "url": f"game://{where}/{obs.get('screen')}",
                                "page_changed": _fingerprint(obs) != before,
                                "probability": (decision.get("probabilities") or {}).get(choice),
                                "latency_ms": decision.get("latency_ms")})
        else:
            # A check-only step may land on a screen still loading (a page opening in the device's browser): give
            # the expectations a few seconds, as a web run does.
            until = time.monotonic() + wait
            while early and not verdict.all_ok(native_checks(early, obs, game.errors)) and time.monotonic() < until:
                time.sleep(poll)
                obs = game.observe()
            stop = "checked"
    except CostCapReached as e:
        stop, detail = "cost_cap", str(e)
    except NativeError as e:
        stop, detail = "browser_error", str(e)
        if (expect or {}).get("closed") and closed_cleanly(game):  # the step's own aim: the game quit, exit 0
            stop, detail, result["closed"] = "reached", None, True
    except (RuntimeError, ValueError) as e:
        stop, detail = ("model_error" if "Model" in str(e) or "TypeSafe" in str(e) else "browser_error"), str(e)
    finally:
        seeing.__exit__(None, None, None)
    if stop != "browser_error" and not result.get("closed"):
        with contextlib.suppress(NativeError):
            obs = game.observe()
        if shots and run_dir is not None:
            with contextlib.suppress(NativeError):
                shot = game.shot(Path(run_dir) / "shots" / f"{re.sub(r'[^A-Za-z0-9._-]+', '-', name)}.jpg")
                result["shot"] = str(shot.relative_to(run_dir)) if shot else None
    if result.get("closed"):
        checks = [{"check": "the game closed", "ok": True, "detail": "exit code 0"},
                  {"check": "no engine or script errors", "ok": not game.errors,
                   "detail": game.errors[0] if game.errors else None}]
    else:
        checks = native_checks(expect or {}, obs, game.errors) if stop != "browser_error" else []
        if (expect or {}).get("looks") and stop not in verdict.HARNESS_STOPS:
            try:
                checks += looks_checks(game, expect["looks"], ledger, obs, folder=looks_folder, evidence_dir=run_dir)
            except (RuntimeError, ValueError) as e:  # no picture, or Clef unreachable: QAJev's side, no verdict
                stop, detail = "model_error", f"could not judge looks: {e}"
    checks = [*prior, *checks]
    outcome, reason = verdict.classify(stop, checks, has_checks=bool(expect or prior), stop_detail=detail,
                                       actions=len(history) if goal else None)
    if goal and outcome == "pass" and held_at_start:
        outcome = "unverified"
        reason = ("its checks already held before the goal's first action, so they prove nothing about the goal: "
                  "check a state the goal changes")
    result.update(checks=checks, stop=stop, outcome=outcome, reason=reason,
                  end_url=f"game://{name}/{obs.get('screen')}",
                  page_says=" | ".join([f"Screen: {obs.get('screen')}", *(obs.get("texts") or [])])[:600],
                  history=history[-15:], screens=verdict.screens(decisions),
                  findings=[{"severity": "S2", "kind": "engine error", "detail": e, "scenario": name, "url": None}
                            for e in game.errors[:10]]
                  + [{**f, "scenario": name, "url": None} for f in obs.get("findings") or []],
                  state=obs.get("state"), fps=obs.get("fps"), seconds=round(time.monotonic() - started, 2))
    if goal:
        result["jev"] = {"status": stop, "actions": len(history), "decisions": len(decisions), "text_calls": 0,
                         "elapsed_ms": round((time.monotonic() - started) * 1000)}
    _track_output(game, result)
    return result


# ---- real-time play: the pilot steers, Jev decides, QAJev watches ----

TIMELINE_KEYS = ("score", "kills", "level", "core_hp", "enemies", "weapons")
# After a pick, the same decision (same screen, same offers) may stay up while the game closes it; within this
# window it is not a new decision. Two real decisions in a row with identical offers wait this long at most.
PICK_SETTLE_S = 2.5


def _decider_name():
    """The decision model this run uses, as reports name it: Jev, Clef or Clef-flash."""
    from . import providers

    try:
        return providers.describe(providers.resolve()).get("decider") or "Jev"
    except Exception:  # no provider set up: the step fails on its first decision anyway, with the reason
        return "the model"


def play_for(game, *, name, seconds, until=None, decide=None, expect=None, ledger=None, run_dir=None, shots=True,
             sample=0.5, stall_after=6.0, emit=None, every=2.0, overlay_limit=OVERLAY_LIMIT_S, pilot_wait=30.0,
             pilot_poll=0.5, strict_decisions=False, vision=False, seen=None, until_optional=False, looks_folder=None):
    """Play in real time for up to `seconds` (or `until` the game state matches): the adapter's pilot steers each
    frame; Jev makes every decision the game stops for (`decide` is its goal there); every `sample` seconds QAJev
    records fps, frame time, memory and the game state, and flags a soft-lock (the game stops advancing while
    nothing is waiting for the player, or an overlay holds it over `overlay_limit` seconds: overlay_limit.py), a
    crash and engine errors. A decision Jev does not make is taken with the
    first offer to keep the game going; with `strict_decisions` it instead ends the step as a fail, nothing
    clicked, so a route run is evidence only when Jev made every choice. An `until` not met by the end of the step
    (the time cap, or game over first) fails it, unless `until_optional` (a soak that only stops early). vision: Clef
    sees the screen with each
    decision. seen: the game's problems already reported in this session (run_session shares one set), so a problem
    fails the step it happened in, not every step after it."""
    from . import session as session_mod
    from . import vision as vision_mod

    os.environ.setdefault("BU_NAME", f"qajev-native-{os.getpid()}")
    started = time.monotonic()
    result = {"name": name, "url": f"game://{name}", "goal": decide, "mode": "native", "checks": [], "findings": [],
              "screens": [], "history": [], "jev": None, "shot": None}
    timeline, decisions, history, findings = [], [], [], []
    where = game_name(game)
    stop, detail, obs = None, None, {}
    jev = session_mod.load(ledger) if decide else None
    who = _decider_name() if decide else None  # Jev, Clef or Clef-flash: named in what this step reports
    last_tick, still_since, paused_since, overlay_since, told = None, None, None, None, None
    picked = None  # (the decision's screen and offers, when): the last decision QAJev acted on
    fell_back = None  # strict_decisions: the decision Jev did not make, in words
    reported = set()  # the problems this step reports
    seen = set() if seen is None else seen
    seeing = vision_mod.seeing((lambda: game_image(game)) if vision and decide else None)
    seeing.__enter__()
    try:
        until_pilot = time.monotonic() + pilot_wait  # a game still loading has not mounted its bot yet
        while not game.call(op="pilot", on=True).get("pilot"):
            if time.monotonic() > until_pilot:
                raise NoPilot(f"no pilot after {pilot_wait:.0f} s: real-time play needs the adapter's pilot")
            time.sleep(pilot_poll)
        while True:
            t = time.monotonic() - started
            obs = game.observe()
            state = obs.get("state") or {}
            perf = obs.get("perf") or {}
            timeline.append({"t": round(t, 1), "screen": obs.get("screen"), "fps": obs.get("fps"),
                             "frame_ms": round(perf.get("frame_ms", 0), 1),
                             "memory_mb": round(perf.get("memory_mb", 0), 1),
                             **{k: state.get(k) for k in TIMELINE_KEYS if k in state}})
            if told is None or t - told >= every:  # a pulse for qajev top: the pilot's play, live
                told = t
                _step(emit, name, ledger, _playing(t, obs), pulse=True)
            # What the game's own watchdog says, once each. An adapter lists its recent problems on every look
            # (I'M HIM!: the last 20), so one from an earlier step comes back here: it was reported then. Its time
            # is part of what it is, so the same kind happening again later is a new problem.
            for problem in obs.get("problems") or []:
                key = (problem.get("kind"), problem.get("detail"), problem.get("t"))
                if key not in seen:
                    seen.add(key)
                    reported.add(key)
                    when = f" (game t={problem['t']:.0f}s)" if isinstance(problem.get("t"), (int, float)) else ""
                    findings.append({"severity": "S2", "kind": f"game reported: {problem.get('kind')}",
                                     "detail": f"{problem.get('detail')}"[:300] + when, "scenario": name,
                                     "url": None})
            if until and all(compare(_until_value(obs, k), v) for k, v in until.items()):
                stop = "reached"
                break
            if t >= seconds:
                stop = "played"
                break
            if state.get("game_over"):
                stop = "game_over"
                break
            if obs.get("decision"):
                allowed, _hidden = visible_actions(obs)
                offer = (obs.get("screen"), tuple((a.get("id"), a.get("label")) for a in allowed))
                if picked and picked[0] == offer and time.monotonic() - picked[1] < PICK_SETTLE_S:
                    # The decision just picked is still closing (I'M HIM!'s HIRE CV stays ~1 s): asking again got
                    # DONE from Jev, which matched no offer, so the first offer was clicked a second time.
                    last_tick, still_since = None, None
                    time.sleep(0.15)
                    continue
                pick, why, answer = None, None, None
                if jev is not None:
                    decision = jev.model.choose(jev_state(obs, where), decide, history)
                    decisions.append(decision)
                    _decided(emit, name, decision, allowed, obs.get("screen"))
                    answer = decision["choice"]
                    pick = next((a for a in allowed if a["id"] == answer), None)
                    why = decision.get("probabilities", {}).get(answer)
                note, kind = "", "click"
                if pick is None:  # the model did not pick (or was not asked)
                    # The game's own bot, when it has a pick (I'M HIM!: the build's rules), plays the decision as
                    # a player of that build would; else the first offer keeps the run going.
                    own = obs.get("own_pick")
                    taker = "the game's bot" if own else "the first offer"
                    if jev is None:
                        note = f" ({taker}: no model was asked, the step has no decide)"
                    elif answer in ("DONE", "BLOCKED"):
                        note = f" ({taker}: {who} answered {answer})"
                    else:
                        note = f" ({taker}: {who}'s pick was not on screen)"
                    pick, why = (own or (allowed[0] if allowed else None)), None
                    if strict_decisions:  # the route would no longer be the model's: stop before taking any offer
                        fell_back = f"at {obs.get('screen')} t={t:.0f}s{note.replace(taker + ': ', '')}"
                        stop = "strict"
                        break
                    if own:
                        kind = "bot"
                    if jev is not None or not own:  # the step asked a model, or no one chose: worth a look
                        findings.append({"severity": "S3", "kind": f"decision not made by {who or 'a model'}",
                                         "detail": f"at {obs.get('screen')} t={t:.0f}s {taker} was taken" + (
                                             f": {who} answered {answer}" if answer in ("DONE", "BLOCKED") else
                                             ": no model was asked (the step has no decide)" if jev is None else ""),
                                         "scenario": name, "url": None})
                if pick is not None:
                    picked = (offer, time.monotonic())
                    done = game.act(pick) or {}
                    label = done.get("label") or pick["label"]  # the bot's pick says what it chose once made
                    _step(emit, name, ledger, f"picked {label}{note}", p=why if not note else None,
                          n=len(history) + 1)
                    history.append({"step": len(history) + 1, "action": label, "kind": kind,
                                    "text": None, "url": f"game://{where}/{obs.get('screen')}", "page_changed": True,
                                    "probability": why, "latency_ms": decisions[-1].get("latency_ms")
                                    if decisions else None, "t": round(t, 1)})
                last_tick, still_since = None, None
                time.sleep(0.15)
                continue
            tick = state.get("tick")
            waiting = obs.get("paused") or state.get("settings_open")
            paused_since = (paused_since or time.monotonic()) if waiting else None
            if paused_since and time.monotonic() - paused_since > stall_after:
                # Nobody is at the controls to unpause it: playing on would only watch a still frame. QAJev's
                # trouble (the step before left it paused), not a finding about the game.
                stop, detail = "stale", f"the game stayed paused on {obs.get('screen')}: play needs it running"
                break
            # An overlay the pilot is working through (a dialogue, a QTE, a stall) may hold the clock: not a
            # soft-lock, unless it never ends.
            busy = bool(state.get("overlay"))
            overlay_since = (overlay_since or time.monotonic()) if busy else None
            if overlay_since and time.monotonic() - overlay_since > overlay_limit:
                findings.append({"severity": "S1", "kind": "soft-lock",
                                 "detail": f"stuck on {obs.get('screen')} for {overlay_limit:.0f}s at t={t:.0f}s",
                                 "scenario": name, "url": None})
                stop, detail = "stale", f"stuck on {obs.get('screen')}"
                break
            if tick is not None and tick == last_tick and not waiting and not busy:
                still_since = still_since or time.monotonic()
                if time.monotonic() - still_since > stall_after:
                    findings.append({"severity": "S1", "kind": "soft-lock",
                                     "detail": f"the game stopped advancing at t={t:.0f}s on {obs.get('screen')} "
                                               f"with nothing waiting for the player", "scenario": name, "url": None})
                    stop, detail = "stale", "the game stopped advancing"
                    break
            else:
                still_since = None
            last_tick = tick
            time.sleep(sample)
    except CostCapReached as e:
        stop, detail = "cost_cap", str(e)
    except NativeError as e:
        stop, detail = "browser_error", str(e)
        findings += _lost_game(e, name)
    except (RuntimeError, ValueError) as e:  # the decision model (or vision's picture): QAJev's side
        stop, detail = "model_error", str(e)
    finally:
        seeing.__exit__(None, None, None)
    with contextlib.suppress(NativeError):
        game.call(op="pilot", on=False)
        obs = game.observe()
        if shots and run_dir is not None:
            shot = game.shot(Path(run_dir) / "shots" / f"{re.sub(r'[^A-Za-z0-9._-]+', '-', name)}.jpg")
            result["shot"] = str(shot.relative_to(run_dir)) if shot else None
    stats = _stats(timeline)
    checks = native_checks(expect or {}, obs, game.errors) if stop != "browser_error" else []
    checks += _perf_checks(expect or {}, stats)
    held = stop == "stale" and "paused" in (detail or "")  # never got to play: QAJev's trouble, no verdict on it
    locked = any(f["kind"] == "soft-lock" for f in findings)  # the game froze: a product failure
    if stop != "browser_error" and not held:
        checks.append({"check": "the game kept running (no soft-lock)", "ok": not locked,
                       "detail": detail if locked else None})
    if reported:
        first = next(f for f in findings if f["kind"].startswith("game reported"))
        checks.append({"check": "the game reported no problems (its own checks)", "ok": False,
                       "detail": f"{len(reported)} problem(s), first: {first['detail']}"})
    if strict_decisions:
        checks.append({"check": f"{who or 'the model'} made every decision (strict_decisions)",
                       "ok": fell_back is None,
                       "detail": f"a decision {who or 'the model'} did not make, {fell_back}; the step stopped there"
                       if fell_back else None})
    if until and not until_optional and stop in {"reached", "played", "game_over"}:  # what the step set out to see
        checks.append(_until_check(until, stop, stats, obs))
    looks = (expect or {}).get("looks")
    if looks and stop not in {"browser_error", "model_error"} and not held:
        try:
            checks += looks_checks(game, looks, ledger, obs, folder=looks_folder, evidence_dir=run_dir)
        except (RuntimeError, ValueError) as e:  # no picture, or Clef unreachable: QAJev's side, no verdict
            stop, detail = "model_error", f"could not judge looks: {e}"
    run_stop = "checked" if locked else {"played": "checked", "game_over": "checked", "strict": "checked",
                                         "reached": "reached"}.get(stop, stop)
    # A step cut short (the game closed, the model failed, the cost cap) is not a pass because the frame rate and
    # memory held until then: the play it was asked for never finished.
    cut_short = run_stop in verdict.HARNESS_STOPS and verdict.all_ok(checks)
    outcome, reason = verdict.classify(run_stop, [] if held else checks,
                                       has_checks=bool(checks) and not held and not cut_short, stop_detail=detail)
    by_bot = sum(1 for h in history if h.get("kind") == "bot")
    reason += f"; played {stats.get('seconds', 0):.0f} s" + (f", {len(history)} decision(s)" if history else "") + (
        f" ({by_bot} by the game's bot)" if by_bot else "")
    if stop == "game_over":
        reason += ", ended at game over"
    result.update(checks=checks, stop=stop, outcome=outcome, reason=reason, history=history[-30:],
                  screens=verdict.screens(decisions), findings=findings + [
                      {"severity": "S2", "kind": "engine error", "detail": e, "scenario": name, "url": None}
                      for e in game.errors[:10]],
                  state=obs.get("state"), fps=obs.get("fps"), timeline=timeline, stats=stats,
                  end_url=f"game://{name}/{obs.get('screen')}",
                  page_says=" | ".join([f"Screen: {obs.get('screen')}", *(obs.get("texts") or [])])[:600],
                  seconds=round(time.monotonic() - started, 2))
    result["jev"] = {"status": stop, "actions": len(history), "decisions": len(decisions), "text_calls": 0,
                     "elapsed_ms": round((time.monotonic() - started) * 1000)}
    _track_output(game, result)
    return result


def _lost_game(error, name):
    """What losing the game mid-play says about it: no pilot is QAJev's side; a game that still runs but did not
    answer is S1 when its renderer is pegged (frozen), else S2 (the debugger link); one that closed is S1."""
    if isinstance(error, NoPilot):
        return []
    detail = str(error)[:200]
    if isinstance(error, NoAnswer) and error.frozen:  # a player sees a stuck game
        kind, severity = "game froze", "S1"
        detail += f"; renderer CPU {error.cpu:.2f} cores over {error.window or 3:.0f} s (stuck in a loop)"
    elif isinstance(error, NoAnswer):  # the page idles: most likely the debugger link, not the game
        kind, severity = "game stopped answering", "S2"
        if error.cpu is not None:
            detail += f"; renderer CPU {error.cpu:.2f} cores over {error.window or 3:.0f} s"
    else:
        kind, severity = "game crashed or closed", "S1"
    return [{"severity": severity, "kind": kind, "detail": detail, "scenario": name, "url": None}]


def _perf_checks(expect, stats):
    checks = []
    if expect.get("min_fps") is not None and stats:
        low = stats["fps_p10"]
        checks.append({"check": f"frame rate held: 90% of samples at or above {expect['min_fps']} fps",
                       "ok": low >= float(expect["min_fps"]), "detail": f"10th percentile {low} fps"})
    if expect.get("max_memory_growth_mb") is not None and stats:
        grew = stats["memory_growth_mb"]
        checks.append({"check": f"memory grew at most {expect['max_memory_growth_mb']} MB", "ok":
                       grew <= float(expect["max_memory_growth_mb"]), "detail": f"grew {grew} MB"})
    return checks


def _until_check(until, stop, stats, obs):
    met = stop == "reached"
    return {"check": f"reached {_until_text(until)}", "ok": met, "detail": None if met else
            f"not by {stats.get('seconds', 0):.0f} s" + (" (game over first)" if stop == "game_over" else "")
            + ": " + ", ".join(f"{k} was {_shown(_until_value(obs, k))}" for k in until)}


def _until_value(obs, key):
    """An `until` key, read from the game's state, or else from the look itself (the screen is not always state)."""
    state = obs.get("state") or {}
    return state[key] if key in state else obs.get(key)


def _until_text(until):
    return ", ".join(f"{k} {v.strip()}" if isinstance(v, str) and re.match(r"\s*(>=|<=|!=|==|>|<)", v)
                     else f"{k} = {_shown(v)}" for k, v in until.items())


def _shown(value):
    return value if isinstance(value, str) else json.dumps(value)


def _stats(timeline):
    if not timeline:
        return {}
    fps = sorted(x["fps"] or 0 for x in timeline)
    frame = sorted(x["frame_ms"] or 0 for x in timeline)
    mem = [x["memory_mb"] or 0 for x in timeline]
    last = timeline[-1]
    return {"seconds": last["t"], "samples": len(timeline), "fps_min": fps[0], "fps_p10": fps[len(fps) // 10],
            "fps_median": fps[len(fps) // 2], "frame_ms_p95": frame[min(len(frame) - 1, int(len(frame) * 0.95))],
            "memory_start_mb": mem[0], "memory_peak_mb": max(mem), "memory_end_mb": mem[-1],
            "memory_growth_mb": round(mem[-1] - mem[0], 1),
            **{f"end_{k}": last.get(k) for k in TIMELINE_KEYS if k in last}}


def _step_result(name, stop, checks, reason=None, **extra):
    outcome, why = verdict.classify(stop, checks, has_checks=bool(checks), stop_detail=reason)
    return {"name": name, "outcome": outcome, "reason": why, "stop": stop, "checks": checks, "findings": [],
            "screens": [], **extra}


def js_step(game, *, name, expression, emit=None):
    """A suite's `js:` step: run an expression in the game's page (a promise is awaited) and record its value. An
    error the script schedules (setTimeout(() => { throw ... })) reaches the page as uncaught, like a real one."""
    run = getattr(game, "run_js", None)
    if run is None:
        return _step_result(name, "browser_error", [], "js steps need an Electron app (a page to run the script in)")
    _step(emit, name, None, f"js {expression[:80]}")
    errors = getattr(game, "errors", [])
    before = len(errors)
    try:
        value = run(expression)
    except NativeError as e:
        if not str(e).startswith("page script failed"):
            return _step_result(name, "browser_error", [], str(e))
        return _step_result(name, "reached", [{"check": "the script ran", "ok": False, "detail": str(e)[:300]}])
    shown = value if isinstance(value, (int, float, bool, type(None))) else str(value)[:500]
    time.sleep(0.5)  # an error the script scheduled lands now: recorded, so a probe can be seen to have fired
    return _step_result(name, "reached", [{"check": "the script ran", "ok": True, "detail": None}], js_result=shown,
                        page_errors=list(getattr(game, "errors", errors)[before:])[:10])


def pad_step(game, *, name, value, expect=None, ledger=None, run_dir=None, shots=True, emit=None, looks_folder=None):
    """A suite's `pad:` step (Electron): buttons, a stick or a trigger on the virtual pad (pad.py), then the step's
    `expect` checks, if it has any (with the usual grace for the game to answer the input)."""
    from . import pad as pad_mod

    use = getattr(game, "use_pad", None)
    if use is None:
        return _step_result(name, "browser_error", [], "pad steps need an Electron app (a page to read the pad in)")
    said = pad_mod.describe(value)
    _step(emit, name, None, said)
    try:
        use()
        for frame in pad_mod.plan(value):
            game.run_js(pad_mod.set_js(frame))
            if frame["ms"]:
                time.sleep(frame["ms"] / 1000)
    except NativeError as e:
        if not str(e).startswith("page script failed"):
            return _step_result(name, "browser_error", [], str(e))
        return _step_result(name, "reached", [{"check": "the pad input was sent", "says": said, "ok": False,
                                                "detail": str(e)[:300]}])
    sent = {"check": "the pad input was sent", "says": said, "ok": True, "detail": None}
    if not expect:
        return _step_result(name, "reached", [sent])
    return play(game, name=name, goal=None, expect=expect, budget={"actions": 0, "seconds": 0}, ledger=ledger,
                run_dir=run_dir, shots=shots, emit=emit, prior=[sent], looks_folder=looks_folder)


def check_pad(steps):
    """A suite's `pad:` steps, checked when it loads (raises NativeError): buttons, sticks and triggers that exist,
    within their bounds (pad.plan)."""
    from . import pad as pad_mod

    for i, step in enumerate(steps):
        if isinstance(step, dict) and step.get("pad") is not None:
            try:
                pad_mod.plan(step["pad"])
            except ValueError as e:
                raise NativeError(f"step {step.get('name') or f'step {i + 1}'!r}: pad: {e}") from None


def crash_step(game, *, name, emit=None):
    """A suite's `crash_renderer:` step: crash the game's page renderer on purpose (a crash-report proof). It passes
    when the renderer is gone and the app's main process runs on."""
    crash = getattr(game, "crash_renderer", None)
    if crash is None:
        return _step_result(name, "browser_error", [], "crash_renderer needs an Electron app (a renderer to crash)")
    _step(emit, name, None, "crashing the renderer (Page.crash)")
    alive = crash()
    gone = bool(getattr(game, "renderer_gone", False))
    return _step_result(name, "reached", [
        {"check": "the renderer crashed", "ok": gone, "detail": None if gone else "the page still answers"},
        {"check": "the app is still running", "ok": alive, "detail": None if alive else "the app exited"}])


def idle_for(game, *, name, seconds, emit=None, every=10.0, watch=None, look=0.5):
    """No input for `seconds` while the game runs on its own (a release build has no bot for a `play` step); it must
    keep answering. After a crash_renderer step there is no page to ask: the app's process must stay up instead.
    watch: the step's `before:` checks, for its `lasted:`. QAJev looks every `look` seconds and records the last time
    they held and the first time they did not. -> {"idled_s", "look_gap_s" (the longest gap between two looks: a
    loaded machine stretches it), "held": [last seen holding, first seen not holding or None]}, or the step's harness
    result (with "outcome") when the game stopped (crashed or closed)."""
    started = told = last = time.monotonic()
    gone = getattr(game, "renderer_gone", False)
    gap, held = 0.0, [0.0, None]
    while (left := seconds - (time.monotonic() - started)) > 0:
        time.sleep(min(look if watch else 1.0, left))
        try:
            if gone:
                if game.proc.poll() is not None:
                    raise NativeError(f"the app exited (code {game.proc.poll()})")
            else:
                obs = game.observe()
                if watch and held[1] is None:
                    at = round(time.monotonic() - started, 2)
                    if verdict.all_ok(native_checks({**watch, "no_errors": False}, obs, [])):
                        held[0] = at
                    else:
                        held[1] = at
        except NativeError as e:
            waited = time.monotonic() - started
            return {"name": name, "outcome": "harness", "stop": "browser_error", "checks": [], "screens": [],
                    "findings": [{"severity": "S1", "kind": "game crashed or closed", "detail": str(e)[:200],
                                  "scenario": name, "url": None}],
                    "reason": f"the game stopped answering after {waited:.0f} s of {seconds:.0f} s idle: {e}"}
        now = time.monotonic()
        gap, last = max(gap, now - last), now
        if now - told >= every:
            told = now
            _step(emit, name, None, f"idle {told - started:.0f} of {seconds:.0f} s, no input")
    return {"idled_s": round(time.monotonic() - started, 2), "look_gap_s": round(gap, 2),
            **({"held": held} if watch else {})}


def _window_text(window):
    lo, hi = window.get("min"), window.get("max")
    return f"{lo} to {hi} s" if lo is not None and hi is not None else f"at least {lo} s" if lo is not None \
        else f"at most {hi} s"


def before_names(before):
    """The checks a `before:` makes, as they are named (screen is X, game shows 'Y', state k v)."""
    return [c["check"] for c in native_checks({**before, "no_errors": False}, {}, [])]


def lasted_words(before, window):
    """A `lasted:` check's name and plain words, the same in the plan and in the result."""
    from .plan import words

    names = before_names(before)
    return {"check": f"lasted: {' and '.join(names)} held {_window_text(window)}",
            "says": f"with no input, {' and '.join(words({'check': n}) or n for n in names)} for "
                    f"{_window_text(window)}"}


def lasted_check(before, window, measured):
    """A step's `lasted: {min, max}`: how long its `before:` state held once QAJev stopped touching the game (a
    cutscene that plays out, a timer that runs). The time is known only between two looks: the last one that saw it
    hold and the first that did not. Inside the window at both ends: ok; outside at both: not ok; one end each way:
    the machine was too slow to tell, so the check broke (harness, not the game's fail)."""
    check = lasted_words(before, window)
    lo =0.0 if window.get("min") is None else float(window["min"])
    hi = float("inf") if window.get("max") is None else float(window["max"])
    seen, gone = measured["held"]
    early, late = seen, float("inf") if gone is None else gone  # it ended somewhere in [early, late]
    span = f"still held after {seen:.1f} s" if gone is None else f"ended between {seen:.1f} and {gone:.1f} s"
    if lo <= early and late <= hi:
        return {**check, "ok": True, "detail": f"{span}; QAJev looked at most {measured['look_gap_s']:.1f} s apart"}
    if late < lo or early > hi:
        return {**check, "ok": False, "detail": f"{span}; QAJev looked at most {measured['look_gap_s']:.1f} s apart"}
    return {**check, "ok": False, "broke": True,
            "detail": f"{span}: the machine was too slow to tell whether that is {_window_text(window)} (looks up to "
                      f"{measured['look_gap_s']:.1f} s apart)"}


def check_window(steps):
    """A suite's `before:` and `lasted:`, checked when it loads (raises NativeError). before: the state a step starts
    from (screen, text, state), not on a relaunch (the game starts again). lasted: only with `before:` and `idle:`,
    a min and/or max in seconds, min <= max, and the idle longer than the max (else "still held" says nothing)."""
    for i, step in enumerate(steps):
        if not isinstance(step, dict):
            continue
        name = step.get("name") or f"step {i + 1}"
        before, window = step.get("before"), step.get("lasted")
        if before is not None:
            if not isinstance(before, dict) or not before or set(before) - {"screen", "text", "state"}:
                raise NativeError(f"step {name!r}: before: takes screen, text and state (the state the step starts "
                                  f"from), not {before!r}")
            if step.get("relaunch"):
                raise NativeError(f"step {name!r}: before: cannot go on a relaunch step (the game starts again)")
        if window is None:
            continue
        if not isinstance(window, dict) or not window or set(window) - {"min", "max"} or not all(
                isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 for v in window.values()):
            raise NativeError(f"step {name!r}: lasted: takes min and/or max in seconds, not {window!r}")
        if before is None or not step.get("idle"):
            raise NativeError(f"step {name!r}: lasted: measures how long the step's before: state holds while it "
                              "idles; it needs before: and idle:")
        if window.get("min") is not None and window.get("max") is not None and window["min"] > window["max"]:
            raise NativeError(f"step {name!r}: lasted: min {window['min']} is more than max {window['max']}")
        if window.get("max") is not None and float(step["idle"]) <= window["max"]:
            raise NativeError(f"step {name!r}: idle: {step['idle']} must be longer than lasted: max {window['max']}, "
                              "or QAJev cannot see it end in time")


def _answers(game):
    """Is the game or device still there? A failed tap or launch is not a lost device."""
    try:
        game.observe()
        return True
    except NativeError:
        return False


def relaunch_step(game, step, *, name, ledger, run_dir, shots, emit, vision=False, looks_folder=None):
    """A `relaunch:` step: quit the game and start it again on the same save folder (save, relaunch, Continue);
    then the step's goal and checks, if it has any."""
    if callable(emit):
        emit({"event": "start", "scenario": name})
    spent = ledger.spent()
    again = getattr(game, "relaunch", None)
    if again is None:
        return _step_result(name, "browser_error", [], "relaunch needs a Godot game")
    _step(emit, name, ledger, "relaunching on the same saves")
    try:
        again()
    except NativeError as e:
        return _step_result(name, "browser_error", [], f"the game did not start again: {e}")
    started = {"check": "the game started again on the same saves", "ok": True, "detail": None}
    if step.get("goal") or step.get("expect"):
        with contextlib.suppress(NativeError):
            game.call(op="pilot", on=False)
        r = play(game, name=name, goal=step.get("goal"), expect=step.get("expect") or {}, stop_at_end=stop_at_end(step),
                 budget={"actions": 20, "seconds": 90, **(step.get("budget") or {})}, ledger=ledger,
                 run_dir=run_dir, shots=shots, emit=emit, vision=bool(step.get("vision", vision)),
                 looks_folder=looks_folder)
        r["checks"] = [started, *r.get("checks", [])]
    else:
        r = _step_result(name, "reached", [started])
    r["cost_usd"] = round(ledger.spent() - spent, 5)
    return r


def select_steps(steps, only):
    """--only NAME: the named steps of a session, plus the steps they name in `depends_on` and every `setup: true`
    step (a launch check, a seeded save), in the suite's order. Steps keep their names, numbered as in the full
    suite, so a report and a rerun say the same thing."""
    names = [s.get("name") or f"step {i + 1}" for i, s in enumerate(steps)]
    by_name = dict(zip(names, steps))
    missing = [n for n in only if n not in by_name]
    if missing:
        raise NativeError(f"no step named {missing}; the suite has {names}")
    keep, todo = set(), list(only)
    while todo:
        name = todo.pop()
        if name in keep:
            continue
        keep.add(name)
        needs = [*(by_name[name].get("depends_on") or []), *(by_name[name].get("judged_by") or [])]
        unknown = [n for n in needs if n not in by_name]
        if unknown:
            raise NativeError(f"step {name!r} depends on {unknown}, which the suite does not have")
        todo.extend(needs)
    return [{**s, "name": n} for n, s in zip(names, steps) if n in keep or s.get("setup")]


def check_judged_by(steps):
    """`judged_by:` on a goal step: the later steps whose verdict proves it (im-him's template, SideGame1, 7 Oct:
    Jev does what the scenario asks, then js steps judge the scenario; Jev's step has no end state of its own).
    Each name must be a later step of the suite, never the step itself or an earlier one. -> the steps; NativeError
    when a suite says otherwise, before anything runs."""
    names = [(s.get("name") if isinstance(s, dict) else None) or f"step {i + 1}" for i, s in enumerate(steps)]
    for i, step in enumerate(steps):
        if not isinstance(step, dict) or step.get("judged_by") is None:
            continue
        judges = [step["judged_by"]] if isinstance(step["judged_by"], str) else step["judged_by"]
        if not isinstance(judges, list) or not judges or not all(isinstance(j, str) and j for j in judges):
            raise NativeError(f"step {names[i]!r}: judged_by needs the names of the later steps that judge it")
        if not step.get("goal"):
            raise NativeError(f"step {names[i]!r}: judged_by goes on a goal step (Jev acts; later steps judge it)")
        for judge in judges:
            if judge == names[i]:
                raise NativeError(f"step {names[i]!r} cannot judge itself")
            if judge not in names:
                raise NativeError(f"step {names[i]!r} is judged by {judge!r}, which the suite does not have")
            if names.index(judge) < i:
                raise NativeError(f"step {names[i]!r} is judged by {judge!r}, an earlier step: a judge runs after the "
                                  "step it judges")
        step["judged_by"] = judges
    return steps


def judged_words(judges):
    return f"judged by: {', '.join(judges)}"


def _judge(results, steps):
    """Settle each `judged_by` step from its judges, once they have run. It passes only when Jev acted (a DONE with
    no action proves nothing) and every judge passed. A judge that did not pass leaves it unverified, not failed:
    the judge's own result already counts what went wrong (a fail gates FAIL by itself), and it cannot tell Jev's
    part from the product's. A step that failed its own checks, got stuck or broke keeps that outcome."""
    by_name = {r["name"]: r for r in results}
    for i, step in enumerate(steps):
        judges = step.get("judged_by") if isinstance(step, dict) else None
        if not judges:
            continue
        r = by_name.get(step.get("name") or f"step {i + 1}")
        if r is None:
            continue
        said = judged_words(judges)
        r["judged_by"] = judges
        if r.get("outcome") not in ("pass", "unverified"):
            if said not in (r.get("reason") or ""):
                r["reason"] = f"{r.get('reason')}; {said}"
            continue
        verdicts = [(j, (by_name.get(j) or {}).get("outcome", "not run")) for j in judges]
        if not ((r.get("jev") or {}).get("actions") or 0):
            ok, reason = False, f"Jev took no action, so its judges cannot vouch for it; {said}"
        elif all(o == "pass" for _, o in verdicts):
            ok, reason = True, f"{said} (all passed after Jev acted)"
        else:
            missed = ", ".join(f"{j} {o}" for j, o in verdicts if o != "pass")
            ok, reason = False, f"{said}; not proven: {missed} (their own results say what went wrong)"
        r.update(outcome="pass" if ok else "unverified", reason=reason)
        proves = f"Jev acted, and the later steps {', '.join(judges)} passed"
        r["checks"] = [*(c for c in r.get("checks") or [] if c.get("check") != said),
                       {"check": said, "ok": ok, "detail": None if ok else reason,
                                                   "says": proves}]


def _with_about(results, steps):
    """Each step's `about` (what it proves) on its result, skipped steps too."""
    abouts = {step.get("name") or f"step {i + 1}": step["about"] for i, step in enumerate(steps) if step.get("about")}
    for r in results:
        if abouts.get(r["name"]):
            r.setdefault("about", abouts[r["name"]])


def _before(game, step, name):
    """A step's `before:`: the state it must start from, checked before it does anything (a cutscene that never
    opened must not pass as one that played out). -> (its ticked checks, None), or ([], the step's result when the
    state did not hold: a fail, and the step did not run)."""
    if not step.get("before"):
        return [], None
    try:
        obs = game.observe()
    except NativeError as e:
        return [], _step_result(name, "browser_error", [], f"could not read the game before the step: {e}")
    start = [{**c, "check": f"at the start: {c['check']}"}
             for c in native_checks({**step["before"], "no_errors": False}, obs, [])]
    if verdict.all_ok(start):
        return start, None
    r = _step_result(name, "checked", start)
    r["reason"] += "; the step did not run"
    return [], r


def run_session(game, steps, *, ledger, run_dir, shots=True, emit=None, vision=False, looks_folder=None):
    """Several steps in one game session, in order: `goal` steps (Jev on the UI) and `play` steps (real-time
    play). A step that loses the game ends the session; the rest are skipped."""
    check_looks(steps, looks_folder)
    check_overlay_limit(steps)  # also when a caller skipped the CLI's load checks: never a run past its bounds
    results = []
    unopened = None  # an app or page that would not open: the steps that use it are skipped until the next open
    fresh = 0  # where the current launch's steps begin: a relaunch revives a game an earlier step closed or lost
    problems = set()  # the game's problems already reported this launch (play_for's `seen`)
    for i, step in enumerate(steps):
        name = step.get("name") or f"step {i + 1}"
        if step.get("skip"):
            r = {"name": name, "outcome": "skipped", "reason": step["skip"], "checks": [], "findings": [],
                 "screens": []}
            results.append(r)
            if callable(emit):
                emit({"event": "scenario", "result": r})
            continue
        if step.get("relaunch"):
            r = relaunch_step(game, step, name=name, ledger=ledger, run_dir=run_dir, shots=shots, emit=emit,
                              vision=vision, looks_folder=looks_folder)
            if r.get("stop") != "browser_error":
                fresh = len(results)
                problems = set()  # a new process: its watchdog starts again, and so do its problems
            _crash_grade(game, r)
            _track_output(game, r, check_errors=(step.get("expect") or {}).get("no_errors", True))
            results.append(r)
            if callable(emit):
                emit({"event": "scenario", "result": r})
            continue
        if step.get("open"):
            unopened = None
        elif unopened:
            results.append({"name": name, "outcome": "skipped", "reason": f"{unopened} did not open",
                            "checks": [], "findings": [], "screens": []})
            continue
        if any(r.get("closed") for r in results[fresh:]):
            results.append({"name": name, "outcome": "skipped", "reason": "the game was closed by an earlier step",
                            "checks": [], "findings": [], "screens": []})
            continue
        if getattr(game, "renderer_gone", False) and not step.get("idle"):  # only waiting makes sense now
            results.append({"name": name, "outcome": "skipped", "checks": [], "findings": [], "screens": [],
                            "reason": "the game's renderer was crashed by an earlier step"})
            continue
        if results[fresh:] and results[-1].get("stop") == "browser_error" and not _answers(game):
            results.append({"name": name, "outcome": "skipped", "reason": "the game was lost in an earlier step",
                            "checks": [], "findings": [], "screens": []})
            continue
        if callable(emit):
            emit({"event": "start", "scenario": name})
        spent = ledger.spent()
        if step.get("open"):  # mobile: switch to another app or page on the same device first
            try:
                game.call(op="open", target=step["open"])
            except NativeError as e:
                r = {"name": name, "outcome": "harness", "stop": "browser_error", "checks": [], "findings": [],
                     "screens": [], "reason": f"could not open {step['open']}: {e}"}
                unopened = step["open"]
                results.append(r)
                if callable(emit):
                    emit({"event": "scenario", "result": r})
                continue
        began = time.monotonic()
        start, refused = _before(game, step, name)
        if refused:
            r = refused
        elif step.get("handoff") is not None:  # a person's step (a personal sign-in): QAJev only watches
            from .handoff import handoff_step

            r = handoff_step(game, name=name, spec=step["handoff"], emit=emit)
        elif step.get("open_url") is not None:  # a page the app opened, checked in QAJev's own Chrome
            from .openurl import open_url_step

            r = open_url_step(game, name=name, spec=step["open_url"], about=step.get("about"), run_dir=run_dir,
                              emit=emit)
        elif step.get("keys") is not None:  # real macOS keys through qajev-keys (a QAJev Cloud Mac)
            from .mackeys import keys_step

            r = keys_step(game, name=name, value=step["keys"], expect=step.get("expect"), ledger=ledger,
                          run_dir=run_dir, shots=shots, emit=emit, looks_folder=looks_folder)
        elif step.get("js") is not None:
            r = js_step(game, name=name, expression=str(step["js"]), emit=emit)
        elif step.get("pad") is not None:
            r = pad_step(game, name=name, value=step["pad"], expect=step.get("expect"), ledger=ledger,
                         run_dir=run_dir, shots=shots, emit=emit, looks_folder=looks_folder)
        elif step.get("crash_renderer"):
            r = crash_step(game, name=name, emit=emit)
        elif step.get("idle") and getattr(game, "renderer_gone", False):
            if (step.get("expect") or {}).get("looks"):
                r = _step_result(name, "browser_error", [], "looks cannot judge a renderer that is gone")
            else:
                idled = idle_for(game, name=name, seconds=float(step["idle"]), emit=emit)
                r = idled if "outcome" in idled else _step_result(
                    name, "reached", [{"check": "the app kept running", "ok": True, "detail": None}],
                    idled_s=idled["idled_s"])
        elif step.get("play"):
            p = step["play"]
            r = play_for(game, name=name, seconds=float(p.get("seconds", 60)), until=p.get("until"),
                         until_optional=bool(p.get("until_optional")), decide=p.get("decide"),
                         expect=step.get("expect"), ledger=ledger, run_dir=run_dir, shots=shots, emit=emit,
                         strict_decisions=bool(p.get("strict_decisions")), vision=bool(step.get("vision", vision)),
                         overlay_limit=overlay_limit_of(p), seen=problems, looks_folder=looks_folder)
        else:
            with contextlib.suppress(NativeError):  # Jev has the controls: a game's bot would undo its moves
                game.call(op="pilot", on=False)
            budget = {"actions": 20, "seconds": 90, **(step.get("budget") or {})}
            # idle: the game runs untouched for that long first (then the step's goal, if any, and its checks)
            window = step.get("lasted")
            idled = step.get("idle") and idle_for(game, name=name, seconds=float(step["idle"]), emit=emit,
                                                  watch=step.get("before") if window else None)
            if idled and "outcome" in idled:
                r = idled
            else:
                prior = [*start, *([lasted_check(step["before"], window, idled)] if window and idled else [])]
                # a measured window is judged now: no grace for the checks after it to come true later
                r = play(game, name=name, goal=step.get("goal"), expect=step.get("expect") or {}, budget=budget,
                         ledger=ledger, run_dir=run_dir, shots=shots, emit=emit, wait=0.0 if window else 10.0,
                         vision=bool(step.get("vision", vision)), stop_at_end=stop_at_end(step), prior=prior,
                         looks_folder=looks_folder)
                start = []  # judged inside play
                if idled:
                    r.update(idled_s=idled["idled_s"], **({"look_gap_s": idled["look_gap_s"]} if window else {}))
        if start and r.get("checks") is not None:  # a step that passed its before: shows it held
            r["checks"] = [*start, *r["checks"]]
        if r.get("idled_s") is not None:  # the step's time includes its idle (it was 0 s after a 45 s idle)
            r["seconds"] = round(time.monotonic() - began, 2)
        r["cost_usd"] = round(ledger.spent() - spent, 5)
        _crash_grade(game, r)
        _track_output(game, r, check_errors=(step.get("expect") or {}).get("no_errors", True))
        results.append(r)
        if callable(emit):
            emit({"event": "scenario", "result": r})
    _judge(results, steps)
    _with_about(results, steps)
    return results
