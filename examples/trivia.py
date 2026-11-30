"""Asks a question every 10 minutes; the first right answer wins. Shows timers and state."""

import random

import sys

from puretalk import Bot

bot = Bot("TriviaBot", room=sys.argv[1] if len(sys.argv) > 1 else "global_sfw_lounge")  # e.g. python trivia.py global_nsfw_den
QUESTIONS = [("What is the capital of France?", "paris"), ("How many legs does a spider have?", "8"), ("What planet is known as the red planet?", "mars")]
current = {}
scores = {}


@bot.every(600)
async def ask():
    q, a = random.choice(QUESTIONS)
    current.update(q=q, a=a)
    await bot.say(f"❓ {q}")


@bot.on_chat
async def answer(msg):
    if current and msg.body.strip().lower() == current["a"]:
        scores[msg.sender] = scores.get(msg.sender, 0) + 1
        current.clear()
        await msg.reply(f"✅ Correct! {msg.sender} has {scores[msg.sender]} point(s).")


@bot.command("scores")
async def show(msg, args):
    top = sorted(scores.items(), key=lambda kv: -kv[1])[:5]
    await bot.say("🏆 " + (", ".join(f"{n}: {s}" for n, s in top) or "no scores yet"))


bot.run()
