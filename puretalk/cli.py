"""`puretalk` command: log in, list rooms, chat in a room or 1-on-1, or stream messages as JSON.

    puretalk login                      sign in with your account (approve in the browser)
    puretalk login --token bot_...      use a bot token instead
    puretalk rooms                      public rooms you can join
    puretalk chat [ROOM]                interactive chat (joins ROOM first if given)
    puretalk listen [ROOM]              print every message as a JSON line (for scripts)
    puretalk send ROOM TEXT             join ROOM if needed and say TEXT
    puretalk bots run                   run every bot in bots.toml (puretalk bots -h)

In `chat`, lines you type are sent. These are handled locally:
    /join ROOM   /leave   /match   /next   /stop   /rooms   /who
    /b N         press button N of the last menu      /menu   bot menu
    /k N         press reply-keyboard button N         /quit
Any other /command (e.g. /poker, /profile) goes to the bot.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import sys
import threading
import time

from . import config
from .client import Client, Message, PureTalkError, device_login, request

TTY = sys.stdout.isatty()


def c(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if TTY else text


def stamp() -> str:
    return time.strftime("%H:%M")


def print_message(msg: Message, menu: list) -> None:
    if msg.mine:
        print(c("2", f"{stamp()} you: {msg.text}"))
        return
    if msg.is_relay:
        who = msg.sender or "?"
        where = "" if msg.scope == "group" else c("2", " (1-on-1)")
        media = c("2", f" [{msg.media.get('kind')}: {msg.media.get('url')}]") if msg.media else ""
        print(f"{c('2', stamp())} {c('1;36', who)}{where}: {msg.body}{media}")
    else:
        body = msg.text or (f"[{msg.media.get('kind')}]" if msg.media else "")
        if msg.dice:
            body = f"{msg.dice.get('emoji')} rolled {msg.dice.get('value')}"
        print(c("33", f"{stamp()} PureTalk: ") + body.replace("\n", "\n    "))
    if msg.buttons:
        menu.clear()
        menu.append(msg)
        labels = [f"[{i + 1}] {b.text}" for i, b in enumerate(msg.buttons)]
        print(c("35", "    " + "  ".join(labels)) + c("2", "   (/b N to press)"))


async def cmd_rooms(client: Client) -> None:
    for lobby in await client.lobbies():
        kind = lobby.get("type", "")
        print(f"{lobby.get('id'):32} {kind:5} {lobby.get('name') or ''}")


async def chat(client: Client, room: str | None) -> None:
    menu: list = []

    @client.on_message
    def _(msg: Message):
        print_message(msg, menu)

    @client.on_edit
    def _(msg: Message):
        if msg.buttons or not msg.is_relay:
            print_message(msg, menu)

    @client.on_toast
    def _(text: str, alert: bool):
        print(c("33" if alert else "2", f"    » {text}"))

    last_state = {}

    @client.on_state
    def _(st: dict):
        key = (st.get("state"), (st.get("room") or {}).get("id"))
        if key != last_state.get("k"):
            last_state["k"] = key
            room_id = (st.get("room") or {}).get("id")
            partner = (st.get("partner") or {}).get("name")
            where = f" in {room_id}" if room_id else (f" with {partner}" if partner else "")
            print(c("2", f"--- {st.get('state')}{where} ---"))

    await client.start()
    me = client.state.get("nickname")
    print(c("2", f"Connected to {client.url} as {me}. Type /help for commands, /quit to leave."))
    if room:
        await client.join(room)

    loop = asyncio.get_running_loop()
    lines: asyncio.Queue = asyncio.Queue()

    def reader():
        for line in sys.stdin:
            loop.call_soon_threadsafe(lines.put_nowait, line.rstrip("\n"))
        loop.call_soon_threadsafe(lines.put_nowait, None)

    threading.Thread(target=reader, daemon=True).start()

    while True:
        line = await lines.get()
        if line is None or line.strip() == "/quit":
            break
        text = line.strip()
        if not text:
            continue
        try:
            parts = text.split(maxsplit=1)
            cmd, arg = parts[0].lower(), (parts[1] if len(parts) > 1 else "")
            if cmd == "/help":
                print((__doc__ or "").split("In `chat`")[-1])
            elif cmd == "/join" and arg:
                await client.join(arg.strip())
            elif cmd == "/leave" or cmd == "/stop":
                await client.leave()
            elif cmd == "/match":
                await client.match()
            elif cmd == "/next":
                await client.next()
            elif cmd == "/rooms":
                await cmd_rooms(client)
            elif cmd == "/menu":
                await client.menu()
            elif cmd == "/b":
                if not menu:
                    print(c("2", "    no menu with buttons yet"))
                else:
                    which = int(arg) - 1 if arg.isdigit() else arg
                    await menu[0].press(which)
            elif cmd == "/k":
                labels = [b.get("text", b) if isinstance(b, dict) else b for row in client.reply_keyboard for b in row]
                if not arg.isdigit() or not (1 <= int(arg) <= len(labels)):
                    print(c("2", "    keyboard: " + "  ".join(f"[{i + 1}] {t}" for i, t in enumerate(labels))))
                else:
                    await client.send(labels[int(arg) - 1])
            else:
                await client.send(text)
        except (PureTalkError, asyncio.TimeoutError) as e:
            print(c("31", f"    ! {e}"))
    await client.close()


async def listen(client: Client, room: str | None) -> None:
    @client.on_message
    def _(msg: Message):
        out = {"id": msg.id, "time": int(time.time()), "relay": msg.is_relay, "scope": msg.scope, "room": msg.room, "sender": msg.sender, "text": msg.body, "mine": msg.mine}
        if msg.media:
            out["media"] = msg.media
        if msg.buttons:
            out["buttons"] = [{"text": b.text, "data": b.data} for b in msg.buttons]
        print(json.dumps(out, ensure_ascii=False), flush=True)

    await client.start()
    if room:
        await client.join(room)
    await client.run()


async def send_once(client: Client, room: str, text: str) -> None:
    await client.start()
    await client.join(room)
    await client.send(text)
    await asyncio.sleep(1)
    await client.close()


def cmd_login(args) -> None:
    url = (args.url or config.resolve()[0]).rstrip("/")
    if args.token:
        token = args.token
    else:
        name = f"PureTalk CLI on {platform.node() or 'this computer'}"
        res = device_login(
            url,
            name,
            on_code=lambda code, link: print(f"To sign in, open:\n\n    {link}\n\nin a browser where you're logged in to PureTalk, and allow the code {c('1', code)}.\nWaiting..."),
        )
        token = res["session_id"]
    me = request(url, "GET", "/api/auth/me", None, token).get("user", {})
    cfg = config.load()
    cfg.update({"url": url, "token": token})
    config.save(cfg)
    print(f"Logged in to {url} as {me.get('profile', {}).get('nickname') or me.get('id')}. Saved to {config.config_path()}")


def cmd_logout(args) -> None:
    url, token = config.resolve(args.url)
    if token and not token.startswith("bot_"):
        try:
            request(url, "POST", "/api/auth/logout", {}, token)
        except PureTalkError:
            pass
    cfg = config.load()
    cfg.pop("token", None)
    config.save(cfg)
    print("Logged out.")


def main(argv=None) -> None:
    args_in = sys.argv[1:] if argv is None else list(argv)
    if args_in[:1] == ["bots"]:  # its own command line (fleet.py)
        from . import fleet

        return fleet.main(args_in[1:])
    p = argparse.ArgumentParser(prog="puretalk", description="PureTalk from the command line.", formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    p.add_argument("--url", help="instance URL (default: saved login, $PURETALK_URL or https://puretalk.chat)")
    p.add_argument("--token", help="token to use instead of the saved login ($PURETALK_TOKEN)")
    p.add_argument("--debug", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    lp = sub.add_parser("login", help="sign in (approve in the browser), or save a --token")
    lp.add_argument("--token", dest="token")
    sub.add_parser("logout")
    sub.add_parser("whoami")
    sub.add_parser("rooms", help="list public rooms")
    cp = sub.add_parser("chat", help="interactive chat")
    cp.add_argument("room", nargs="?")
    lp2 = sub.add_parser("listen", help="print messages as JSON lines")
    lp2.add_argument("room", nargs="?")
    sp = sub.add_parser("send", help="say something in a room")
    sp.add_argument("room")
    sp.add_argument("text")
    args = p.parse_args(argv)

    try:
        if args.cmd == "login":
            return cmd_login(args)
        if args.cmd == "logout":
            return cmd_logout(args)
        client = Client(args.url, args.token, debug=args.debug)
        if args.cmd == "whoami":
            me = request(client.url, "GET", "/api/auth/me", None, client.token).get("user", {})
            print(json.dumps({"id": me.get("id"), "nickname": me.get("profile", {}).get("nickname"), "state": me.get("state"), "status": me.get("account_status")}, indent=2))
            return
        runner = {
            "rooms": lambda: cmd_rooms_once(client),
            "chat": lambda: chat(client, args.room),
            "listen": lambda: listen(client, args.room),
            "send": lambda: send_once(client, args.room, args.text),
        }[args.cmd]
        asyncio.run(runner())
    except KeyboardInterrupt:
        pass
    except PureTalkError as e:
        print(f"puretalk: {e}", file=sys.stderr)
        sys.exit(1)


async def cmd_rooms_once(client: Client) -> None:
    await cmd_rooms(client)


if __name__ == "__main__":
    main()
