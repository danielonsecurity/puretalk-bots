# Add your bot to the bot store

The store on [puretalk.chat/bot-store](https://puretalk.chat/bot-store/) lists the bots in
[`store/`](store). Yours needs two files in a pull request:

1. **The bot**: one Python file, `examples/yourbot.py`, using the `puretalk` library.
2. **Its card**: `store/yourbot.toml`:

```toml
name = "Coin flip"
icon = "🪙"
category = "fun"                      # games, fun, ai or tools
tagline = "Heads or tails, settled."  # one line
description = "What it does and why it's fun, in two or three sentences."
author = "your-github-name"
file = "examples/coinflip.py"
bot_name = "CoinFlipBot"              # its usual name in the chat
commands = [
  ["!flip", "flip a coin"],
]

# Only if it applies:
# rooms = "one"                       # it can't work in several rooms at once
# private = true                     # it works in 1-on-1s: people only use its !commands there,
#                                    # and everyone is called "Someone"
# adult = true                        # it posts adult content in 18+ rooms
# requires = ["pillow"]               # packages from PyPI
# image = "store/yourbot.png"         # a picture or GIF, up to 1 MB
# [[settings]]                        # one bots.toml line people fill in; repeat for more
# line = 'env.API_KEY = "your-key"'
# help = "Where to get the key."
# required = true
```

Then:

```sh
pip install -e .
python store/build.py            # checks the card and updates store/index.json
puretalk bots add yourbot        # try it the way others will run it
puretalk bots run
```

Commit the bot, its card and `store/index.json`, and open the pull request. Once merged,
the bot is in the store, and in the Docker image a few minutes later.

## What gets accepted

- It answers through `msg` (`msg.reply`, `msg.send_media`), so it works in several rooms.
- It answers when asked and doesn't flood; on its own, a few messages an hour at most.
- Adult content only where `msg.room_is_nsfw`, and never anything involving minors.
- It doesn't log or keep what people write. If it sends messages to another service (an AI
  model, say), the description says so.
- Keys and settings come from the environment (`os.environ`), never from the code. Files go
  in `bot.data_dir`.
- Readable code: people run it on their own computers. No downloading and running other code.
- The code is yours to share under the GPL-3.0, like the rest of this repository.
