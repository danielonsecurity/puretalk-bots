"""Word games: Visual Hangman and Wordly. In the room:

  !hangman   start Hangman, then !guess e (or a whole word)
  !wordly    start Wordly: find the 5-letter word in 6 tries, then !w crane
  !stop      stop the games

Renders PNG boards using Pillow and uploads them straight to the room.
"""

import io
import os
import random
import sys
from collections import Counter

from PIL import Image, ImageDraw, ImageFont
from puretalk import Bot

default_rooms = ["global_sfw_lounge", "global_nsfw_den"]
active_rooms = sys.argv[1:] if len(sys.argv) > 1 else default_rooms

bot = Bot("HangmanBot", rooms=active_rooms)

games = {}  # room_id -> {word, guessed, lives, dirty}
wordlies = {}  # room_id -> {word, rows, out, dirty}
TRIES = 6


# ---------------------------------------------------------------- Font Helper


def load_font(size: int, bold: bool = False):
    candidates = [
        (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
            if bold
            else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
        ),
        (
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"
            if bold
            else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"
        ),
        "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


# ---------------------------------------------------------------- Hangman Renderer


def render_hangman(game, status: str = "playing") -> bytes:
    """Renders Hangman board as PNG bytes."""
    W, H = 640, 340
    img = Image.new("RGB", (W, H), "#18181b")
    draw = ImageDraw.Draw(img)

    # Outer card border
    draw.rounded_rectangle(
        [10, 10, W - 10, H - 10], radius=18, fill="#202024", outline="#3f3f46", width=2
    )

    # --- Left side: Gallows & Stick Figure ---
    gx, gy = 55, 285
    gallows_color = "#a1a1aa"
    # Base, pole, top arm, brace, rope
    draw.line([(gx - 20, gy), (gx + 130, gy)], fill=gallows_color, width=5)
    draw.line([(gx + 20, gy), (gx + 20, 55)], fill=gallows_color, width=5)
    draw.line([(gx + 20, 55), (gx + 125, 55)], fill=gallows_color, width=5)
    draw.line([(gx + 20, 90), (gx + 55, 55)], fill=gallows_color, width=4)
    draw.line([(gx + 125, 55), (gx + 125, 92)], fill="#d4d4d8", width=3)

    errors = 6 - game["lives"]
    fig_color = (
        "#ef4444" if status == "lost" else ("#22c55e" if status == "won" else "#f4f4f5")
    )
    cx = gx + 125

    if errors >= 1:  # Head
        draw.ellipse([cx - 22, 92, cx + 22, 136], outline=fig_color, width=4)
        if status == "lost":  # X eyes
            draw.line([(cx - 10, 106), (cx - 4, 112)], fill="#ef4444", width=2)
            draw.line([(cx - 4, 106), (cx - 10, 112)], fill="#ef4444", width=2)
            draw.line([(cx + 4, 106), (cx + 10, 112)], fill="#ef4444", width=2)
            draw.line([(cx + 10, 106), (cx + 4, 112)], fill="#ef4444", width=2)
    if errors >= 2:  # Body
        draw.line([(cx, 136), (cx, 205)], fill=fig_color, width=4)
    if errors >= 3:  # Left arm
        draw.line([(cx, 152), (cx - 28, 180)], fill=fig_color, width=4)
    if errors >= 4:  # Right arm
        draw.line([(cx, 152), (cx + 28, 180)], fill=fig_color, width=4)
    if errors >= 5:  # Left leg
        draw.line([(cx, 205), (cx - 24, 248)], fill=fig_color, width=4)
    if errors >= 6:  # Right leg
        draw.line([(cx, 205), (cx + 24, 248)], fill=fig_color, width=4)

    # --- Right side: Info & Word Slots ---
    rx = 250
    f_title = load_font(22, bold=True)
    f_word = load_font(30, bold=True)
    f_small = load_font(17)

    title = "HANGMAN"
    if game.get("dirty"):
        title += " (18+)"
    title_color = (
        "#22c55e" if status == "won" else ("#ef4444" if status == "lost" else "#e4e4e7")
    )
    draw.text((rx, 36), title, font=f_title, fill=title_color)

    # Lives bar
    lives_text = f"Lives: {game['lives']}/6"
    draw.text(
        (rx, 70),
        lives_text,
        font=f_small,
        fill="#fb7185" if game["lives"] <= 2 else "#a1a1aa",
    )

    # Word slots
    word = game["word"]
    reveal_all = status in ("won", "lost")
    slot_w = min(34, max(22, (W - rx - 35) // max(len(word), 1) - 6))
    start_x = rx
    slot_y = 145

    for i, ch in enumerate(word):
        x0 = start_x + i * (slot_w + 6)
        show_char = ch.upper() if (reveal_all or ch in game["guessed"]) else ""
        missed = reveal_all and ch not in game["guessed"]
        box_fill = "#27272a"
        text_fill = (
            "#ef4444" if missed else ("#22c55e" if status == "won" else "#fafafa")
        )

        draw.rounded_rectangle(
            [x0, slot_y, x0 + slot_w, slot_y + 46],
            radius=6,
            fill=box_fill,
            outline="#52525b",
            width=1,
        )
        if show_char:
            bbox = draw.textbbox((0, 0), show_char, font=f_word)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            draw.text(
                (x0 + (slot_w - tw) / 2, slot_y + (46 - th) / 2 - 4),
                show_char,
                font=f_word,
                fill=text_fill,
            )

    # Wrong letters
    wrong = sorted(c.upper() for c in (game["guessed"] - set(word)))
    wrong_str = "Wrong: " + (", ".join(wrong) if wrong else "none")
    draw.text(
        (rx, 225), wrong_str, font=f_small, fill="#f87171" if wrong else "#71717a"
    )

    # Footer hint
    hint = (
        "Guess with !guess <letter> or !guess <word>"
        if status == "playing"
        else ("Solved!" if status == "won" else f"The word was {word.upper()}")
    )
    draw.text((rx, 275), hint, font=f_small, fill="#a1a1aa")

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ---------------------------------------------------------------- Wordly Renderer


def wordly_colors(guess: str, word: str):
    """Returns list of ('G'|'Y'|'B') for each letter."""
    res = ["B"] * len(word)
    left = Counter(w for g, w in zip(guess, word) if g != w)
    for i, (g, w) in enumerate(zip(guess, word)):
        if g == w:
            res[i] = "G"
        elif left[g]:
            res[i] = "Y"
            left[g] -= 1
    return res


def render_wordly(game, status: str = "playing") -> bytes:
    """Renders Wordly 6x5 grid as PNG bytes."""
    TILE = 56
    GAP = 8
    GRID_W = 5 * TILE + 4 * GAP
    PAD_X = 36
    W = GRID_W + PAD_X * 2 + 120  # extra right space for player names
    H = 515

    img = Image.new("RGB", (W, H), "#121213")
    draw = ImageDraw.Draw(img)

    f_title = load_font(22, bold=True)
    f_tile = load_font(28, bold=True)
    f_small = load_font(15)

    title = "WORDLY" + (" (18+)" if game.get("dirty") else "")
    draw.text((PAD_X, 18), title, font=f_title, fill="#f4f4f5")

    COLOR_MAP = {
        "G": "#538d4e",  # Wordle Green
        "Y": "#b59f3b",  # Wordle Yellow
        "B": "#3a3a3c",  # Wordle Gray
    }

    start_y = 58
    for row_idx in range(TRIES):
        y0 = start_y + row_idx * (TILE + GAP)
        if row_idx < len(game["rows"]):
            guess_word, sender = game["rows"][row_idx]
            statuses = wordly_colors(guess_word, game["word"])
            for col_idx in range(5):
                x0 = PAD_X + col_idx * (TILE + GAP)
                fill_c = COLOR_MAP[statuses[col_idx]]
                draw.rounded_rectangle(
                    [x0, y0, x0 + TILE, y0 + TILE], radius=4, fill=fill_c
                )
                ch = guess_word[col_idx].upper()
                bbox = draw.textbbox((0, 0), ch, font=f_tile)
                tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
                draw.text(
                    (x0 + (TILE - tw) / 2, y0 + (TILE - th) / 2 - 3),
                    ch,
                    font=f_tile,
                    fill="#ffffff",
                )

            # Player tag on the right of the row
            tag_x = PAD_X + GRID_W + 12
            draw.text((tag_x, y0 + 18), sender[:14], font=f_small, fill="#a1a1aa")
        else:
            for col_idx in range(5):
                x0 = PAD_X + col_idx * (TILE + GAP)
                draw.rounded_rectangle(
                    [x0, y0, x0 + TILE, y0 + TILE],
                    radius=4,
                    fill="#121213",
                    outline="#3a3a3c",
                    width=2,
                )

    # Bottom summary
    out_letters = " ".join(sorted(game["out"])) or "-"
    footer_y = start_y + TRIES * (TILE + GAP) + 12
    draw.text(
        (PAD_X, footer_y), f"Not in word: {out_letters}", font=f_small, fill="#a1a1aa"
    )

    if status == "playing":
        tries_left = TRIES - len(game["rows"])
        draw.text(
            (PAD_X, footer_y + 24),
            f"!w <5-letter word>   ({tries_left} tries left)",
            font=f_small,
            fill="#71717a",
        )
    elif status == "won":
        draw.text(
            (PAD_X, footer_y + 24),
            f"Solved! Word: {game['word'].upper()}",
            font=f_small,
            fill="#538d4e",
        )
    else:
        draw.text(
            (PAD_X, footer_y + 24),
            f"Game Over! Word was {game['word'].upper()}",
            font=f_small,
            fill="#ef4444",
        )

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ---------------------------------------------------------------- Hangman Commands


async def finish_hangman(msg, text: str, status: str):
    game = games.pop(msg.room, None)
    if game:
        img_bytes = render_hangman(game, status=status)
        await msg.send_media(
            img_bytes, caption=f"{text} The word was {game['word'].upper()}."
        )


@bot.command("hangman")
async def start(msg, args):
    room = msg.room
    if room in games:
        return await msg.send_media(
            render_hangman(games[room]), caption="A Hangman game is already running!"
        )

    dirty = msg.room_is_nsfw and random.random() < NSFW_SHARE
    word_list = NSFW_WORDS if dirty else WORDS

    games[room] = {
        "word": random.choice(word_list),
        "guessed": set(),
        "lives": 6,
        "dirty": dirty,
    }
    await msg.send_media(
        render_hangman(games[room]),
        caption=f"🎮 Hangman{' 🔞' if dirty else ''}! Guess with !guess <letter>",
    )


@bot.command("guess")
async def guess(msg, args):
    room = msg.room
    game = games.get(room)
    g = args.lower().strip()

    if not game or not g.isalpha():
        return

    if len(g) > 1:  # whole word guess
        if g == game["word"]:
            return await finish_hangman(msg, f"🎉 {msg.sender} got it!", status="won")
        game["lives"] -= 1
    elif g in game["guessed"]:
        return await msg.reply("Already guessed.")
    else:
        game["guessed"].add(g)
        if g not in game["word"]:
            game["lives"] -= 1

    if game["lives"] <= 0:
        return await finish_hangman(msg, "💀 Out of lives.", status="lost")
    if set(game["word"]) <= game["guessed"]:
        return await finish_hangman(msg, f"🎉 Solved by {msg.sender}!", status="won")

    await msg.send_media(render_hangman(game))


# ---------------------------------------------------------------- Wordly Commands


async def finish_wordly(msg, text: str, status: str):
    game = wordlies.pop(msg.room, None)
    if game:
        img_bytes = render_wordly(game, status=status)
        await msg.send_media(
            img_bytes, caption=f"{text} The word was {game['word'].upper()}."
        )


@bot.command("wordly")
async def wordly_start(msg, args):
    room = msg.room
    if room in wordlies:
        return await msg.send_media(
            render_wordly(wordlies[room]), caption="A Wordly game is already running!"
        )

    dirty = msg.room_is_nsfw and random.random() < NSFW_SHARE
    source_words = NSFW_WORDS if dirty else WORDS
    words = [w for w in source_words if len(w) == 5]

    wordlies[room] = {
        "word": random.choice(words),
        "rows": [],  # list of (guess_word, sender_name)
        "out": set(),
        "dirty": dirty,
    }
    await msg.send_media(
        render_wordly(wordlies[room]),
        caption=f"🟩 Wordly{' 🔞' if dirty else ''}! Find the 5-letter word in {TRIES} tries with !w <word>",
    )


@bot.command("w")
async def wordly_guess(msg, args):
    room = msg.room
    game = wordlies.get(room)
    g = args.lower().strip()

    if not game:
        return
    if len(g) != 5 or not g.isalpha():
        return await msg.reply("Guess a 5-letter word, like !w crane")

    word = game["word"]
    game["rows"].append((g, msg.sender))
    game["out"] |= {c.upper() for c in g if c not in word}

    if g == word:
        n = len(game["rows"])
        return await finish_wordly(
            msg, f"🎉 {msg.sender} got it in {n}/{TRIES}!", status="won"
        )
    if len(game["rows"]) >= TRIES:
        return await finish_wordly(msg, "💀 Out of tries.", status="lost")

    await msg.send_media(render_wordly(game))


@bot.command("stop")
async def stop(msg, args):
    stopped = False
    if msg.room in games:
        await finish_hangman(msg, "Hangman stopped.", status="lost")
        stopped = True
    if msg.room in wordlies:
        await finish_wordly(msg, "Wordly stopped.", status="lost")
        stopped = True
    if not stopped:
        await msg.reply("No game is currently running in this room.")


# About 1,000 common English words of 5-10 letters.
WORDS = """
about above across action active actor actual address admit adult advice afraid after again against
agency agent agree ahead allow almost alone along already always amazing among amount analysis
animal another answer anyone anything appear apple apply approach argue around arrive article artist
assume attack attempt attention audience author autumn available avoid award aware balance basket
battle beach beautiful because become bedroom before begin behavior behind believe benefit better
between beyond bicycle birthday black blanket blood board border bottle bottom brain branch bread
break breakfast bridge brief bright bring brother brown budget build building business butter button
buyer cabin camera campaign cancer candle capital captain carbon career careful carry castle catch
cause ceiling center central century certain chair challenge chance change chapter charge cheap
check cheese chicken chief child choice choose church circle citizen civil claim class classic clean
clear climb clock close closet cloud coach coast coffee collect college color column combine comedy
comfort common company compare complete computer concern condition conference consider contain
continue control cookie corner correct cotton couch could council count country couple courage
course court cousin cover crash cream create credit crime crowd culture current customer cycle daily
damage dance danger daughter death debate decade decide defense degree deliver demand dentist
describe desert design desire detail develop device diamond dinner direct director discover discuss
disease doctor dollar double doubt dragon drama dream dress drink drive driver during early earth
easily economy editor education effect effort eight either election element elephant emotion
employee empty energy engine enjoy enough enter entire equal error escape especially evening event
every evidence exactly example expect expert explain eyebrow factor factory family famous farmer
fashion father fault favorite feature federal feeling fence field fight figure final finally finger
finish first flight floor flower focus follow force foreign forest forget forward frame fresh friend
front fruit funny future galaxy garden garlic general gentle giant glass global golden government
grain grand grass great green ground group growth guard guess guest guitar habit happen happy harbor
health heart heavy history holiday honey horse hospital hotel house however human humor hundred
hungry hunter husband image imagine impact important improve include income increase indeed industry
inside instead interest island issue jacket jelly jewel journey judge juice jungle kettle kitchen
knife knowledge ladder language large later laugh lawyer layer leader learn leather leave legal
lemon lesson letter level library light likely limit listen little living local lonely lucky lunch
machine magazine magic major manage manager market marriage master match material matter maybe
measure media medical meeting member memory mention message metal method middle might military
million minute mirror mission model modern moment money monkey month morning mother motion mountain
mouse mouth movie music mystery narrow nation natural nature nearly nephew nervous network never
newspaper night noise north nothing notice novel number nurse object ocean offer office officer
often orange order other outside owner oxygen paint painting palace paper parent partner party
patient pattern peace pencil people pepper perfect perform perhaps period person phone photo
physical piano picture piece pilot place planet plant plastic plate player please pocket point
police policy popular position possible potato power practice prepare present president pretty price
print prison private problem process produce product program project promise protect prove public
purple purpose quality quarter queen question quick quiet quite rabbit radio raise range rather
reach ready reality reason receive recent record reduce region relate remain remember remove report
represent require research resource respond result return reveal right river salad sample scene
school science score screen season second secret section security senior sense series serious serve
service settle seven several shadow shake shape share sharp shoulder shower signal silver simple
since singer single sister situation skill sleep small smile smoke snake social society soldier
solid someone something sometimes sound source south space speak special speech speed spend spider
spirit sport spring square staff stage stand standard start state station stick still stock stone
store storm story strategy street strong student study style subject success sudden sugar suggest
summer sunny supply support surface surprise system table talent teacher technology television
tennis thank theory thing think third thought thousand threat throat through throw thunder ticket
tiger tired title today together tomato tomorrow tonight tooth topic total touch tower track trade
traffic train travel treat trial trouble truck trust truth turkey twice uncle under understand union
until usually vacation valley value various vegetable victim video village violin visit voice volume
wagon wallet watch water wealth weapon weather wedding weight welcome whatever wheel where whether
which while white whole window winner winter within without woman wonder wooden worker world worry
write writer wrong yellow yesterday young youth zebra anchor ancient angel angry ankle apron arrow
athlete attic avocado bacon badge bakery balloon bamboo banana bandage barrel basement battery beard
beauty beaver beetle berry blender blossom bonus bracelet brave breeze brick broccoli bubble bucket
buffalo bundle burger cactus camel canal candy canoe canvas carpet carrot cartoon cashew cereal
channel chapel cherry chimney chocolate cinema circus clever cliff cobweb coconut comet compass
copper cottage crayon cricket crystal cupboard curtain cushion dancer dessert diary dinosaur dolphin
donkey drawer dungeon eagle eclipse emerald envelope eraser falcon feather festival fiction firework
flamingo fossil fountain fridge frozen garage giraffe glacier glove goblin gorilla gravity grocery
hamster hammer harvest helmet hiccup hippo hockey horizon iceberg igloo insect jaguar jigsaw
kangaroo kayak kitten koala lantern laptop lettuce lighthouse lizard lobster locket lollipop magnet
mammoth mango maple marble meadow melody mermaid meteor mitten monster mosquito muffin museum
mushroom napkin necklace needle noodle octopus olive onion orbit orchestra ostrich otter oyster
paddle pajamas pancake panda parrot pasta peanut pebble pelican penguin pickle pillow pirate pizza
popcorn puddle pumpkin puppet puzzle pyramid quilt raccoon rainbow raisin rocket saddle sailor
sandwich satellite scarf scissors seagull shark shelter shrimp skeleton sketch skyline sloth snowman
spaghetti sparrow sponge squirrel stadium starfish statue strawberry submarine sunflower sunset
sweater teapot telescope tornado tortoise tractor treasure trumpet tulip tunnel turtle umbrella
unicorn vampire velvet volcano waffle walnut walrus warrior whisper whistle wizard yogurt zipper
""".split()

# Only used in 18+ rooms, for about NSFW_SHARE of the rounds.
NSFW_SHARE = 0.3
NSFW_WORDS = """
adoring adult affair afterglow allure alluring amorous aphrodisiac ardent ardor arousal arouse
aroused assless attractive autoerotic babydoll backless bareback bathrobe bawdy bedroom bedsheet
beguile beloved bikini biting blindfold bliss blissful bloomers blowjob blowup blush bodice
bodycon bodysuit boink bombshell bondage boner boning boobies boobs booty boudoir bouncy boxers
braless bralette brazen breasts breathless breathy briefs brothel bubblebath bukkake bulge
burlesque bustier busty butthole buttock buttocks buxom camgirl camisole canoodle captivating
caress carnal catcall catsuit centerfold champagne chastity cheeks cheeky chemise choker
cleavage clench climax climaxing clingy clitoris cockring coitus collar comely commando concubine
condom consensual contour coquette corset corsetry cougar courtesan covet cowgirl craving
creampie creamy crotch crotchless cuddle cuddles cunnilingus cupid curves curvy cybersex
dalliance daring darling debauch debauchery decadent decollete deepthroat deflower delectable
delight desire desiring desirous devotion dildo dirty disheveled disrobe divan doggy dominance
dominant dominate dominatrix drench drenched dripping drool drooling earlobe earthy ecstasy
ecstatic edging elope embrace empress enamored enchant enchanting encore endearing enrapture
entangle enthrall entice enticing entwine erection erogenous erotic erotica eroticism escapade
escort euphoria euphoric excite excited exciting exhibition exotic explicit exposed exposure
fantasy fascinate feline fellatio femme fervor fetish fetishist feverish fiery filthy finger
fingering fishnets flaming flash flashing flesh fleshy fling flirt flirtation flirting flirty
fluster flutter fondle fondling footjob forbidden foreplay fornicate fornication frenchkiss frilly
frisky frolic frottage fruity gagging gangbang garter garters gasping getaway giggle giggling
gigolo girdle girly glamour glans glistening glossy glowing goddess gorgeous grabbing gratify
greedy grind grinding groan groaning groin grope groping guilty gushing hairless halfnaked halter
handcuffs handjob handsome hanky hardon harem harlot harness haughty heady heartbeat heartthrob
heated heavenly heaving hedonism hedonist heels hentai hickey highheels hipbone honeymoon hooters
hormone hormones horndog horny hotness hottie hottub hourglass humping hungry hunky husky
hypnotic ignite illicit immoral impish improper impulse incense indecent indiscreet indulge
indulgence infatuate infatuated inflame inflamed innuendo insatiable intense intensity intercourse
intimacy intimate intoxicating intrigue inviting irresistible jacuzzi jerking jiggle jiggling
jockstrap juggs juicy kamasutra keyhole kinkiness kinky kissable kisses kissing kitty knead
kneading kneel kneeling knickers knockers labia languid lapdance lapping lascivious lashes latex
lather lavish leather lecher lecherous leggy leotard lesbian lewdness libidinous libido licked
licking lingerie lingering lipgloss lipstick lithe loins lollipop longing lotion lounge lovebite
lovelorn lovely lovemaker lovemaking lover lovers lovesick loving lowcut lubed lubricant
lubricate luscious lustful lusting lusty luxurious luxury madam magnetic maiden makeout mammary
manhood masochist massage masseuse masturbate mating mattress mature melting member menage
mesmerize midnight milky mingle minidress miniskirt mischief mischievous missionary mistletoe
mistress moaned moaning modesty moist moisten moisture moonlight motel motorboat mouthful
muscular mutual naked nakedness nasty naughty navel necking neckline nectar needy negligee
nestle nibble nibbling nightcap nightgown nightie nightlife nightshirt nipple nipples nookie
nudism nudist nudity nuzzle nuzzling nylon nymph nympho nymphomaniac obsession ogling oiled
oozing opulent orgasm orgasmic orgies orifice outfit overnight oyster package paddle paddling
pajamas panties panting pantyhose paradise partner passion passionate pasties peaches peachy
peaking pearls peekaboo peeking peeling peeping peepshow pelvic pelvis penetrate penetration
penis penthouse perfume perfumed perky perspire persuade petticoat petting phallic phallus
pheromone pheromones physique pierced piercing pillow pinch pinching pinup pinups playboy
playful playgirl playmate playroom plaything pleading pleasing pleasure plump plunging plush
poise poking poledance polyamory porno pornographic pornography pornstar posing position possess
potent pounce pouting pouty prancing pressing pretty primal privates probing procreate profane
promiscuous prone provocative provoke pubic pucker pulsate pulsating pulse pulsing pumping
punish punishment purring pushup quake quaking quench quicken quickie quiver quivering radiant
raging rakish ramming rampant randy rapture raunchy ravenous ravish ravishing rebellious
reckless recline reclining redhot redlight release relish rendezvous repose restrain restraint
reveal revealing revelry rhythmic ribald ribbon rider riding rigid rimjob rimming ripen ripple
rising risky risque roaring robust rocking rogue rollick romance romantic romping ropes rousing
rubbinng rubdown ruffle rumpled runway rushing rustle rutting sable saddle sadism sadist
safeword salacious sassy satiate satin satiny satisfy satisfying satyr saucy sauna savor savory
scandal scandalous scantily scanty scent scented scissoring scoring scratching screaming screwing
scruffy sculpted seamy secluded secret seduce seducer seduction seductive seedy seething semen
sensual sensuality sensuous serenade serpent session sexier sexiest sexily sexiness sexpot
sexting sextoy sexual sexuality shackle shackles shaft shagging shaking shameless shape shapely
shaved shaven sheath sheen sheets shibari shimmy shirtless shiver shivering shocking shower
showgirl shudder shyness sighing silhouette silks silky sinful sinner sinning sipping siren
sixtynine sizzle sizzling skimpy skinny skinnydip skirt sleepwear sleepy slender slick sliding
slinky slipper slippery slobber sloppy slumber slurping smacking smitten smoky smolder
smoldering smooch smooth smother smutty sneaky snogged snogging snuggle snuggling soaked soaking
soapy softly softness solace soothing sopping sorceress sordid soulful spank spanked spanking
sparkle sparkling spasm sperm spicy spiked spine spirited splendor spoiled spoon spooning sporty
sprawl spread spreading sprung spunky spurting squeeze squirm squirming squirt squirting stallion
stamina stare staring stark steamy sticky stiff stiffen stiletto stimulate stirring stocking
stockings stoked stomach straddle strapless strapon strapping straps streaking stretch strict
strip stripped stripper stripping strips stroke stroked strokes stroking strut strutting stubble
studly stunning suave subdue sublime submissive submit submitting subtle succubus succulent sucked
sucking suckle suckling suction suede sugar sugary suggestive suite suitor sultry sundress supple
surge surging surrender suspender suspenders swagger swallow swallowing swapping swarthy swaying
sweat sweater sweaty sweeten sweetheart sweetie sweets swell swelling swelter sweltering swimsuit
swing swinger swinging swirl switch swollen swoon swooning syrup syrupy taboo tactile tainted
tango tantalize tantric taste tasty tattoo taunt taunting tease teased teaser teasing teddies
teddy tempt tempted tempting temptress tender tenderness tension tether thicc thigh thighs thirst
thirsty thong threesome thrill thrilling throat throb throbbing throes thrust thrusting tickle
tickled ticklish tight tighten tights tingle tingling tipsy titillate titillating titties tongue
tonight topless torrid torso touch touched touching touchy tousled trance treat tremble trembling
tremor tresses tropical tryst tugging tummy turnon tussle tweak tweaking twerk twerking twilight
twirl twist twitch twosome tying unashamed unbutton unclothed uncover uncovered underwear undies
undress undressed undressing undulate undulating unfasten unhook uninhibited unlace unlaced
unleash unleashed unruly untamed untie untied unveil unzip unzipped unzipping upskirt urges
urging utopia vagina vaginal valentine vampy vanilla vanity veiled velvet velvety venus vibrant
vibrate vibrating vibration vibrator vigor vigorous vintage vinyl virgin virginal virginity
virile virility vivid vixen voluptuous voyeur voyeurism voyeuristic vulgar vulva waist waistline
waking wanking wanting wanton warmth watcher watching waterbed waxed waxing waxplay weakness
wetness wetting whiff whimper whimpering whipped whipping whips whirlpool whisper whispering
whistle wicked wickedness wiggle wiggling wildcat wilder wildness wiles willing winked winking
witchy wolfish womanly woody wooing worship wrapped wrestle wriggle wriggling wrists writhe
writhing yearn yearning yielding yummy zealous zesty zipper zipping
""".split()

bot.run()
