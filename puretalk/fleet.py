"""Runs any number of bots from one configuration file (bots.toml):

    puretalk bots run              start every bot in ./bots.toml, and keep them running
    puretalk bots list             the bots in the store
    puretalk bots add hangman      add one to bots.toml
    puretalk bots check            is bots.toml right?

Each bot is its own process: one that crashes is restarted and never takes the others
down. Save bots.toml while it runs and only the bots you changed restart.
"""

import argparse
import importlib.metadata
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

try:
    import tomllib
except ImportError:  # Python < 3.11
    import tomli as tomllib  # type: ignore

from . import config as cli_config
from .bot import _explain, _load_tokens, _save_token
from .client import PureTalkError, device_login, request

ENTRY_KEYS = {"use", "file", "name", "token", "rooms", "args", "env", "requires", "enabled"}
TOP_KEYS = {"url", "bots"}
POLL_SECONDS = 2
STOP_SECONDS = 8
BACKOFF_MAX = 300
HEALTHY_SECONDS = 300  # up this long: the next crash restarts quickly again

STARTER = '''# Your bots. Add one, save, and it starts: https://puretalk.chat/bot-store/
#
# [bots.hangman]
# rooms = ["global_sfw_lounge"]
'''


class ConfigError(Exception):
    pass


def store_root() -> Path:
    """The folder with store/ and the bots' files."""
    if os.environ.get("PURETALK_STORE"):
        return Path(os.environ["PURETALK_STORE"])
    here = Path(__file__).resolve().parents[1]
    return here if (here / "store").is_dir() else Path.cwd()


def load_store(root: Optional[Path] = None) -> Dict[str, dict]:
    root = root or store_root()
    store = {}
    for path in sorted((root / "store").glob("*.toml")):
        with open(path, "rb") as f:
            store[path.stem] = tomllib.load(f)
    return store


def _strings(value, what: str) -> List[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise ConfigError(f"{what} must be a list of texts, like [\"a\", \"b\"]")
    return value


def _missing_setting(manifest: dict, entry: dict) -> Optional[str]:
    """A required setting of a store bot that isn't filled in."""
    for s in manifest.get("settings", []):
        if not s.get("required"):
            continue
        example = tomllib.loads(s["line"])
        for key, value in example.get("env", {}).items():
            if entry.get("env", {}).get(key, "") in ("", value):
                return f"needs env.{key}: {s['help']}"
        if "args" in example and not entry.get("args"):
            return f"needs {s['line']}: {s['help']}"
    return None


def load_config(path: Path, store: Optional[Dict[str, dict]] = None):
    """Reads bots.toml. Returns (url, {id: spec}); raises ConfigError saying what to fix."""
    store = load_store() if store is None else store
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path.name}: {e}") from None
    except UnicodeDecodeError:
        raise ConfigError(f"{path.name} isn't a UTF-8 text file") from None
    unknown = set(data) - TOP_KEYS
    if unknown:
        raise ConfigError(f"unknown setting {', '.join(sorted(unknown))}; bots go in [bots.<name>] sections, and url at the very top")
    url = str(data.get("url") or os.environ.get("PURETALK_URL") or cli_config.DEFAULT_URL).rstrip("/")
    if not re.match(r"https?://[^/]+$", url):
        raise ConfigError(f"url must be a server's address like {cli_config.DEFAULT_URL}")

    base = path.resolve().parent
    bots: Dict[str, dict] = {}
    names: Dict[str, str] = {}
    entries = data.get("bots", {})
    if not isinstance(entries, dict):
        raise ConfigError("write each bot as a [bots.<name>] section")
    for bot_id, entry in entries.items():
        where = f"[bots.{bot_id}]"
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", bot_id):
            raise ConfigError(f"{where}: use letters, digits, - and _ only")
        if not isinstance(entry, dict):
            raise ConfigError(f"{where} must be a section")
        unknown = set(entry) - ENTRY_KEYS
        if unknown:
            raise ConfigError(f"{where}: unknown setting {', '.join(sorted(unknown))} (there are: {', '.join(sorted(ENTRY_KEYS))})")
        if entry.get("enabled") is False:
            continue

        manifest: dict = {}
        if entry.get("file"):
            file = (base / entry["file"]).resolve()
        else:
            use = entry.get("use", bot_id)
            if use not in store:
                raise ConfigError(f"{where}: no bot called {use!r} in the store (`list` shows them); your own bot needs file = \"./mybot.py\"")
            manifest = store[use]
            file = (store_root() / manifest["file"]).resolve()
        if not file.is_file():
            raise ConfigError(f"{where}: there is no file {file}")

        rooms = _strings(entry.get("rooms", []), f"{where} rooms")
        if len(rooms) > 1 and manifest.get("rooms") == "one":
            raise ConfigError(f"{where}: this bot works in one room at a time. For more, add a second section with use = \"{entry.get('use', bot_id)}\" and its own name")
        env = entry.get("env", {})
        if not isinstance(env, dict) or any(isinstance(v, (dict, list)) for v in env.values()):
            raise ConfigError(f"{where}: env must be simple values, like env.API_KEY = \"...\"")
        missing = _missing_setting(manifest, entry)
        if missing:
            raise ConfigError(f"{where} {missing}")

        name = str(entry.get("name") or manifest.get("bot_name") or bot_id)
        if name.lower() in names:
            raise ConfigError(f"{where} and [bots.{names[name.lower()]}] are both called {name!r}: give one another name = \"...\"")
        names[name.lower()] = bot_id
        bots[bot_id] = {
            "name": name,
            "file": str(file),
            "token": str(entry.get("token") or ""),
            "rooms": rooms,
            "roomless": entry.get("rooms") == [],  # left out: the bot's usual rooms
            # ./file means next to bots.toml, whatever folder the bot runs in
            "args": [str(base / a) if a.startswith("./") else a for a in _strings(entry.get("args", []), f"{where} args")],
            "env": {k: ("1" if v is True else "0" if v is False else str(v)) for k, v in env.items()},
            "requires": _strings(entry.get("requires", manifest.get("requires", [])), f"{where} requires"),
        }
    return url, bots


def clashes(bots: Dict[str, dict]) -> List[str]:
    """Bots in the same room that answer the same command: both would react."""
    seen: Dict[tuple, List[str]] = {}
    for bot_id, spec in bots.items():
        source = Path(spec["file"]).read_text(encoding="utf-8", errors="replace")
        commands = {c for args in re.findall(r"@bot\.command\(([^)]*)\)", source) for c in re.findall(r"[\"']([\w-]+)[\"']", args)}
        for room in spec["rooms"]:
            for c in commands:
                seen.setdefault((room, c), []).append(bot_id)
    pairs: Dict[tuple, set] = {}
    for (_, c), ids in seen.items():
        if len(ids) > 1:
            pairs.setdefault(tuple(sorted(ids)), set()).add(f"!{c}")
    return [f"{' and '.join(ids)} share a room and both answer {', '.join(sorted(cs))}" for ids, cs in sorted(pairs.items())]


# -- packages ----------------------------------------------------------------------------


def missing_packages(requires: List[str], extra: Optional[Path] = None) -> List[str]:
    out = []
    for r in requires:
        name = re.match(r"[A-Za-z0-9._-]+", r)
        paths = {"path": [str(extra)] + sys.path} if extra else {}
        if not name or not any(True for _ in importlib.metadata.distributions(name=name.group(0), **paths)):
            out.append(r)
    return out


def pip_install(packages: List[str], target: Optional[Path] = None) -> bool:
    cmd = [sys.executable, "-m", "pip", "install", "--no-cache-dir", "--quiet", "--disable-pip-version-check"]
    if target:
        cmd += ["--upgrade", "--target", str(target)]
    return subprocess.run([*cmd, "--", *packages]).returncode == 0


# -- tokens ------------------------------------------------------------------------------


def create_tokens(url: str, names: List[str], say=print) -> Dict[str, str]:
    """Bot accounts for `names`: you approve once in the browser, for all of them."""
    say("")
    say(f"New bots to set up on {url}: {', '.join(names)}")
    login = device_login(
        url,
        client_name=f"Bots: {', '.join(names)}"[:60],
        on_code=lambda code, link: say(f"\n  1. Open {link}\n  2. Check the code is {code} and tap Allow\n\n  This makes the bot accounts (once). Waiting…\n"),
    )
    session = login["session_id"]
    tokens = {}
    try:
        mine = {(b.get("name") or "").lower(): b for b in request(url, "GET", "/api/bots", token=session).get("bots", [])}
        for name in names:
            try:
                if name.lower() in mine:
                    # Yours already, e.g. from another computer: the token there stops working.
                    token = request(url, "POST", f"/api/bots/{mine[name.lower()]['user_id']}/token", token=session)["token"]
                    say(f"{name}: got a new token (a copy of it running elsewhere is signed out)")
                else:
                    token = request(url, "POST", "/api/bots", {"name": name}, token=session)["token"]
                    say(f"{name}: account created")
                _save_token(url, name, token)
                tokens[name] = token
            except PureTalkError as e:
                say(_explain(str(e), name))
    finally:
        try:
            request(url, "POST", "/api/auth/logout", token=session)
        except PureTalkError:
            pass
    return tokens


# -- running -----------------------------------------------------------------------------


class Runner:
    """One bot's process: started, its output prefixed, restarted when it stops."""

    def __init__(self, bot_id: str, spec: dict, url: str, token: str, state: Path):
        self.id, self.spec, self.url, self.token = bot_id, spec, url, token
        self.dir = state / bot_id
        self.proc: Optional[subprocess.Popen] = None
        self.problem = ""  # why it stopped last, until it has been up for a while
        self._last_line = ""
        self._started = 0.0
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self.thread = threading.Thread(target=self._loop, daemon=True)

    def log(self, line: str) -> None:
        print(f"{self.id:<12} | {line}", flush=True)

    def start(self) -> "Runner":
        self.thread.start()
        return self

    def _env(self, packages: Path) -> Dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("PURETALK_")}
        env.update(self.spec["env"])
        env.update(
            PURETALK_URL=self.url,
            PURETALK_TOKEN=self.token,
            PURETALK_BOT_NAME=self.spec["name"],
            PURETALK_DATA=str(self.dir),
            BOT_NAME=self.spec["name"],
            PYTHONUNBUFFERED="1",
            PYTHONPATH=os.pathsep.join(p for p in [str(packages), str(Path(__file__).resolve().parents[1]), os.environ.get("PYTHONPATH", "")] if p),
        )
        if self.spec["rooms"]:
            env["PURETALK_ROOMS"] = ",".join(self.spec["rooms"])
        elif self.spec["roomless"]:
            env["PURETALK_ROOMS"] = "none"
        return env

    def _loop(self) -> None:
        delay = 5
        while not self._stop.is_set():
            self._started = started = time.monotonic()
            try:
                code = self._run_once()
            except Exception as e:  # e.g. the disk is full: say so and try again
                code = f"{e}"
            if self._stop.is_set():
                return
            if time.monotonic() - started > HEALTHY_SECONDS:
                delay = 5
            self.problem = self._last_line or str(code)
            self.log(f"stopped ({code}); starting again in {delay}s")
            self._stop.wait(delay)
            delay = min(delay * 2, BACKOFF_MAX)

    def _run_once(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        packages = self.dir / ".packages"
        missing = missing_packages(self.spec["requires"], packages)
        if missing:
            self.log(f"installing {', '.join(missing)}")
            if not pip_install(missing, packages):
                return "its packages couldn't be installed"
        with self._lock:
            if self._stop.is_set():
                return 0
            self.proc = subprocess.Popen(
                [sys.executable, "-u", self.spec["file"], *self.spec["args"]],
                cwd=self.dir,
                env=self._env(packages),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                start_new_session=True,  # Ctrl+C reaches the runner only, which stops the bots in order
            )
        for line in self.proc.stdout:  # type: ignore[union-attr]
            if line.strip():
                self._last_line = line.strip()
                self.log(line.rstrip("\n"))
        self.proc.stdout.close()  # type: ignore[union-attr]
        return f"exit code {self.proc.wait()}"

    def status(self) -> Dict[str, str]:
        up = bool(self.proc and self.proc.poll() is None)
        if up and time.monotonic() - self._started > 20:
            self.problem = ""
        return {"state": "running" if up and not self.problem else "starting" if up or not self.problem else "stopped", "error": self.problem[:200]}

    def ask_to_stop(self) -> None:
        with self._lock:
            self._stop.set()
            if self.proc and self.proc.poll() is None:
                self.proc.send_signal(signal.SIGINT)  # like Ctrl+C: bots clean up

    def wait_stopped(self) -> None:
        if self.proc:
            try:
                self.proc.wait(STOP_SECONDS)
            except subprocess.TimeoutExpired:
                self.proc.kill()


class Fleet:
    def __init__(self, path: Path, state: Path):
        self.path, self.state = path, state
        self.runners: Dict[str, Runner] = {}
        self.url = ""
        self.specs: Dict[str, dict] = {}
        self._seen = None
        self._setup: Optional[threading.Thread] = None
        self._refused: set = set()  # accounts that couldn't be made; tried again when bots.toml changes
        self._stop = threading.Event()

    def _token(self, spec: dict) -> str:
        return spec["token"] or _load_tokens().get(self.url, {}).get(spec["name"].lower(), "")

    def _stop_runners(self, ids: List[str]) -> None:
        gone = [self.runners.pop(i) for i in ids]
        for r in gone:
            r.ask_to_stop()
        for r in gone:
            r.wait_stopped()

    def reload(self) -> None:
        """Picks up a changed bots.toml. With a mistake in it, what runs keeps running."""
        try:
            st = self.path.stat()
            seen = (st.st_mtime_ns, st.st_size)
        except OSError:
            seen = None
        if seen == self._seen:
            return
        self._seen = seen
        if seen is None:
            print(f"{self.path} is gone; the bots keep running as they were", flush=True)
            return
        try:
            self.url, self.specs = load_config(self.path)
        except (ConfigError, OSError) as e:
            print(f"\nbots.toml has a mistake:\n  {e}\nFix it and save: it's read again by itself.\n", flush=True)
            return
        self._refused.clear()
        for c in clashes(self.specs):
            print(f"Note: {c}", flush=True)
        if not self.specs:
            print(f"No bots in {self.path} yet. Add one and save: https://puretalk.chat/bot-store/", flush=True)

    def sync(self) -> None:
        """Starts, restarts and stops bots until what runs is what bots.toml says."""
        wanted = {i: (spec, self._token(spec)) for i, spec in self.specs.items()}
        self._stop_runners([i for i, r in self.runners.items() if i not in wanted or (r.spec, r.token, r.url) != (*wanted[i], self.url)])
        waiting = []
        for bot_id, (spec, token) in wanted.items():
            if not token:
                waiting.append(spec["name"])
            elif bot_id not in self.runners:
                self.runners[bot_id] = Runner(bot_id, spec, self.url, token, self.state).start()
        waiting = [n for n in waiting if n not in self._refused]
        if waiting and not (self._setup and self._setup.is_alive()):
            self._setup = threading.Thread(target=self._create, args=(self.url, waiting), daemon=True)
            self._setup.start()

    def _create(self, url: str, names: List[str]) -> None:
        try:
            made = create_tokens(url, names, say=lambda s: print(s, flush=True))
            self._refused.update(n for n in names if n not in made)
        except (PureTalkError, OSError) as e:
            print(f"Setting up {', '.join(names)}: {e} Trying again.", flush=True)
            self._stop.wait(15)

    def run(self) -> None:
        for s in (signal.SIGTERM, signal.SIGINT):
            signal.signal(s, lambda *_: self._stop.set())
        while not self._stop.is_set():
            self.reload()
            self.sync()
            self._stop.wait(POLL_SECONDS)
        print("Stopping the bots…", flush=True)
        self._stop_runners(list(self.runners))


# -- set up in a server's admin panel ------------------------------------------------------


def store_settings(manifest: dict) -> Optional[List[dict]]:
    """What the admin can fill in, as {key, help, example, required}. A key is an environment
    variable or an option (--size). None: it needs a file, which only bots.toml can give it."""
    out = []
    for s in manifest.get("settings", []):
        line, base = tomllib.loads(s["line"]), {"help": s["help"], "required": bool(s.get("required"))}
        out += [{"key": k, "example": str(v), **base} for k, v in line.get("env", {}).items()]
        args = line.get("args", [])
        if any(a.startswith("./") for a in args):
            if s.get("required"):
                return None
            continue
        out += [{"key": k, "example": v, **base} for k, v in zip(args[::2], args[1::2]) if k.startswith("--")]
    return out


class StoreFleet(Fleet):
    """Runs what a server's admin picked in the admin panel (PURETALK_RUNNER_TOKEN or _FILE).

    The server only chooses among the bots in this image and fills in their settings. It is
    not trusted further than that: someone else's server can't make this run anything else.
    """

    SYNC_SECONDS = 10

    def __init__(self, url: str, state: Path, maximum: int = 6):
        super().__init__(state / "unused", state)
        self.url, self.max = url.rstrip("/"), maximum
        self.store = {i: (m, s) for i, m in load_store().items() if (s := store_settings(m)) is not None}
        self._next = 0.0
        self._said = ""

    def _say(self, text: str) -> None:
        if text != self._said:
            print(text, flush=True)
            self._said = text

    def _secret(self) -> str:
        if os.environ.get("PURETALK_RUNNER_TOKEN"):
            return os.environ["PURETALK_RUNNER_TOKEN"].strip()
        try:
            return Path(os.environ["PURETALK_RUNNER_TOKEN_FILE"]).read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def catalog(self) -> List[dict]:
        keep = ("name", "icon", "category", "tagline", "description", "bot_name", "commands")
        return [
            {"id": i, **{k: m[k] for k in keep if k in m}, "adult": bool(m.get("adult")), "one_room": m.get("rooms") == "one", "settings": settings}
            for i, (m, settings) in self.store.items()
        ]

    def _spec(self, bot: dict) -> dict:
        manifest, settings = self.store[bot["use"]]
        known = {s["key"] for s in settings}
        env, args = {}, []
        for key, value in bot["settings"].items():
            if key not in known or not isinstance(value, str) or "\0" in value:
                raise ValueError(f"setting {key!r}")
            if not key.startswith("--"):
                env[key] = value
            elif value.startswith("-"):
                raise ValueError(f"setting {key!r}")
            else:
                args += [key, value]
        rooms = bot["rooms"]
        if not isinstance(rooms, list) or not rooms or not all(isinstance(r, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", r) for r in rooms):
            raise ValueError("rooms")
        name, token = bot["name"], bot["token"]
        if not isinstance(name, str) or not re.fullmatch(r"[^\0\r\n]{1,64}", name) or not isinstance(token, str) or not re.fullmatch(r"bot_[0-9a-f]{20,}", token):
            raise ValueError("name or token")
        return {
            "name": name,
            "file": str((store_root() / manifest["file"]).resolve()),
            "token": token,
            "rooms": rooms,
            "roomless": False,
            "args": args,
            "env": env,
            "requires": manifest.get("requires", []),
        }

    def reload(self) -> None:
        if time.monotonic() < self._next:
            return
        self._next = time.monotonic() + self.SYNC_SECONDS
        secret = self._secret()
        if not secret:
            return self._say("Waiting for the server's token…")
        try:
            answer = request(
                self.url,
                "POST",
                "/api/bot-runner/sync",
                {"store": self.catalog(), "max": self.max, "status": {i: r.status() for i, r in self.runners.items()}},
                token=secret,
            )
            bots, known = answer["bots"], answer["known"]
        except (PureTalkError, OSError, ValueError, KeyError, TypeError) as e:
            return self._say(f"{self.url} doesn't answer ({e}); the bots keep running as they were")
        specs = {}
        for bot in bots[: self.max]:
            try:
                if not re.fullmatch(r"[a-f0-9]{16}", bot["id"]):
                    raise ValueError("id")
                specs[bot["id"]] = self._spec(bot)
            except (KeyError, TypeError, ValueError, AttributeError) as e:
                self._say(f"Left out a bot the server asked for: {e}")
        self.specs = specs
        self._say(f"{len(specs)} bot(s) on {self.url}" if specs else f"No bots yet: add some in the admin panel of {self.url} (Bots)")
        self._forget({i for i in known if isinstance(i, str)} | set(specs))

    def _forget(self, known: set) -> None:
        """Bots removed in the panel: their saved data goes too."""
        for folder in self.state.glob("*"):
            if re.fullmatch(r"[a-f0-9]{16}", folder.name) and folder.name not in known and folder.is_dir() and not folder.is_symlink():
                self._stop_runners([i for i in self.runners if i == folder.name])
                shutil.rmtree(folder, ignore_errors=True)

    def _token(self, spec: dict) -> str:
        return spec["token"]


# -- command line ------------------------------------------------------------------------


def snippet(bot_id: str, manifest: dict, room: str = "global_sfw_lounge") -> str:
    """The bots.toml section for a store bot."""
    lines = [f"[bots.{bot_id}]", f"rooms = [{json.dumps(room)}]"]
    for s in manifest.get("settings", []):
        lines += [f"# {s['help']}", s["line"] if s.get("required") else f"# {s['line']}"]
    return "\n".join(lines) + "\n"


def main(argv: Optional[List[str]] = None) -> None:
    p = argparse.ArgumentParser(prog="puretalk bots", description="Run many bots from one file.", formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    p.add_argument("--config", type=Path, default=Path(os.environ.get("PURETALK_BOTS_CONFIG", "bots.toml")))
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("run", help="start every bot in bots.toml (default)")
    sub.add_parser("list", help="the bots in the store")
    sub.add_parser("check", help="check bots.toml")
    ap = sub.add_parser("add", help="add a store bot to bots.toml")
    ap.add_argument("bot")
    ap.add_argument("--room", default="global_sfw_lounge")
    sub.add_parser("install", help="install every store bot's packages (used to build the image)")
    args = p.parse_args(argv)
    path: Path = args.config

    if args.cmd == "list":
        for bot_id, m in load_store().items():
            print(f"{bot_id:<12} {m['icon']} {m['tagline']}")
        return
    if args.cmd == "install":
        for bot_id, m in load_store().items():
            missing = missing_packages(m.get("requires", []))
            if missing and not pip_install(missing):
                print(f"{bot_id}: {', '.join(missing)} not available here; tried again when the bot starts")
        return
    if args.cmd == "add":
        store = load_store()
        if args.bot not in store:
            sys.exit(f"No bot called {args.bot!r}. There are: {', '.join(store)}")
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        if re.search(rf"^\s*\[bots\.{re.escape(args.bot)}\]", text, re.M):
            sys.exit(f"{path} already has [bots.{args.bot}]")
        text = f"{text.rstrip()}\n\n" if text.strip() else ""
        path.write_text(text + snippet(args.bot, store[args.bot], args.room), encoding="utf-8")
        print(f"Added to {path}:\n\n{snippet(args.bot, store[args.bot], args.room)}")
        return
    if args.cmd == "check":
        try:
            url, bots = load_config(path)
        except (ConfigError, OSError) as e:
            sys.exit(f"{e}")
        print(f"{path} is fine: {len(bots)} bot(s) on {url}")
        for bot_id, s in bots.items():
            print(f"  {bot_id}: {s['name']} in {', '.join(s['rooms']) or ('no room, only 1-on-1s' if s['roomless'] else 'its usual rooms')}")
        for c in clashes(bots):
            print(f"Note: {c}")
        return

    if os.environ.get("PURETALK_RUNNER_TOKEN") or os.environ.get("PURETALK_RUNNER_TOKEN_FILE"):
        state = path.resolve().parent / "state"
        state.mkdir(parents=True, exist_ok=True)
        url = os.environ.get("PURETALK_URL") or cli_config.DEFAULT_URL
        StoreFleet(url, state, int(os.environ.get("PURETALK_RUNNER_MAX") or 6)).run()
        return
    if not path.exists():
        path.write_text(STARTER, encoding="utf-8")
        print(f"Made {path.resolve()}")
    Fleet(path, path.resolve().parent / "state").run()


if __name__ == "__main__":
    main()
