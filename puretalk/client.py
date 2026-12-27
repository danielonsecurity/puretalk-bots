"""PureTalk client: the same WebSocket protocol as the web app.

    import asyncio
    from puretalk import Client

    bot = Client(token="bot_...")            # a bot token, or a CLI login

    @bot.on_message
    async def greet(msg):
        if msg.is_relay and "hello" in msg.body.lower():
            await msg.reply(f"hi {msg.sender}!")

    async def main():
        await bot.start()
        await bot.join("global_sfw_lounge")
        await bot.run()

    asyncio.run(main())
"""

from __future__ import annotations

import asyncio
import inspect
import html as _html
import json
import mimetypes
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional, Union

import websockets

from . import config

Handler = Callable[..., Optional[Awaitable[None]]]


try:
    from websockets.asyncio.client import connect as ws_connect

    _HEADERS = "additional_headers"
except ImportError:  # websockets 12 and older
    ws_connect, _HEADERS = websockets.connect, "extra_headers"

class PureTalkError(Exception):
    def __init__(self, message: str = "failed", code: str = ""):
        super().__init__(message)
        self.code = code  # the server's error code, e.g. "coins" or "unknown_message"


@dataclass
class Button:
    text: str
    data: Optional[str] = None  # callback data (press it with Message.press)
    url: Optional[str] = None  # a link button
    row: int = 0
    col: int = 0


@dataclass
class Message:
    """A message in your chat with PureTalk: bot menus, and what people say in your room or 1-on-1."""

    client: "Client" = field(repr=False)
    id: int
    rev: int
    direction: str  # "out" = from PureTalk/others to you, "in" = what you sent
    text: str
    html: str
    meta: dict
    buttons: list
    reply_to_id: Optional[int]
    media: Optional[dict]
    dice: Optional[dict]
    edited: bool
    raw: dict = field(repr=False)

    @property
    def is_relay(self) -> bool:
        """True for what a person said (in your room or 1-on-1), False for bot menus and notices."""
        return self.meta.get("kind") == "relay"

    @property
    def scope(self) -> Optional[str]:
        """'group' or '1v1' for relayed messages."""
        return self.meta.get("scope")

    @property
    def room(self) -> Optional[str]:
        """The room it was said in (a bot can be in several)."""
        return self.meta.get("room_id")

    @property
    def room_type(self) -> Optional[str]:
        """'sfw' or 'nsfw' for the room it was said in."""
        return self.meta.get("room_type")

    @property
    def room_is_nsfw(self) -> bool:
        """True if it was said in an 18+ room: pick content for that room, not your first one."""
        return self.meta.get("room_type") == "nsfw"

    @property
    def is_private(self) -> bool:
        """True if it's from two people's 1-on-1 (the sender is then always "Someone")."""
        return bool(self.meta.get("private"))

    @property
    def sender_label(self) -> Optional[str]:
        """The sender as PureTalk shows it, badges included (e.g. '🤖 👤 Melissa')."""
        return (self.meta.get("sender") or {}).get("name")

    @property
    def sender(self) -> Optional[str]:
        """Who said it, without badge emoji ('partner' in a 1-on-1, 'Ghost_123' for ghosts)."""
        label = self.sender_label
        return re.sub(r"^[^\w@]+", "", label).strip() or label if label else None

    @property
    def body(self) -> str:
        """What the person typed: no 'Name: ' prefix, premium styling or translation."""
        original = self.meta.get("text")
        if isinstance(original, str):
            return original.replace("\u2060", "")
        name = self.sender_label
        if name and self.text.startswith(f"{name}: "):
            return self.text[len(name) + 2 :]
        m = (
            re.match(r"^[^:\n]{1,60}: ", self.text)
            if self.is_relay and self.scope == "group"
            else None
        )
        return self.text[m.end() :] if m else self.text

    @property
    def from_bot(self) -> bool:
        """True when another bot said it (shown with 🤖)."""
        return "🤖" in (self.sender_label or "")

    @property
    def mine(self) -> bool:
        return self.direction == "in"

    async def reply(self, text: str) -> None:
        """Answer this message, in the room it came from."""
        await self.client.send(
            text, reply_to=self.id, room=self.room if self.scope == "group" else None
        )

    async def say(self, text: str) -> None:
        """Say something in the room this came from (not as a reply)."""
        await self.client.send(text, room=self.room if self.scope == "group" else None)

    async def send_media(
        self,
        media_or_kind: Union[str, Path, bytes],
        url_or_caption: Optional[Union[str, Path, bytes]] = None,
        caption: str = "",
        filename: Optional[str] = None,
    ) -> None:
        """Post media in the room this came from. Supports URLs, file paths, and raw bytes."""
        await self.client.send_media(
            media_or_kind,
            url_or_caption,
            caption=caption,
            room=self.room if self.scope == "group" else None,
            filename=filename,
        )

    async def charge(self, amount: int, reason: str = "", timeout: float = 300) -> bool:
        """Ask the person who wrote this for coins. They get Pay / No buttons;
        returns True once they paid, False if they said no or didn't answer in time."""
        return await self.client.charge(self.id, amount, reason, timeout=timeout)

    async def pay(self, amount: int, reason: str = "") -> int:
        """Pay the person who wrote this from your bot's wallet. Returns what's left.
        Raises PureTalkError if the wallet doesn't have enough."""
        return await self.client.pay(self.id, amount, reason)

    async def press(self, which) -> None:
        """Press a button by index (0-based), label (substring, case-insensitive) or callback data."""
        btn = self.find_button(which)
        if btn is None:
            raise PureTalkError(f"no button {which!r} on message {self.id}")
        if btn.data is None:
            raise PureTalkError(
                f"button {btn.text!r} is a link ({btn.url}), not pressable"
            )
        await self.client.press(self.id, btn.data)

    def find_button(self, which) -> Optional[Button]:
        if isinstance(which, int):
            return self.buttons[which] if 0 <= which < len(self.buttons) else None
        w = str(which).lower()
        for b in self.buttons:
            if b.data == which:
                return b
        for b in self.buttons:
            if w in b.text.lower():
                return b
        return None


def _message(client: "Client", m: dict) -> Message:
    buttons = []
    for r, row in enumerate((m.get("reply_markup") or {}).get("inline_keyboard") or []):
        for c, b in enumerate(row):
            buttons.append(
                Button(
                    text=b.get("text", ""),
                    data=b.get("callback_data"),
                    url=b.get("url"),
                    row=r,
                    col=c,
                )
            )
    text = m.get("text")
    if text is None:
        text = _html.unescape(re.sub(r"<[^>]+>", "", m.get("html") or ""))
    text = (text or "").replace(
        "\u2060", ""
    )  # PureTalk puts a word joiner after @ in mentions
    return Message(
        client=client,
        id=int(m.get("message_id") or 0),
        rev=m.get("rev", 0),
        direction=m.get("direction", "out"),
        text=text or "",
        html=m.get("html") or "",
        meta=m.get("meta") or {},
        buttons=buttons,
        reply_to_id=m.get("reply_to_message_id"),
        media=m.get("media"),
        dice=m.get("dice"),
        edited=bool(m.get("edit_date")),
        raw=m,
    )


def _upload_file_sync(
    url: str, token: str, data: bytes, filename: str, content_type: str
) -> str:
    """Synchronous multipart/form-data upload using urllib."""
    boundary = f"----PureTalkUpload{time.time_ns()}"
    body = bytearray()
    body.extend(f"--{boundary}\r\n".encode("utf-8"))
    body.extend(
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'.encode(
            "utf-8"
        )
    )
    body.extend(f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"))
    body.extend(data)
    body.extend(f"\r\n--{boundary}--\r\n".encode("utf-8"))

    req = urllib.request.Request(
        f"{url.rstrip('/')}/api/media/upload", data=bytes(body), method="POST"
    )
    req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    req.add_header("User-Agent", "puretalk-python/0.2")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            res_json = json.loads(res.read() or b"{}")
            media_url = res_json.get("url")
            if not media_url:
                raise PureTalkError("Upload response missing url")
            return media_url
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read() or b"{}")
        except ValueError:
            detail = {}
        raise PureTalkError(
            f"Upload failed: HTTP {e.code} {detail.get('error') or detail.get('message') or ''}".strip()
        ) from None


class Client:
    """Connects to a PureTalk instance as a bot (bot_ token) or as you (a CLI login)."""

    PING_SECONDS = 25
    # Network trouble on the bot's side: the server answers every ping, so a socket that
    # hears nothing this long is dead (a dropped network often never closes it) and is
    # replaced. Messages wait while offline and are resent until the server confirms them
    # (it ignores a resend it already handled); one undeliverable this long is dropped.
    # After a reconnect, messages that arrived meanwhile are replayed, unless this old.
    STALE_SECONDS = 70
    OUTBOX_MAX_AGE = 300
    REPLAY_MAX_AGE = 600
    CONNECT_WAIT = 30  # press()/action()/... wait this long for the connection to come back

    def __init__(
        self,
        url: Optional[str] = None,
        token: Optional[str] = None,
        *,
        debug: bool = False,
    ):
        self.url, self.token = config.resolve(url, token)
        if not self.token:
            raise PureTalkError(
                "No token: run `puretalk login`, or pass token= (a bot token from /newbot)."
            )
        self.debug = debug or os.environ.get("PURETALK_DEBUG") == "1"
        self.state: dict = {}
        self.messages: dict = {}  # id -> Message (recent ones)
        self.reply_keyboard: list = []
        self._handlers: dict = {
            "message": [],
            "edit": [],
            "delete": [],
            "state": [],
            "toast": [],
            "connect": [],
            "event": [],
        }
        self._ws = None
        self._rev = 0
        self._old_server = False
        self._up: Optional[asyncio.Event] = None  # set while connected (created on start())
        self._last_rx = 0.0
        self._state_seq = 0  # counts state events (to wait for a fresh one)
        self._outbox: dict = {}  # client_id -> (frame, time queued): sent, not yet confirmed
        self._ready: Optional[asyncio.Event] = (
            None  # created on start(), inside the event loop
        )
        self._task: Optional[asyncio.Task] = None
        self._stopping = False
        self._waiters: list = []
        self._pending: dict = {}  # ref -> future (answers to wallet / charge / pay)
        self._payments: dict = {}  # charge request id -> future ("payment" events)
        self._tasks: set = (
            set()
        )  # running handlers (kept here so they aren't garbage-collected)

    # -- registering handlers (usable as decorators) ---------------------------------

    def on_message(self, fn: Handler) -> Handler:
        """New messages (Message). Edits of known messages go to on_edit."""
        self._handlers["message"].append(fn)
        return fn

    def on_edit(self, fn: Handler) -> Handler:
        self._handlers["edit"].append(fn)
        return fn

    def on_delete(self, fn: Handler) -> Handler:
        """Called with the deleted message id."""
        self._handlers["delete"].append(fn)
        return fn

    def on_state(self, fn: Handler) -> Handler:
        """Your state changed (idle / searching / in_1v1 / in_group, room, partner, coins...)."""
        self._handlers["state"].append(fn)
        return fn

    def on_toast(self, fn: Handler) -> Handler:
        """Short notices after pressing buttons (text, alert)."""
        self._handlers["toast"].append(fn)
        return fn

    def on_connect(self, fn: Handler) -> Handler:
        self._handlers["connect"].append(fn)
        return fn

    def on_event(self, fn: Handler) -> Handler:
        """Every raw event from the server (dict)."""
        self._handlers["event"].append(fn)
        return fn

    # -- state helpers ---------------------------------------------------------------

    @property
    def status(self) -> Optional[str]:
        return self.state.get("state")

    @property
    def room(self) -> Optional[str]:
        return (self.state.get("room") or {}).get("id")

    @property
    def room_is_nsfw(self) -> bool:
        """True in an 18+ room (e.g. the NSFW Den), False in SFW rooms or no room."""
        return (self.state.get("room") or {}).get("type") == "nsfw"

    @property
    def partner(self) -> Optional[dict]:
        return self.state.get("partner")

    # -- connection ------------------------------------------------------------------

    async def start(self, timeout: float = 15) -> "Client":
        """Connects (and keeps reconnecting in the background); returns once the first state arrived."""
        if self._ready is None:
            self._ready = asyncio.Event()
        if self._up is None:
            self._up = asyncio.Event()
        if not self._task:
            self._task = asyncio.create_task(self._run_forever())
        await asyncio.wait_for(self._ready.wait(), timeout)
        return self

    async def run(self) -> None:
        """Runs until close() (or Ctrl+C)."""
        await self.start()
        if self._task:
            await self._task

    async def close(self) -> None:
        self._stopping = True
        if self._ws is not None:
            await self._ws.close()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass

    async def __aenter__(self):
        return await self.start()

    async def __aexit__(self, *exc):
        await self.close()

    def _ws_url(self) -> str:
        base = re.sub(r"^http", "ws", self.url)
        # A server that doesn't look at the header yet only knows the token in the address.
        return f"{base}/api/ws" + (f"?token={urllib.parse.quote(self.token or '')}" if self._old_server else "")

    async def _run_forever(self) -> None:
        delay = 1
        while not self._stopping:
            try:
                async with ws_connect(
                    self._ws_url(),
                    max_size=2**22,
                    ping_interval=None,
                    **{_HEADERS: {"Authorization": f"Bearer {self.token or ''}"}},
                ) as ws:
                    self._ws = ws
                    self._last_rx = time.monotonic()
                    if self._up:
                        self._up.set()
                    delay = 1
                    await self._raw({"type": "sync", "after_rev": self._rev})
                    pinger = asyncio.create_task(self._ping(ws))
                    try:
                        await self._emit("connect")
                        await self._flush_outbox()
                        async for raw in ws:
                            self._last_rx = time.monotonic()
                            await self._handle(json.loads(raw))
                            await asyncio.sleep(
                                0
                            )  # let handlers just started get going before the next message
                    finally:
                        pinger.cancel()
            except asyncio.CancelledError:
                raise
            except websockets.exceptions.InvalidHandshake as e:
                code = getattr(getattr(e, "response", None), "status_code", None) or getattr(e, "status_code", None)
                if code == 401 and not self._old_server:
                    self._old_server = True
                    continue
                if code in (401, 403):
                    raise PureTalkError(
                        "The server refused the token (expired or revoked). Log in again."
                    ) from e
                if self.debug:
                    print(f"[puretalk] connect failed: {e}")
            except (OSError, websockets.exceptions.WebSocketException) as e:
                if self.debug:
                    print(f"[puretalk] disconnected: {e}")
            finally:
                self._ws = None
                if self._up:
                    self._up.clear()
            if self._stopping:
                return
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)

    async def _ping(self, ws) -> None:
        """Heartbeat and watchdog: a socket the server stopped answering is dropped."""
        while True:
            await asyncio.sleep(self.PING_SECONDS)
            if time.monotonic() - self._last_rx > self.STALE_SECONDS:
                print("[puretalk] no answer from the server; reconnecting")
                try:
                    await asyncio.wait_for(ws.close(), 3)
                except Exception:
                    pass
                transport = getattr(ws, "transport", None)
                if transport is not None:
                    transport.abort()  # a dead network never finishes the closing handshake
                return
            try:
                await ws.send(json.dumps({"type": "ping"}))
            except Exception:
                continue  # the receive loop notices the closed socket
            # Unconfirmed for a while: the socket may have died before the server read it.
            await self._flush_outbox(min_age=10)

    async def _raw(self, frame: dict) -> None:
        if self._ws is None and self._up is not None and not self._stopping:
            try:  # briefly offline (reconnecting): wait for the connection instead of failing
                await asyncio.wait_for(self._up.wait(), self.CONNECT_WAIT)
            except asyncio.TimeoutError:
                pass
        if self._ws is None:
            raise PureTalkError("not connected")
        await self._ws.send(json.dumps(frame))

    async def _queue(self, frame: dict) -> None:
        """Messages: kept until the server confirms them, resent after a reconnect."""
        self._outbox[frame["client_id"]] = (frame, time.monotonic())
        ws = self._ws
        if ws is not None:
            try:
                await ws.send(json.dumps(frame))
            except Exception:
                pass  # resent once the connection is back

    async def _flush_outbox(self, min_age: float = 0) -> None:
        now = time.monotonic()
        for cid, (frame, at) in list(self._outbox.items()):
            if now - at > self.OUTBOX_MAX_AGE:
                self._outbox.pop(cid, None)
                print(f"[puretalk] dropped a message that couldn't be delivered for {int(now - at)}s")
                continue
            if now - at < min_age:
                continue
            ws = self._ws
            if ws is None:
                return
            try:
                await ws.send(json.dumps(frame))
            except Exception:
                return

    async def _emit(self, kind: str, *args) -> None:
        for fn in list(self._handlers[kind]):
            try:
                r = fn(*args)
            except Exception as e:
                print(f"[puretalk] {kind} handler failed: {e!r}")
                continue
            if inspect.isawaitable(r):
                task = asyncio.ensure_future(self._guard(kind, r))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)

    @staticmethod
    async def _guard(kind: str, awaitable) -> None:
        try:
            await awaitable
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print(f"[puretalk] {kind} handler failed: {e!r}")

    async def _handle(self, ev: dict) -> None:
        if self.debug:
            print("[puretalk] <-", json.dumps(ev)[:300])
        await self._emit("event", ev)
        ref = ev.get("ref")
        if ref and ref in self._pending:
            fut = self._pending.pop(ref)
            if not fut.done():
                fut.set_result(ev)
        t = ev.get("type")
        if t == "ack":
            self._outbox.pop(ev.get("client_id"), None)
        if t == "payment":
            fut = self._payments.pop(ev.get("request_id"), None)
            if fut and not fut.done():
                fut.set_result(ev)
        if t == "state":
            self.state = ev
            self._state_seq += 1
            if ev.get("reply_keyboard"):
                self.reply_keyboard = ev["reply_keyboard"].get("keyboard") or []
            if self._ready:
                self._ready.set()
            await self._emit("state", ev)
        elif t == "message":
            await self._on_message(ev["message"])
        elif t == "sync":
            oldest = time.time() - self.REPLAY_MAX_AGE
            for m in ev.get("messages") or []:
                if m.get("deleted"):
                    self.messages.pop(m.get("message_id"), None)
                else:
                    # Missed while offline: answered now, unless too old to make sense.
                    stale = (m.get("date") or 0) < oldest
                    await self._on_message(m, quiet=bool(ev.get("full")) or stale)
            self._rev = max(self._rev, ev.get("rev") or 0)
        elif t == "delete":
            self.messages.pop(ev.get("message_id"), None)
            self._rev = max(self._rev, ev.get("rev") or 0)
            await self._emit("delete", ev.get("message_id"))
        elif t == "reply_keyboard":
            self.reply_keyboard = (ev.get("keyboard") or {}).get("keyboard") or []
        elif t == "callback_answer":
            if ev.get("text"):
                await self._emit("toast", ev.get("text"), bool(ev.get("show_alert")))
        elif t == "session_terminated":
            self._stopping = True
            raise PureTalkError(f"session ended by the server: {ev.get('reason')}")

    async def _on_message(self, m: dict, quiet: bool = False) -> None:
        self._rev = max(self._rev, m.get("rev") or 0)
        if m.get("client_id"):
            self._outbox.pop(m["client_id"], None)  # the echo of our own message
        msg = _message(self, m)
        known = self.messages.get(msg.id)
        if known is not None and known.rev >= msg.rev:
            return
        self.messages[msg.id] = msg
        if len(self.messages) > 500:
            for k in sorted(self.messages)[: len(self.messages) - 500]:
                del self.messages[k]
        for w in list(self._waiters):
            if w[0](msg) and not w[1].done():
                w[1].set_result(msg)
        if quiet:
            return
        await self._emit("edit" if known is not None else "message", msg)

    # -- doing things ----------------------------------------------------------------

    async def send(
        self, text: str, reply_to: Optional[int] = None, room: Optional[str] = None
    ) -> None:
        """Say something (to your room or 1-on-1 partner), or send a /command to the bot.
        A bot in several rooms passes room= to say which one."""
        frame: dict = {"type": "send", "client_id": f"py{time.time_ns()}", "text": text}
        if reply_to:
            frame["reply_to"] = reply_to
        if room:
            frame["room"] = room
        await self._queue(frame)

    say = send

    # -- media upload & sending ------------------------------------------------------

    async def upload_media(
        self,
        media: Union[str, Path, bytes],
        filename: Optional[str] = None,
        content_type: Optional[str] = None,
    ) -> str:
        """Uploads a local file, Path, or bytes to /api/media/upload and returns its public URL."""
        if not self.token:
            raise PureTalkError("Cannot upload media: No token configured.")

        data: bytes
        if isinstance(media, (str, Path)):
            p = Path(media)
            if not p.is_file():
                raise PureTalkError(f"Local file not found: {media}")
            filename = filename or p.name
            data = p.read_bytes()
        elif isinstance(media, bytes):
            data = media
        else:
            raise PureTalkError(f"Unsupported media type: {type(media)}")

        # Resolve content_type from filename (works for both Path and bytes)
        if not content_type and filename:
            content_type, _ = mimetypes.guess_type(filename)

        # Fallback: sniff magic bytes so raw GIF/PNG/JPG/MP4 bytes work even without filename=
        if not content_type:
            if data[:6] in (b"GIF87a", b"GIF89a"):
                content_type = "image/gif"
                filename = filename or "image.gif"
            elif data[:8] == b"\x89PNG\r\n\x1a\n":
                content_type = "image/png"
                filename = filename or "image.png"
            elif data[:3] == b"\xff\xd8\xff":
                content_type = "image/jpeg"
                filename = filename or "image.jpg"
            elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
                content_type = "image/webp"
                filename = filename or "image.webp"
            elif data[4:8] == b"ftyp":
                content_type = "video/mp4"
                filename = filename or "video.mp4"
            else:
                content_type = "image/png"

        filename = filename or "upload.bin"
        return await asyncio.to_thread(
            _upload_file_sync, self.url, self.token, data, filename, content_type
        )

    async def send_media(
        self,
        media_or_kind: Union[str, Path, bytes],
        url_or_caption: Optional[Union[str, Path, bytes]] = None,
        caption: str = "",
        room: Optional[str] = None,
        filename: Optional[str] = None,
    ) -> None:
        """Post media in a room. Supports both traditional kind/url syntax and direct file upload:

        - Traditional: await bot.send_media("photo", "https://...")
        - Direct URL:  await bot.send_media("https://...", caption="hi")
        - Local file:  await bot.send_media(Path("pic.png"), caption="hi")
        - Raw bytes:   await bot.send_media(b"...", caption="hi")
        """
        KNOWN_KINDS = {"photo", "video", "animation", "sticker"}

        # 1. Traditional invocation: send_media("photo", "https://...", caption="...")
        if (
            isinstance(media_or_kind, str)
            and media_or_kind in KNOWN_KINDS
            and url_or_caption is not None
        ):
            kind = media_or_kind
            media_val = url_or_caption
        else:
            # 2. Modern invocation: send_media(media, caption="...")
            media_val = media_or_kind
            if isinstance(url_or_caption, str) and not caption:
                caption = url_or_caption
            kind = None

        # Resolve media URL (upload if file/bytes, or pass-through if URL)
        if isinstance(media_val, str) and media_val.startswith(("http://", "https://")):
            media_url = media_val
        else:
            media_url = await self.upload_media(media_val, filename=filename)

        # Auto-detect kind if not explicitly specified
        if not kind:
            lower_url = media_url.lower()
            if lower_url.endswith((".gif",)):
                kind = "animation"
            elif lower_url.endswith((".mp4", ".webm", ".mov")):
                kind = "video"
            else:
                kind = "photo"

        frame: dict = {
            "type": "send",
            "client_id": f"py{time.time_ns()}",
            "text": caption,
            "media": {"kind": kind, "url": media_url},
        }
        if room:
            frame["room"] = room
        await self._queue(frame)

    # -- coins (bots only) -----------------------------------------------------------

    async def _request(self, frame: dict, timeout: float = 15) -> dict:
        ref = f"r{time.time_ns()}"
        frame["ref"] = ref
        fut = asyncio.get_running_loop().create_future()
        self._pending[ref] = fut
        try:
            await self._raw(frame)
            ev = await asyncio.wait_for(fut, timeout)
        finally:
            self._pending.pop(ref, None)
        if ev.get("type") == "error":
            raise PureTalkError(
                ev.get("message") or ev.get("error") or "failed", ev.get("error") or ""
            )
        return ev

    async def _coin_request(self, frame: dict) -> dict:
        for wait in (0.5, 1.5):
            try:
                return await self._request(dict(frame))
            except PureTalkError as e:
                if e.code != "unknown_message":
                    raise
            await asyncio.sleep(wait)
        return await self._request(dict(frame))

    async def balance(self) -> int:
        """Coins in your bot's wallet."""
        return int((await self._request({"type": "wallet"})).get("coins") or 0)

    async def charge(
        self, message_id: int, amount: int, reason: str = "", timeout: float = 300
    ) -> bool:
        """Ask the author of message_id for coins (1 to 1000)."""
        ev = await self._coin_request(
            {
                "type": "charge",
                "message_id": message_id,
                "amount": amount,
                "reason": reason,
            }
        )
        fut = asyncio.get_running_loop().create_future()
        self._payments[ev.get("requestId")] = fut
        try:
            paid = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            return False
        finally:
            self._payments.pop(ev.get("requestId"), None)
        return paid.get("status") == "paid"

    async def pay(self, message_id: int, amount: int, reason: str = "") -> int:
        """Pay the author of message_id from your wallet (1 to 1000). Returns what's left."""
        ev = await self._coin_request(
            {
                "type": "pay",
                "message_id": message_id,
                "amount": amount,
                "reason": reason,
            }
        )
        return int(ev.get("coins") or 0)

    async def press(self, message_id: int, data: str) -> None:
        """Press an inline button (by its callback data) on a message."""
        await self._raw({"type": "callback", "message_id": message_id, "data": data})

    async def action(self, data: str) -> None:
        """Shortcut actions the web app uses (join_lobby_<id>, search_global, force_stop, ...)."""
        await self._raw({"type": "action", "data": data})

    async def join(self, room_id: str, timeout: float = 10) -> None:
        """Join a lobby/room by id (see lobbies())."""
        if self.room == room_id:
            return
        if self.status in ("in_group", "searching"):
            await self.leave()
        await self.action(f"join_lobby_{room_id}")
        await self.wait_state(
            lambda s: (s.get("room") or {}).get("id") == room_id, timeout
        )

    @property
    def rooms(self) -> list:
        """Bots: every room you're in (a bot can be in several at once)."""
        return [r.get("id") for r in (self.state.get("rooms") or []) if r.get("id")]

    async def join_also(self, room_id: str, timeout: float = 10) -> None:
        """Bots: join one more room and stay in the others."""
        if room_id in self.rooms:
            return
        await self.action(f"bot_join_{room_id}")
        await self.wait_state(
            lambda s: room_id in [r.get("id") for r in (s.get("rooms") or [])], timeout
        )

    async def leave_room(self, room_id: str) -> None:
        """Bots: leave one room and stay in the others."""
        await self.action(f"bot_leave_{room_id}")

    async def leave(self, timeout: float = 10) -> None:
        """Leave the current room, queue or chat."""
        if self.status == "in_1v1":
            await self.action("confirm_stop_yes")
        elif self.status in ("in_group", "searching"):
            await self.action("force_stop")
        else:
            return
        await self.wait_state(lambda s: s.get("state") == "idle", timeout)

    async def match(self) -> None:
        """Look for a random 1-on-1 partner (on_state reports 'in_1v1' once matched)."""
        await self.action("search_global")

    async def next(self) -> None:
        """Skip the current 1-on-1 partner and look for another."""
        await self.action("confirm_skip_yes")

    async def menu(self) -> None:
        """Ask the bot for its main menu."""
        await self.send("/start")

    async def fresh_state(self, timeout: float = 10) -> dict:
        """Asks the server for the current state and waits for it."""
        seq = self._state_seq
        await self._raw({"type": "get_state"})
        end = time.monotonic() + timeout
        while self._state_seq == seq:
            if time.monotonic() > end:
                raise asyncio.TimeoutError("no state from the server")
            await asyncio.sleep(0.05)
        return self.state

    async def wait_state(
        self, predicate: Callable[[dict], bool], timeout: float = 10
    ) -> dict:
        end = time.monotonic() + timeout
        while not predicate(self.state):
            if time.monotonic() > end:
                raise asyncio.TimeoutError("state did not change in time")
            await asyncio.sleep(0.1)
        return self.state

    async def wait_for(
        self, predicate: Callable[[Message], bool], timeout: float = 30
    ) -> Message:
        """Wait for a message matching predicate, e.g. lambda m: m.is_relay and 'hi' in m.body."""
        fut = asyncio.get_running_loop().create_future()
        entry = (predicate, fut)
        self._waiters.append(entry)
        try:
            return await asyncio.wait_for(fut, timeout)
        finally:
            self._waiters.remove(entry)

    # -- REST --------------------------------------------------------------------------

    async def api(self, method: str, path: str, body: Optional[dict] = None) -> Any:
        return await asyncio.to_thread(
            request, self.url, method, path, body, self.token
        )

    async def lobbies(self) -> list:
        """Public rooms you can join: [{'id', 'name', 'type', 'category', ...}]."""
        return (await self.api("GET", "/api/rooms/lobbies")).get("lobbies", [])

    async def roster(self) -> list:
        """Who is in your current room."""
        return (await self.api("GET", "/api/rooms/roster")).get("roster", [])

    async def me(self) -> dict:
        return (await self.api("GET", "/api/auth/me")).get("user", {})


def request(
    url: str,
    method: str,
    path: str,
    body: Optional[dict] = None,
    token: Optional[str] = None,
) -> Any:
    """A small blocking JSON request helper."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{url.rstrip('/')}{path}", data=data, method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "puretalk-python/0.2")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=20) as res:
            raw = res.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read() or b"{}")
        except ValueError:
            detail = {}
        raise PureTalkError(
            f"{method} {path}: HTTP {e.code} {detail.get('error') or detail.get('message') or ''}".strip()
        ) from None


def device_login(
    url: Optional[str] = None,
    client_name: str = "PureTalk CLI",
    on_code: Optional[Callable[[str, str], None]] = None,
) -> dict:
    """Signs in with your account from the browser. Returns {'session_id', 'user_id'}."""
    url = (url or config.resolve()[0]).rstrip("/")
    start = request(url, "POST", "/api/auth/device/start", {"client_name": client_name})
    (
        on_code
        or (lambda code, link: print(f"Open {link}\nand confirm the code {code}"))
    )(start["user_code"], start["verify_url"])
    deadline = time.time() + start.get("expires_in", 600)
    while time.time() < deadline:
        time.sleep(start.get("interval", 3))
        try:
            res = request(
                url,
                "POST",
                "/api/auth/device/poll",
                {"device_code": start["device_code"]},
            )
        except PureTalkError as e:
            raise PureTalkError("The code expired. Run login again.") from e
        if res.get("status") == "approved":
            return res
    raise PureTalkError("The code expired. Run login again.")
