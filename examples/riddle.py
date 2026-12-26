"""A riddle with a prize: the first person to solve it gets the coins.

Any kind of riddle: a cipher, a word puzzle, a trivia question, a link to an
image... You give the riddle, the hints and the answer when you start the bot:

    python examples/riddle.py global_nsfw_den \\
        --riddle "I speak without a mouth and hear without ears. What am I?" \\
        --hint "You'll find me in the mountains" \\
        --hint "Shout and I answer" \\
        --answer "an echo"

Options:
  --hint TEXT       as many as you like, given out in this order
  --prize N         coins to win (default: everything in the bot's wallet)
  --hint-every MIN  minutes between hints, the first one too (default 5)

Fill the wallet first: /botfund BOT_ID AMOUNT to the PureTalk bot (/mybots shows
the id). Each hint takes an equal share off the prize: with 3 hints it goes
100% → 75% → 50% → 25%. What hints take off stays in the wallet for your next
riddle. Started without --riddle, the bot picks up the unsolved riddle it saved
in riddle.json (next to this file), or waits for you to start a new one.

In the room: !riddle (the riddle, the prize, the hints so far), !hint, !solve <answer>.
Answers are compared on letters and digits only: case, spaces and punctuation
don't matter. Words like "a", "an" and "the" at the start don't either.
"""

import argparse
import json
import os
import re
import time
from pathlib import Path

from puretalk import Bot, PureTalkError

parser = argparse.ArgumentParser(description="A riddle with a coin prize for PureTalk.")
parser.add_argument("room", nargs="?", default="global_sfw_lounge")
parser.add_argument("--riddle", help="what people see (\\n for a new line)")
parser.add_argument("--answer", help="the one accepted solution")
parser.add_argument("--hint", action="append", default=[], help="a hint (repeat for more)")
parser.add_argument("--prize", type=int, help="coins to win (default: the whole wallet)")
parser.add_argument("--hint-every", type=float, default=5, help="minutes between hints (default 5)")
opts = parser.parse_args()
if bool(opts.riddle) != bool(opts.answer):
    parser.error("--riddle and --answer go together")

bot = Bot("RiddleBot", room=opts.room)
STATE_FILE = Path(os.environ.get("PURETALK_DATA") or Path(__file__).parent) / "riddle.json"
MAX_PAYMENT = 1000  # PureTalk's limit for one payment; bigger prizes go in parts
KEYS = {"riddle", "answer", "hints", "prize", "hint_every", "used", "last_hint"}

state = {}  # the KEYS above; empty when there's no riddle
solving = False  # set while the winner is paid, so two right answers can't both win


# Run by `puretalk bots run`, a restart (or a reboot) starts this again with the same riddle:
# go on with it, or, once solved, don't pay for it twice.
SUPERVISED = bool(os.environ.get("PURETALK_DATA"))
source = json.dumps([opts.riddle, opts.answer, opts.hint, opts.prize, opts.hint_every])


def save():
    STATE_FILE.write_text(json.dumps({**state, "source": source}))


def load():
    try:
        return json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        return {}


def normal(text):
    """'The Echo!' and 'echo' are the same answer."""
    text = re.sub(r"^(a|an|the)\s+", "", text.strip().lower())
    return re.sub(r"[^a-z0-9]", "", text)


def prize():
    """Each hint takes an equal share: with 3 hints, 100% → 75% → 50% → 25%."""
    total = len(state["hints"])
    return int(state["prize"] * (1 - state["used"] / (total + 1)))


def board():
    lines = [f"🧩 {state['riddle']}", f"💰 Prize: {prize()} coins"]
    if state["hints"]:
        lines[-1] += f"   💡 hints: {state['used']}/{len(state['hints'])}"
    lines += [f"💡 {h}" for h in state["hints"][: state["used"]]]
    more = " !hint helps, but the prize shrinks." if state["used"] < len(state["hints"]) else ""
    lines.append(f"Answer with !solve <answer>.{more}")
    return "\n".join(lines)


@bot.on_start
async def ready():
    saved = load()
    if opts.riddle and not (SUPERVISED and saved.get("source") == source):  # a new riddle from the command line replaces any saved one
        coins = await bot.balance()
        amount = opts.prize or coins
        if amount < 1 or amount > coins:
            print(f"The wallet has {coins} coins, not enough for a prize of {amount}. Fill it with /botfund first.")
            raise SystemExit(1)
        state.update(riddle=opts.riddle.replace("\\n", "\n"), answer=opts.answer, hints=opts.hint,
                     prize=amount, hint_every=opts.hint_every * 60, used=0, last_hint=time.time())
        save()
        await bot.say(f"New riddle! The first one to solve it wins {amount} coins.\n{board()}")
        return
    if KEYS <= saved.keys():  # skip a file from an older version of this bot
        state.update({k: saved[k] for k in KEYS})
    if state:
        print("Picked up the saved riddle.")
    else:
        print("This riddle was solved: give me a new one." if saved.get("source") == source and opts.riddle else "No riddle: start me with --riddle and --answer.")


@bot.command("riddle")
async def show(msg, args):
    if not state:
        return await msg.reply("No riddle right now. Watch this room for the next one!")
    await msg.reply(board())


@bot.command("hint")
async def hint(msg, args):
    if not state:
        return
    if state["used"] >= len(state["hints"]):
        return await msg.reply("No more hints. You've got everything you need!" if state["hints"] else "This one has no hints.")
    wait = int(state["last_hint"] + state["hint_every"] - time.time())
    if wait > 0:
        return await msg.reply(f"Next hint in {wait // 60}m {wait % 60}s.")
    state["used"] += 1
    state["last_hint"] = time.time()
    save()
    await bot.say(f"💡 {msg.sender} asked for a hint. The prize drops to {prize()} coins.\n💡 {state['hints'][state['used'] - 1]}")


@bot.command("solve")
async def solve(msg, args):
    global solving
    if not state or solving or not normal(args):
        return
    if msg.scope != "group":
        return await msg.reply("Solve it in the room, so everyone sees who won.")
    if normal(args) != normal(state["answer"]):
        return await msg.reply("❌ Not it.")

    solving = True  # set before any await: nobody else can win meanwhile
    paid = 0
    try:
        amount = min(prize(), await bot.balance())  # in case coins were taken out meanwhile
        while paid < amount:
            part = min(MAX_PAYMENT, amount - paid)
            await msg.pay(part, "riddle prize")
            paid += part
        await bot.say(f"🎉 {msg.sender} solved it: \"{state['answer']}\" and wins {paid} coins!")
    except PureTalkError as e:
        await bot.say(f"🎉 {msg.sender} solved it, but the payout failed ({e}). The owner will sort it out.")
        print(f"Payout to {msg.sender} failed after {paid} coins: {e}")
    finally:
        state.clear()
        save()
        solving = False


bot.run()
