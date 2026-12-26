"""Bot: the easy way to write a PureTalk bot.

    from puretalk import Bot

    bot = Bot("HangmanBot", room="global_sfw_lounge")

    @bot.command("hello")
    async def hello(msg, args):
        await msg.reply(f"Hi {msg.sender}!")

    bot.run()

The first run creates the bot account: it prints a link, you approve it in
your logged-in browser, and the bot's token is saved for next time.
"""

import asyncio
import inspect
import json
import os
from pathlib import Path
from typing import Awaitable, Callable, Dict, List, Optional

from . import config
from .client import Client, Message, PureTalkError, device_login, request

CommandHandler = Callable[[Message, str], Awaitable[None]]


def _tokens_path() -> Path:
    return config.config_path().with_name("bots.json")


def _load_tokens() -> dict:
    try:
        return json.loads(_tokens_path().read_text())
    except (OSError, ValueError):
        return {}


def _save_token(url: str, name: str, token: str) -> None:
    data = _load_tokens()
    data.setdefault(url, {})[name.lower()] = token
    path = _tokens_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def bot_token(name: str, url: Optional[str] = None) -> str:
    """The token for your bot `name`: from PURETALK_TOKEN, the saved ones, or by creating it.

    Creating it asks you to approve once in your logged-in browser; the token is
    then kept in ~/.config/puretalk/bots.json (readable by you only).
    """
    env_token = os.environ.get("PURETALK_TOKEN")
    if env_token:
        return env_token
    url = (url or os.environ.get("PURETALK_URL") or config.DEFAULT_URL).rstrip("/")
    saved = _load_tokens().get(url, {}).get(name.lower())
    if saved:
        return saved

    print(f"Setting up the bot account '{name}' on {url}.")
    login = device_login(
        url,
        client_name=f"Bot setup: {name}",
        on_code=lambda code, link: print(f"\n  1. Open {link}\n  2. Check the code is {code} and tap Allow\n\nWaiting…"),
    )
    session = login["session_id"]
    try:
        mine = request(url, "GET", "/api/bots", token=session).get("bots", [])
        existing = next((b for b in mine if (b.get("name") or "").lower() == name.lower()), None)
        if existing:  # you made it before (e.g. on another computer): get it a new token
            token = request(url, "POST", f"/api/bots/{existing['user_id']}/token", token=session)["token"]
        else:
            try:
                token = request(url, "POST", "/api/bots", {"name": name}, token=session)["token"]
            except PureTalkError as e:
                raise PureTalkError(_explain(str(e), name)) from None
    finally:
        try:
            request(url, "POST", "/api/auth/logout", token=session)  # that login was only for this
        except PureTalkError:
            pass
    _save_token(url, name, token)
    print(f"Bot '{name}' is ready (token saved in {_tokens_path()}).\n")
    return token


_SETUP_ERRORS = {
    "verify_first": "The account you approved with isn't verified yet. Confirm your email address "
    "(check your inbox for the PureTalk email), or log in with Google or Telegram, then run this again.",
    "limit_reached": "That account already has the most bots it can own. Delete one with /mybots in PureTalk, "
    "or reuse an existing bot's name.",
    "name_reserved": "That bot name is reserved. Pick another name.",
    "name_required": "The bot name must be at least 2 characters.",
    "bots_cannot_own_bots": "You approved while logged in as a bot. Log in with your own account and try again.",
}


def _explain(error: str, name: str) -> str:
    for code, text in _SETUP_ERRORS.items():
        if error.endswith(code):
            return f"Couldn't create the bot '{name}': {text} ({code})"
    return error


class Bot(Client):
    """A Client with commands, a room to sit in, timers and a plain run()."""

    def __init__(
        self,
        name: str,
        room: Optional[str] = "global_sfw_lounge",
        *,
        rooms: Optional[List[str]] = None,
        prefix: str = "!",
        url: Optional[str] = None,
        token: Optional[str] = None,
        debug: bool = False,
    ):
        # Set by `puretalk bots run` (fleet.py): bots.toml decides over what the code says.
        name = os.environ.get("PURETALK_BOT_NAME") or name
        env_rooms = os.environ.get("PURETALK_ROOMS", "")
        if env_rooms == "none":  # rooms = []: no room at all, only its owner's 1-on-1s
            room, rooms = None, None
        else:
            rooms = [r for r in env_rooms.split(",") if r] or rooms
        url = (url or os.environ.get("PURETALK_URL") or config.DEFAULT_URL).rstrip("/")
        super().__init__(url, token or bot_token(name, url), debug=debug)
        self.name = name
        # One room, or several at once (bots can be in many rooms; see msg.room_is_nsfw).
        self._roomless = env_rooms == "none"
        self.homes = list(rooms) if rooms else ([room] if room else [])
        self.home = self.homes[0] if self.homes else None
        self.prefix = prefix
        self.listen_to_bots = False  # set True to also get messages from other bots
        self._commands: Dict[str, CommandHandler] = {}
        self._chat: List[Callable[[Message], Awaitable[None]]] = []
        self._timers: List[tuple] = []
        self._startup: List[Callable[[], Awaitable[None]]] = []
        Client.on_message(self, self._dispatch)
        self._started = False
        Client.on_connect(self, self._rejoin_after_reconnect)
        # A folder for files the bot keeps (scores, saves).
        self.data_dir = Path(os.environ.get("PURETALK_DATA") or ".")
        self._private_words: Optional[dict] = None
        Client.on_connect(self, self._declare_private)

    # -- decorators ---------------------------------------------------------------

    def command(self, name: Optional[str] = None, *aliases: str):
        """`!name args`: calls fn(msg, args). Without a name, the function's name is used."""

        def register(fn: CommandHandler) -> CommandHandler:
            for n in (name or fn.__name__, *aliases):
                self._commands[n.lower()] = fn
            return fn

        return register

    def on_chat(self, fn):
        """Anything a person says where the bot is (not commands, not the bot itself)."""
        self._chat.append(fn)
        return fn

    def private_words(self, words, nsfw_words=()) -> None:
        """In 1-on-1 chats (yours, once you switch it on in /chatbots; everyone's if PureTalk's
        admin allows it) it only gets its commands, and these words when someone says them. nsfw_words count in 18+ chats only.
        Everything arrives like a message in a room; see msg.is_private."""
        self._private_words = {"words": list(words), "nsfw_words": list(nsfw_words)}

    async def _declare_private(self) -> None:
        if self._private_words is not None:
            await self._raw({"type": "private_triggers", "commands": list(self._commands), **self._private_words})

    def every(self, seconds: float):
        """Run fn() every `seconds` while the bot is up."""

        def register(fn):
            self._timers.append((seconds, fn))
            return fn

        return register

    def on_start(self, fn):
        """Run fn() once the bot is connected and in its room."""
        self._startup.append(fn)
        return fn

    # -- running -------------------------------------------------------------------

    def run(self) -> None:  # type: ignore[override]  (blocking; Client.run is the async one)
        """Connect, join the room and keep going until Ctrl+C."""
        try:
            asyncio.run(self._main())
        except KeyboardInterrupt:
            print("\nStopped.")

    async def _join_homes(self) -> None:
        if self._roomless:
            for r in self.rooms:  # where it sat before
                await self.leave_room(r)
            return
        if len(self.homes) > 1:
            for r in self.homes:
                try:
                    await self.join_also(r)
                except Exception as e:
                    print(f"[{self.name}] couldn't join {r}: {e!r}")
        elif self.home and self.room != self.home:
            await self.join(self.home)

    async def _rejoin_after_reconnect(self) -> None:
        """Back after a connection drop: into its rooms again if it was taken out meanwhile
        (e.g. away so long the server removed it)."""
        if not self._started:
            return  # the first connect: _main joins
        try:
            await self.fresh_state()
            await self._join_homes()
        except Exception as e:
            print(f"[{self.name}] couldn't rejoin its rooms after reconnecting: {e!r}")

    async def _main(self) -> None:
        await self.start()
        await self._join_homes()
        self._started = True
        where = "no room (only 1-on-1s: /chatbots)" if self._roomless else ", ".join(self.rooms) if len(self.homes) > 1 else (self.room or "no room")
        print(f"🤖 {self.name} is online in {where}. Commands: {', '.join(self.prefix + c for c in self._commands) or '-'}. Ctrl+C to stop.")
        for fn in self._startup:
            await fn()
        for seconds, fn in self._timers:
            asyncio.create_task(self._repeat(seconds, fn))
        await Client.run(self)

    async def _repeat(self, seconds: float, fn) -> None:
        while True:
            await asyncio.sleep(seconds)
            try:
                await fn()
            except Exception as e:  # keep the bot alive; show what went wrong
                print(f"[{self.name}] timer {fn.__name__} failed: {e!r}")

    async def _dispatch(self, msg: Message) -> None:
        if not msg.is_relay or msg.mine:
            return  # bot menus and notices, or our own messages
        if msg.from_bot and not self.listen_to_bots:
            return  # stops two bots answering each other forever
        text = msg.body.strip()
        try:
            if text.startswith(self.prefix):
                word, _, args = text[len(self.prefix):].partition(" ")
                fn = self._commands.get(word.lower())
                if fn:
                    await fn(msg, args.strip())
                    return
            for fn in self._chat:
                res = fn(msg)
                if inspect.isawaitable(res):
                    await res
        except Exception as e:
            print(f"[{self.name}] error handling {text!r}: {e!r}")
