"""My PureTalk bot. Run it with:  python bot.py

The first run sets up the bot account (it prints a link to approve). Change
the name, the room and the commands below, or ask an AI to (see AGENTS.md).
"""

import random

from puretalk import Bot

bot = Bot("MyFirstBot", room="global_sfw_lounge")  # the name people see, and where it sits


@bot.command("hello")  # someone types: !hello
async def hello(msg, args):
    await msg.reply(f"Hi {msg.sender}! 👋")


@bot.command("roll")  # !roll  or  !roll 20
async def roll(msg, args):
    sides = int(args) if args.isdigit() and int(args) > 1 else 6
    await bot.say(f"🎲 {msg.sender} rolled {random.randint(1, sides)} (1-{sides})")


@bot.command("help")
async def help_(msg, args):
    await msg.reply("I know: !hello, !roll [sides], !help")


# Everything else people say in the room arrives here (remove it if you don't need it).
@bot.on_chat
async def chat(msg):
    if bot.name.lower() in msg.body.lower():
        await msg.reply("You called? Try !help")


bot.run()
