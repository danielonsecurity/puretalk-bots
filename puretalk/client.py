"""
PureTalk Python Client Library
Low-level client handling WebSocket connections, authentication,
chat events, and media uploads.
"""

from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Coroutine, Dict, List, Optional, Union
from urllib.parse import urlparse

import aiohttp


CONFIG_DIR = Path.home() / ".config" / "puretalk"
CONFIG_FILE = CONFIG_DIR / "bots.json"


@dataclass
class Message:
    client: "Client"
    room: str
    room_is_nsfw: bool
    sender: str
    sender_is_bot: bool
    body: str
    media: Optional[str] = None
    raw: Optional[Dict[str, Any]] = None

    async def reply(self, text: str) -> None:
        """Replies directly in the message's origin room mentioning the sender."""
        await self.client.say(self.room, f"@{self.sender} {text}")

    async def say(self, text: str) -> None:
        """Sends a regular message in the origin room."""
        await self.client.say(self.room, text)

    async def send_media(
        self,
        media: Union[str, Path, bytes],
        caption: str = "",
        filename: Optional[str] = None,
    ) -> str:
        """
        Sends media (URL, file path, Path object, or raw bytes) to the room.
        Returns the resolved media URL.
        """
        return await self.client.send_media(
            self.room,
            media,
            caption=caption,
            filename=filename,
        )


class Client:
    """Async WebSocket and HTTP client for PureTalk."""

    def __init__(
        self,
        name: Optional[str] = None,
        token: Optional[str] = None,
        server_url: Optional[str] = None,
        rooms: Optional[List[str]] = None,
        listen_to_bots: bool = False,
    ):
        # 1. Resolve HTTP base URL
        raw_url = (
            server_url or os.getenv("PURETALK_URL") or "https://puretalk.chat"
        ).rstrip("/")

        parsed = urlparse(raw_url)
        scheme = parsed.scheme if parsed.scheme else "https"
        netloc = parsed.netloc if parsed.netloc else parsed.path

        self.server_url = f"{scheme}://{netloc}"

        # 2. Derive WebSocket URL
        ws_scheme = "wss" if scheme == "https" else "ws"
        self.ws_url = f"{ws_scheme}://{netloc}/api/ws"

        self.name = name or "PureTalkBot"
        self.token = (
            token or os.getenv("PURETALK_TOKEN") or self._load_saved_token(self.name)
        )
        self.rooms = rooms or []
        self.listen_to_bots = listen_to_bots

        self._ws: Optional[aiohttp.ClientWebSocketResponse] = None
        self._session: Optional[aiohttp.ClientSession] = None
        self._running = False
        self._handlers_chat: List[Callable[[Message], Coroutine[Any, Any, None]]] = []
        self._handlers_start: List[Callable[[], Coroutine[Any, Any, None]]] = []
        self._room_nsfw_cache: Dict[str, bool] = {}

    # -------------------------------------------------------------------------
    # Token Persistence & Pairing
    # -------------------------------------------------------------------------

    def _load_saved_token(self, bot_name: str) -> Optional[str]:
        if not CONFIG_FILE.exists():
            return None
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data.get(bot_name)
        except Exception:
            return None

    def _save_token(self, bot_name: str, token: str) -> None:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        data = {}
        if CONFIG_FILE.exists():
            try:
                with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        data[bot_name] = token
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)

    async def _interactive_setup(self) -> str:
        """Requests pairing code from server and awaits user authorization."""
        print(f"Setting up bot account '{self.name}' on {self.server_url}...")
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{self.server_url}/api/bots/pair",
                json={"name": self.name},
            ) as resp:
                if resp.status != 200:
                    text = await resp.text()
                    raise RuntimeError(
                        f"Pairing request failed ({resp.status}): {text}"
                    )
                pair_data = await resp.json()

            code = pair_data.get("code")
            poll_token = pair_data.get("poll_token")
            link_url = pair_data.get("link_url", f"{self.server_url}/link?code={code}")

            print(f"\n1. Open: {link_url}")
            print(f"2. Confirm the code is [{code}] and authorize the bot.")
            print("Waiting for confirmation...", end="", flush=True)

            while True:
                await asyncio.sleep(2)
                print(".", end="", flush=True)
                async with session.get(
                    f"{self.server_url}/api/bots/pair/poll",
                    params={"poll_token": poll_token},
                ) as check_resp:
                    if check_resp.status == 200:
                        res = await check_resp.json()
                        token = res.get("token")
                        if token:
                            print(f"\nBot '{self.name}' authorized! Token cached.")
                            self._save_token(self.name, token)
                            return token
                    elif check_resp.status not in (202, 404):
                        raise RuntimeError(
                            f"\nPairing error (HTTP {check_resp.status})"
                        )

    # -------------------------------------------------------------------------
    # Media Upload via POST /api/media/upload
    # -------------------------------------------------------------------------

    async def upload_media(
        self,
        media: Union[str, Path, bytes],
        filename: Optional[str] = None,
        content_type: Optional[str] = None,
    ) -> str:
        """
        Uploads a local file, Path, or bytes directly to the PureTalk media endpoint.
        Returns the public media URL.
        """
        if not self.token:
            raise RuntimeError("Cannot upload media: Bot token is not configured.")

        data: bytes
        if isinstance(media, (str, Path)):
            p = Path(media)
            if not p.is_file():
                raise FileNotFoundError(f"Local file not found: {media}")
            filename = filename or p.name
            if not content_type:
                guessed, _ = mimetypes.guess_type(str(p))
                content_type = guessed or "image/png"
            data = p.read_bytes()
        elif isinstance(media, bytes):
            data = media
            filename = filename or "image.png"
            content_type = content_type or "image/png"
        else:
            raise TypeError(f"Unsupported media argument type: {type(media)}")

        # Build multipart/form-data with field name 'file'
        form = aiohttp.FormData()
        form.add_field(
            name="file",
            value=data,
            filename=filename,
            content_type=content_type,
        )

        headers = {"Authorization": f"Bearer {self.token}"}

        upload_endpoint = f"{self.server_url}/api/media/upload"

        # Reuse active session or create a temporary one
        session = self._session or aiohttp.ClientSession()
        close_session = self._session is None

        try:
            async with session.post(
                upload_endpoint, data=form, headers=headers
            ) as resp:
                if resp.status not in (200, 201):
                    err_msg = await resp.text()
                    raise RuntimeError(
                        f"Media upload failed ({resp.status}): {err_msg}"
                    )
                result = await resp.json()
                return result["url"]
        finally:
            if close_session:
                await session.close()

    # -------------------------------------------------------------------------
    # Room Actions & Messaging
    # -------------------------------------------------------------------------

    async def send_ws(self, payload: Dict[str, Any]) -> None:
        """Sends a JSON frame over the active WebSocket connection."""
        if not self._ws or self._ws.closed:
            raise ConnectionError("WebSocket is not connected.")
        await self._ws.send_str(json.dumps(payload))

    async def say(self, room: str, text: str) -> None:
        """Sends a plain text message to a room."""
        await self.send_ws(
            {
                "type": "chat",
                "room": room,
                "text": text,
            }
        )

    async def send_media(
        self,
        room: str,
        media: Union[str, Path, bytes],
        caption: str = "",
        filename: Optional[str] = None,
    ) -> str:
        """
        Sends media to a room.
        - If media is an http/https URL, it is sent directly.
        - If media is a local file path or bytes, it uploads it first.
        Returns the final media URL.
        """
        if isinstance(media, str) and (
            media.startswith("http://") or media.startswith("https://")
        ):
            media_url = media
        else:
            media_url = await self.upload_media(media, filename=filename)

        await self.send_ws(
            {
                "type": "chat",
                "room": room,
                "media": media_url,
                "text": caption,
            }
        )
        return media_url

    async def join(self, room: str) -> None:
        """Joins a room."""
        if room not in self.rooms:
            self.rooms.append(room)
        await self.send_ws({"type": "join", "room": room})

    async def leave(self, room: str) -> None:
        """Leaves a room."""
        if room in self.rooms:
            self.rooms.remove(room)
        await self.send_ws({"type": "leave", "room": room})

    async def lobbies(self) -> List[Dict[str, Any]]:
        """Fetches the list of active lobbies/rooms from the HTTP API."""
        async with aiohttp.ClientSession() as session:
            async with session.get(f"{self.server_url}/api/rooms/lobbies") as resp:
                if resp.status == 200:
                    data = await resp.json()
                    rooms = data.get("lobbies", data.get("rooms", []))
                    for r in rooms:
                        self._room_nsfw_cache[r.get("id")] = r.get(
                            "type"
                        ) == "nsfw" or r.get("is_nsfw", False)
                    return rooms
                return []

    # -------------------------------------------------------------------------
    # Event Listeners
    # -------------------------------------------------------------------------

    def on_chat(self, fn: Callable[[Message], Coroutine[Any, Any, None]]):
        self._handlers_chat.append(fn)
        return fn

    def on_start(self, fn: Callable[[], Coroutine[Any, Any, None]]):
        self._handlers_start.append(fn)
        return fn

    async def _handle_message_frame(self, data: Dict[str, Any]) -> None:
        event_type = data.get("type")
        if event_type == "chat":
            sender = data.get("sender", "anonymous")
            is_bot = data.get("sender_is_bot", False)
            if is_bot and not self.listen_to_bots:
                return

            room = data.get("room", "")
            is_nsfw = data.get("is_nsfw", self._room_nsfw_cache.get(room, False))

            msg = Message(
                client=self,
                room=room,
                room_is_nsfw=is_nsfw,
                sender=sender,
                sender_is_bot=is_bot,
                body=data.get("text", "") or "",
                media=data.get("media"),
                raw=data,
            )

            for handler in self._handlers_chat:
                asyncio.create_task(handler(msg))

    # -------------------------------------------------------------------------
    # Connection Lifecycle
    # -------------------------------------------------------------------------

    async def _connect_loop(self) -> None:
        if not self.token:
            self.token = await self._interactive_setup()

        self._session = aiohttp.ClientSession()

        try:
            # WebSocket connects with token as query param
            ws_target = f"{self.ws_url}?token={self.token}"
            async with self._session.ws_connect(ws_target) as ws:
                self._ws = ws

                # Join configured rooms
                for room in self.rooms:
                    await self.send_ws({"type": "join", "room": room})

                # Fire on_start callbacks
                for start_handler in self._handlers_start:
                    asyncio.create_task(start_handler())

                async for msg in ws:
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        try:
                            payload = json.loads(msg.data)
                            await self._handle_message_frame(payload)
                        except json.JSONDecodeError:
                            continue
                    elif msg.type in (
                        aiohttp.WSMsgType.CLOSED,
                        aiohttp.WSMsgType.ERROR,
                    ):
                        break
        finally:
            if self._session and not self._session.closed:
                await self._session.close()

    async def start(self) -> None:
        """Starts client loop with automatic backoff reconnection."""
        self._running = True
        backoff = 1
        while self._running:
            try:
                await self._connect_loop()
                backoff = 1
            except asyncio.CancelledError:
                break
            except Exception as e:
                print(
                    f"[Client] Connection dropped ({e}), retrying in {backoff}s...",
                    file=sys.stderr,
                )
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30)

    def run(self) -> None:
        """Synchronous entrypoint."""
        try:
            asyncio.run(self.start())
        except KeyboardInterrupt:
            print("\nBot stopped.")
