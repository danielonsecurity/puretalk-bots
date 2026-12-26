"""Posts a GIF when someone says a trigger word, or on `!gif <anything>`.

GIPHY (free key: https://developers.giphy.com -> Create an API key, "API" type):
SFW rooms only get G-rated GIFs, 18+ rooms (the NSFW Den) up to R-rated.

RedGIFs (no key needed): explicit GIFs, in 18+ rooms only, for `!red <words>` and
the NSFW trigger words. PureTalk refuses RedGIFs links anywhere else too. Only
clips from RedGIFs-verified creators are used, minus anything tagged with words
from BLOCKED (teen, school, step-family, non-consent, ...): keep that list strict.

    GIPHY_API_KEY=... python examples/gifs.py global_nsfw_den,global_sfw_lounge   # one bot, both rooms
"""

import asyncio
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional

from puretalk import Bot

API_KEY = os.environ.get("GIPHY_API_KEY") or sys.exit("Set GIPHY_API_KEY (free at https://developers.giphy.com)")

# One room, or several at once (comma-separated): e.g. global_nsfw_den,global_sfw_lounge.
# Bots can be in many rooms; each message says which one, and whether it's 18+.
bot = Bot("GifBot", rooms=(sys.argv[1] if len(sys.argv) > 1 else "global_sfw_lounge").split(","))

# Trigger word -> what to search for. Matched as whole words, any case.
TRIGGERS = {
    "lol": "laughing",
    "lmao": "laughing hard",
    "wtf": "confused wtf",
    "omg": "omg shocked",
    "facepalm": "facepalm",
    "congrats": "congratulations",
    "happy birthday": "happy birthday",
    "good morning": "good morning",
    "good night": "good night",
    "mind blown": "mind blown",
    "party": "party",
    "coffee": "coffee",
    "pizza": "pizza",
    "cat": "funny cat",
    "dog": "funny dog",
    "rip": "rip",
    "yay": "celebrate",
    "bruh": "bruh",
}
# Extra triggers only in 18+ rooms, answered from RedGIFs.
NSFW_TRIGGERS = {
    "horny": "horny",
    "thirsty": "tease",
    "sexy": "sexy",
    "spank": "spanking",
    "naughty": "naughty",
    "booty": "ass",
    "hot damn": "hot",
    "kinky": "kinky",
}

# RedGIFs clips whose tags, niches or description contain any of these are skipped,
# and searches containing them aren't made.
BLOCKED = [
    # anything that could read as underage
    "teen", "young", "school", "student", "college", "barely", "18yo", "19yo", "loli", "shota",
    "ddlg", "ageplay", "age play", "little", "babysit", "virgin", "tiny", "innocent",
    # family roleplay
    "step", "incest", "fauxcest", "family", "sister", "brother", "cousin", "daughter",
    # no consent
    "rape", "forced", "force", "noncon", "non-con", "cnc", "sleep", "drunk", "passed out", "hypno",
    "unaware", "hidden", "spy", "voyeur", "upskirt", "creep", "candid", "leak", "revenge",
    # real people who didn't post it, animals
    "celeb", "deepfake", "fake", "animal", "bestial", "zoo", "beast",
]

ROOM_COOLDOWN = 60       # seconds between trigger GIFs in the room (commands ignore it)
WORD_COOLDOWN = 10 * 60  # the same trigger word fires at most this often
TRIGGER_CHANCE = 0.5     # not every "lol" needs a GIF

last_gif: dict = {}  # room -> time
last_word: dict = {}  # "room|word" -> time


def fetch_json(url: str, headers: Optional[dict] = None) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "PureTalk-GifBot/1.0", **(headers or {})})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)


# -- GIPHY --------------------------------------------------------------------------

def giphy(query: str, nsfw: bool) -> Optional[str]:
    """A random GIPHY GIF for `query` at the room's rating, or None."""
    rating = "r" if nsfw else "g"
    params = urllib.parse.urlencode({"api_key": API_KEY, "q": query, "limit": 25, "rating": rating, "lang": "en"})
    gifs = fetch_json(f"https://api.giphy.com/v1/gifs/search?{params}")["data"]
    if not gifs:
        return None
    return f"https://media.giphy.com/media/{random.choice(gifs)['id']}/giphy.gif"


# -- RedGIFs ------------------------------------------------------------------------

_red_token = {"value": None, "at": 0.0}


def _redgifs_token(fresh: bool = False) -> str:
    if fresh or not _red_token["value"] or time.time() - _red_token["at"] > 12 * 3600:
        _red_token["value"] = fetch_json("https://api.redgifs.com/v2/auth/temporary")["token"]
        _red_token["at"] = time.time()
    return _red_token["value"]


def _labels(gif: dict) -> str:
    return " ".join([*gif.get("tags", []), *gif.get("niches", [])]).lower()


def _allowed(gif: dict) -> bool:
    if not gif.get("verified") or gif.get("type") != 1:  # verified creators, videos only
        return False
    words = f"{_labels(gif)} {gif.get('description') or ''}".lower()
    return not any(b in words for b in BLOCKED)


def _redgifs_api(path: str, **params):
    url = f"https://api.redgifs.com/v2/{path}?{urllib.parse.urlencode(params)}"
    try:
        return fetch_json(url, {"Authorization": f"Bearer {_redgifs_token()}"})
    except urllib.error.HTTPError as e:
        if e.code != 401:
            raise
        return fetch_json(url, {"Authorization": f"Bearer {_redgifs_token(fresh=True)}"})


def _alike(a: str, b: str) -> bool:
    """Forms of one word: "spanking" and "spanked", "dance" and "dancing"."""
    n = max(4, len(a) - 3)
    return a == b or (min(len(a), len(b)) >= 4 and a[:n] == b[:n])


def _redgifs_tags(query: str) -> tuple:
    """The tags to search: RedGIFs' own spelling ("lap dance" is "Lapdance" there) and
    related ones, then, for when those don't give much, the words as typed, joined, and
    one by one, longest first."""
    words = re.findall(r"\w+", query.lower())
    if not words:
        return [], []
    try:
        names = [s["text"] for s in _redgifs_api("search/suggest", query=" ".join(words)) if s.get("type") == "tag"]
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise
        names = []  # it only helps: search without it

    def spelled(text: str) -> str:
        plain = re.sub(r"\W", "", text)
        return next((n for n in names if re.sub(r"\W", "", n.lower()) == plain), text.title())

    first = spelled(" ".join(words))
    related = [
        n for n in names
        if n != first and "/" not in n and not any(b in n.lower() for b in BLOCKED)
        and any(len(w) > 2 and _alike(w, x) for x in re.findall(r"\w+", n.lower()) for w in words)
    ]
    main = [first, *related[:2]]
    more = []
    if len(words) > 1:
        more = [" ".join(words).title(), "".join(words).title()]
        more += [spelled(w) for w in sorted(words, key=len, reverse=True) if len(w) > 2]
    return main, [t for t in dict.fromkeys(more) if t not in main][: 5 - len(main)]


def redgifs(query: str, nsfw: bool) -> Optional[str]:
    """A random allowed RedGIFs clip for `query` (18+ rooms only), or None."""
    if not nsfw or any(b in query.lower() for b in BLOCKED):
        return None
    gifs = []
    main, more = _redgifs_tags(query)
    for tag in main + more:
        if tag not in main and len(gifs) >= 30:
            break
        # verified=y: only creators RedGIFs has verified. trending: from all years
        # (top7 and top28 only hold clips made in the last days).
        data = _redgifs_api("gifs/search", tags=tag, count=80, order="trending", verified="y")
        gifs += [g for g in data.get("gifs", []) if _allowed(g)]
    if not gifs:
        return None
    sd = random.choice(gifs).get("urls", {}).get("sd") or ""
    # Only plain media.redgifs.com/<Name>.mp4 links get through PureTalk.
    return sd if re.fullmatch(r"https://media\.redgifs\.com/[A-Za-z0-9-]+\.mp4", sd) else None


# -- posting ------------------------------------------------------------------------

async def post(msg, query: str, caption: str = "", source=giphy) -> bool:
    """Finds a GIF for the room `msg` came from, and posts it there."""
    url = None
    for attempt in range(3):  # ride out a network or DNS hiccup
        try:
            url = await asyncio.to_thread(source, query, msg.room_is_nsfw)
            break
        except urllib.error.HTTPError:
            raise  # 401/403: wrong key, 429: over the API's limit (retrying won't help)
        except OSError as e:
            if attempt == 2:
                print(f"[GifBot] can't reach {source.__name__}: {e}")
                return False
            await asyncio.sleep(2)
    if url:
        await msg.send_media("animation", url, caption)
    return bool(url)


bot.private_words(TRIGGERS, NSFW_TRIGGERS)


def triggers(nsfw: bool) -> dict:
    return {**TRIGGERS, **NSFW_TRIGGERS} if nsfw else TRIGGERS


@bot.command("gif")
async def gif(msg, args):
    if not args:
        extra = f" In here, {bot.prefix}red <words> gets the explicit kind 🔞" if msg.room_is_nsfw else ""
        await msg.reply(f"Try {bot.prefix}gif dancing penguin. I also react to words like: {', '.join(sorted(triggers(msg.room_is_nsfw)))}.{extra}")
        return
    if not await post(msg, args[:80], args[:80] if msg.is_private else f"{msg.sender}: {args[:80]}"):
        await msg.reply(f"No GIF found for {args[:80]!r} 🤷")


@bot.command("red", "nsfw")
async def red(msg, args):
    if not msg.room_is_nsfw:
        await msg.reply("🔞 That one is off in this chat: it needs NSFW on for both of you." if msg.is_private else "🔞 That one only works in 18+ rooms.")
        return
    if not args:
        await msg.reply(f"Try {bot.prefix}red spanking")
        return
    if not await post(msg, args[:80], f"🔞 {args[:80]}" if msg.is_private else f"🔞 {msg.sender}: {args[:80]}", redgifs):
        await msg.reply(f"Nothing I'm allowed to post for {args[:80]!r} 🤷")


@bot.on_chat
async def react(msg):
    now = time.time()
    if now - last_gif.get(msg.room, 0) < ROOM_COOLDOWN:  # cooldowns per room
        return
    text = msg.body.lower()
    for word, query in triggers(msg.room_is_nsfw).items():
        key = f"{msg.room}|{word}"
        if re.search(rf"\b{re.escape(word)}\b", text) and now - last_word.get(key, 0) > WORD_COOLDOWN:
            if random.random() > TRIGGER_CHANCE:
                return
            last_gif[msg.room] = last_word[key] = now
            await post(msg, query, source=redgifs if word in NSFW_TRIGGERS else giphy)
            return


bot.run()
