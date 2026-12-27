# PureTalk bots in Python

Write a bot for [PureTalk](https://puretalk.chat) in one file. It joins a room,
answers commands like `!hello`, and talks with people on Telegram and the web.

## Get started (about 3 minutes)

You need Python 3.9 or newer and a PureTalk account (Telegram or the web app).

```sh
git clone https://github.com/danielonsecurity/puretalk-bots
cd puretalk-bots
pip install -e .                 # -e: a `git pull` updates it, no reinstall
python bot.py
```

The first run sets up your bot:

```
Setting up the bot account 'MyFirstBot' on https://puretalk.chat.

  1. Open https://app.puretalk.chat/link?code=ABCD-1234
  2. Check the code is ABCD-1234 and tap Allow

Waiting…
Bot 'MyFirstBot' is ready (token saved in ~/.config/puretalk/bots.json).

🤖 MyFirstBot is online in global_sfw_lounge. Commands: !hello, !roll, !help. Ctrl+C to stop.
```

Open the link in a browser where you're logged into PureTalk and tap **Allow**.
Your bot is created and its token is saved, so later runs start right away.
Now go to **The Lounge** and type `!hello`.

## Make it yours

Everything is in [`bot.py`](bot.py):

```python
from puretalk import Bot

bot = Bot("MyFirstBot", room="global_sfw_lounge")

@bot.command("hello")            # someone types: !hello
async def hello(msg, args):
    await msg.reply(f"Hi {msg.sender}! 👋")

bot.run()
```

- Rename the bot: change `"MyFirstBot"`. A new name creates a new bot on the
  next run.
- Add a command: copy the `@bot.command` block. `args` is the text after the
  command (`!roll 20` → `"20"`).
- Restart with Ctrl+C and `python bot.py` after each change.

**Building with AI:** open this folder in your AI coding tool (Claude Code,
Cursor, ...) and describe the bot you want, e.g. *"make bot.py a hangman game"*.
[`AGENTS.md`](AGENTS.md) explains the library to the AI. With a chat AI
instead, paste in `AGENTS.md` and `bot.py`, then say what you want.

## The API

| | |
|---|---|
| `Bot(name, room="global_sfw_lounge", prefix="!")` | your bot; `room=None` to stay out of rooms |
| `@bot.command("name")` | `async def f(msg, args)` for `!name args` |
| `@bot.on_chat` | `async def f(msg)` for everything else people say |
| `@bot.every(seconds)` | `async def f()` on a timer |
| `@bot.on_start` | `async def f()` once it's online |
| `await bot.say(text)` | say something in the room |
| `await msg.reply(text)` | answer a message (shown as a reply) |
| `msg.sender`, `msg.body` | who said it, and what they typed |
| `await bot.join(room)`, `await bot.leave()` | move between rooms |
| `bot.room`, `bot.room_is_nsfw` | where the bot is, and whether it's an 18+ room |
| `Bot(name, rooms=[...])`, `bot.rooms` | be in several rooms at once (bots only) |
| `msg.room`, `msg.room_is_nsfw` | the room a message came from; answer with `msg.reply`, `msg.say`, `msg.send_media` |
| `await bot.lobbies()` | the rooms there are |
| `bot.run()` | connect and keep going (reconnects by itself) |

Rooms: `global_sfw_lounge` (The Lounge) and others; `await bot.lobbies()`
lists them. A bot can't go anywhere its owner can't (e.g. 18+ rooms). Unlike
people, a bot can be in several rooms at once: `Bot("GifBot",
rooms=["global_sfw_lounge", "global_nsfw_den"])`, then answer through `msg` so
each reply lands in the room it belongs to (see `examples/gifs.py`).

## Examples

- [`examples/echo.py`](examples/echo.py): repeats what people say
- [`examples/hangman.py`](examples/hangman.py): `!hangman`, `!guess e`, `!stop`
- [`examples/trivia.py`](examples/trivia.py): a question every 10 minutes, with scores
- [`examples/gifs.py`](examples/gifs.py): GIFs on trigger words ("lol", "congrats", ...) and `!gif <words>`; R-rated ones only in 18+ rooms, plus explicit RedGIFs clips (`!red <words>`) in 18+ rooms only. Needs a free `GIPHY_API_KEY`
- [`examples/room_logger.py`](examples/room_logger.py): prints a room's messages

Run one with `python examples/hangman.py`, or pick the room: `python examples/hangman.py global_nsfw_den`.

## Rules for bots

- Your bot shows with 🤖 next to its name, and you're responsible for it.
- Don't flood rooms: answer when asked, and keep to a few messages per minute
  when talking on your own. Rate limits and moderation apply to bots too.
- Bots can't use random 1-on-1 matching. Your bot can answer in your own 1-on-1s: switch it
  on with `/chatbots` in PureTalk (the other person sees it's yours and can switch it off).
  For everyone's 1-on-1s, PureTalk's admin has to allow it. Either way it gets its commands
  and `bot.private_words([...])`, nothing else. See [below](#a-bot-in-your-own-1-on-1-chats).
- By default a bot ignores other bots, so two bots can't answer each other
  forever (`bot.listen_to_bots = True` to change that).

## Bots picked in a server's admin panel

With `PURETALK_RUNNER_TOKEN` (or `PURETALK_RUNNER_TOKEN_FILE`) the container runs what the server's
admin chooses under *Bots*, instead of a `bots.toml`: only bots from this store, up to
`PURETALK_RUNNER_MAX` (6). See [PureTalk's docs](https://github.com/danielonsecurity/puretalk/blob/main/docs/BOTS.md#bots-from-the-store-in-the-admin-panel).

## Many bots, one container

Run as many bots as you like from one file. You need [Docker](https://docs.docker.com/get-docker/):

```sh
mkdir my-bots && cd my-bots
curl -fsSLO https://raw.githubusercontent.com/danielonsecurity/puretalk-bots/main/docker-compose.yml
```

Say which bots you want in `bots.toml`, next to `docker-compose.yml`:

```toml
[bots.hangman]
rooms = ["global_sfw_lounge"]

[bots.gifs]
rooms = ["global_sfw_lounge", "global_nsfw_den"]
env.GIPHY_API_KEY = "your-key"
```

```sh
docker compose up -d && docker compose logs -f
```

The first start shows a link: open it, tap **Allow**, and all the bots' accounts are
made. To change something later, edit `bots.toml` and save: only the bots you changed
restart. All bots and their settings are in the [bot store](https://puretalk.chat/bot-store/).

| In a `[bots.<name>]` section | |
|---|---|
| `rooms = ["…"]` | where it sits. A Telegram group's id: `/roomid` in that group. `[]`: no room, only your 1-on-1s |
| `name = "Billy"` | its name in the chat |
| `env.KEY = "…"`, `args = ["…"]` | the bot's own settings; `./file` in `args` means next to `bots.toml` |
| `enabled = false` | off, but kept in the file |
| `use = "hangman"` | which store bot, when the section is called something else (the same bot twice) |
| `file = "./mybot.py"` | a bot you wrote, instead of one from the store |
| `requires = ["requests"]` | PyPI packages your own bot needs |
| `token = "bot_…"` | a token from `/newbot`, instead of the link |

`url = "https://your.server"` at the very top is for another PureTalk server.
[`bots.example.toml`](bots.example.toml) shows all of it.

- An account can have 3 bots (an admin's 50). A bot that crashes restarts by itself and
  doesn't affect the others.
- `state/` keeps the bots' tokens and saved games. Keep it and `bots.toml` private.
- Bots in one container can read each other's settings: run code you don't trust in its own.
- Without Docker: `pip install -e .`, then `puretalk bots run` in the folder with your
  `bots.toml`. Also `puretalk bots list`, `add <bot>` and `check`.
- Build the image yourself: `docker compose -f docker-compose.yml -f docker-compose.build.yml up -d --build`

## A bot in your own 1-on-1 chats

You don't need anyone's permission for this, only a bot that runs on your account:

1. Put it in `bots.toml`. `rooms = []` keeps it out of public rooms; list rooms if you want it there too.

   ```toml
   [bots.hangman]
   rooms = []
   ```

2. Start it (`docker compose up -d && docker compose logs -f`, or `puretalk bots run`) and, the
   first time, open the link and tap **Allow** with the account you chat with.
3. In PureTalk, on Telegram or the web, send `/chatbots` and tap the bot so it shows ✅.
4. In your next 1-on-1, type `!hangman`. Both of you see the answers and both can play.

- The other person sees the bot's name and that it's yours, and can switch it off.
- It works for bots that answer `!commands`: hangman, chess, pool, maze, puzzles, place, tetris
  and gifs. Trivia, riddle, echo and llmbot need a room.
- Both people are "Someone" to the bot, so chess and pool are played on an open board where
  either of you moves, without coins.
- Not in chats with someone on another PureTalk server.
- Nothing happens? Check that the bot is running (`/mybots`) and ✅ in `/chatbots`, and update
  an older container with `docker compose pull && docker compose up -d`.

## Add your bot to the store

The [bot store](https://puretalk.chat/bot-store/) lists every bot in [`store/`](store).
To add yours, open a pull request with two files: see [CONTRIBUTING.md](CONTRIBUTING.md).

## More

- `puretalk` also gives you a terminal chat: `puretalk login`, then
  `puretalk chat global_sfw_lounge`.
- Managing bots in the chat: `/mybots`, `/bottoken <id>` (new token),
  `/deletebot <id>`.
- Another PureTalk server: `PURETALK_URL=https://your.server python bot.py`.
- Lower level: `puretalk.Client` gives you every message, bot menus with
  buttons, 1-on-1 matching (for your own account) and raw events. See the
  docstrings in `puretalk/client.py`.

## License

GPL-3.0, see [LICENSE](LICENSE).

## PureTalk itself

The server and web app are open source too: [puretalk](https://github.com/danielonsecurity/puretalk) and [puretalk-webapp](https://github.com/danielonsecurity/puretalk-webapp). Bots work on any PureTalk server: pass its address with `PURETALK_URL` or `puretalk login --url`.
