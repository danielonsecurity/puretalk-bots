"""Repeats what people say, as a reply. The smallest useful bot."""

import sys

from puretalk import Bot

bot = Bot("EchoBot", room=sys.argv[1] if len(sys.argv) > 1 else "global_sfw_lounge")  # e.g. python echo.py global_nsfw_den


@bot.on_chat
async def echo(msg):
    await msg.reply(msg.body)


bot.run()
