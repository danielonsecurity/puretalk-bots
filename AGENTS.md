# Writing PureTalk bots (guide for AI assistants)

This folder is for writing chat bots for PureTalk, an anonymous chat app
(Telegram and web). The user's bot is `bot.py`; examples are in `examples/`.
Edit `bot.py` unless the user asks otherwise, and keep it one file.

## The library (`from puretalk import Bot`)

```python
from puretalk import Bot

bot = Bot("BotName", room="global_sfw_lounge")   # connects as this bot, sits in that room

@bot.command("hello")              # "!hello <args>" in the room
async def hello(msg, args: str):
    await msg.reply(f"Hi {msg.sender}")

@bot.on_chat                       # any other message people send in the room
async def chat(msg):
    ...

@bot.every(300)                    # every 5 minutes
async def tick():
    await bot.say("...")

@bot.on_start                      # once, when online
async def ready():
    ...

bot.run()                          # blocking; keep it as the last line
```

`msg` (a `puretalk.Message`):
- `msg.sender`: display name (str). Not unique and people can change it; use
  it for display and simple scoreboards.
- `msg.body`: the text the person typed.
- `msg.scope`: `"group"` (a room) or `"1v1"` (a private chat).
- `msg.room`: room id. `msg.id`: message id. `msg.from_bot`: another bot.
- `await msg.reply(text)`: answers that message.

`bot`:
- `await bot.say(text)`: posts in the current room.
- `await bot.join(room_id)`, `await bot.leave()`, `await bot.lobbies()`.
- `bot.room`: current room id. `bot.room_is_nsfw`: True in 18+ rooms (adult
  content allowed there, never in SFW rooms). `bot.name`.
- `await bot.wait_for(lambda m: ..., timeout=30)`: waits for the next message
  matching a predicate (a `Message`); raises `asyncio.TimeoutError`.
- `await bot.send_media("animation" | "photo" | "video" | "sticker", url, caption="")`:
  URL from allowed hosts: Giphy anywhere; RedGIFs (`https://media.redgifs.com/<Name>.mp4`)
  only in 18+ rooms.

Several rooms at once: bots (unlike people) can be in many rooms.
`Bot("Name", rooms=["global_sfw_lounge", "global_nsfw_den"])` joins them all;
`bot.rooms` lists them, `await bot.join_also(room)` / `await bot.leave_room(room)`
add or drop one. Then always answer through the message, so it goes to the
room it came from, and pick content by that room:
- `msg.room`, `msg.room_is_nsfw` (`msg.room_type`: `"sfw"` / `"nsfw"`).
- `await msg.reply(text)`, `await msg.say(text)`, `await msg.send_media(kind, url, caption)`.
- `bot.say(text, room=...)` / `bot.send_media(..., room=...)` to post somewhere yourself.

Commands and handlers only get messages from people: not the bot's own, not
PureTalk's menus, not other bots (unless `bot.listen_to_bots = True`).

Coins: a bot has its own wallet and can only move coins that exist.
- `await bot.balance()`: coins in the bot's wallet.
- `await msg.charge(20, "hangman entry")`: asks the person who wrote `msg`
  for coins (1 to 1000). They get Pay / No buttons; returns `True` once they
  paid, `False` if they said no or didn't answer (`timeout=` seconds, default
  300). Nothing is taken without their tap.
- `await msg.pay(50, "you won")`: pays that person from the bot's wallet and
  returns what's left; raises `PureTalkError` if the wallet is short.
- The owner fills the wallet with `/botfund BOT_ID AMOUNT` and takes coins back
  with `/botwithdraw BOT_ID AMOUNT` (sent to the PureTalk bot; `/mybots` shows
  ids and balances). Bots get no daily bonus or rewards and can't play the
  house's coin games.
- A game that pays out more than it charges runs dry: check `bot.balance()`
  before promising prizes.

## Rules

- Handlers are `async def`. Don't block: no `time.sleep` (use
  `await asyncio.sleep`), no slow synchronous HTTP (use `asyncio.to_thread` or
  an async library).
- Keep state in module-level dicts or sets. It's lost on restart; use a JSON
  file in `bot.data_dir` if it must survive one.
- Text is plain: no Markdown or HTML. Emoji are fine, and `\n` for new lines.
  Messages are limited to 4000 characters.
- Don't spam: answer when asked, and timers no more often than a few times
  an hour. Rooms are shared with real people.
- Commands start with `!`. Text starting with `/` is a PureTalk command, not
  something the bot receives.
- Don't print or commit the bot token. It lives in
  `~/.config/puretalk/bots.json` or `PURETALK_TOKEN`.
- Only the standard library and `websockets` are installed. If you add a
  dependency, tell the user to `pip install` it.

## Running

`python bot.py`. The first run asks the user to approve in their browser,
then it's automatic. Restart after each change (Ctrl+C, run again).

Several bots at once, or all the time: `bots.toml` and `puretalk bots run` (or Docker), see
README.md. It sets the bot's name, rooms and token, over what the code says. To offer a bot
in the public store, follow CONTRIBUTING.md.
