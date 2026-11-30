"""Hangman. In the room: !hangman to start, !guess e (or a whole word), !stop.

Words come from about 1,000 common English words (5-10 letters), listed at the
bottom. In 18+ rooms (like the NSFW Den) some rounds use a dirty word instead.
"""

import random
import sys

from puretalk import Bot

bot = Bot(
    "HangmanBot", room=sys.argv[1] if len(sys.argv) > 1 else "global_sfw_lounge"
)  # e.g. python hangman.py global_nsfw_den
game = {}  # word, guessed, lives (empty when no game)


def board():
    shown = " ".join(c if c in game["guessed"] else "_" for c in game["word"])
    wrong = sorted(game["guessed"] - set(game["word"])) or ["-"]
    return f"{shown}   ❤️ {game['lives']}   wrong: {' '.join(wrong)}"


async def finish(text):
    await bot.say(f"{text} The word was {game['word']}.")
    game.clear()


@bot.command("hangman")
async def start(msg, args):
    if game:
        return await msg.reply(f"A game is running: {board()}")
    dirty = bot.room_is_nsfw and random.random() < NSFW_SHARE
    game.update(
        word=random.choice(NSFW_WORDS if dirty else WORDS), guessed=set(), lives=6
    )
    await bot.say(
        f"🎮 Hangman{' 🔞' if dirty else ''}! Guess with !guess <letter>\n{board()}"
    )


@bot.command("guess")
async def guess(msg, args):
    g = args.lower().strip()
    if not game or not g.isalpha():
        return
    if len(g) > 1:  # a whole word
        if g == game["word"]:
            return await finish(f"🎉 {msg.sender} got it!")
        game["lives"] -= 1
    elif g in game["guessed"]:
        return await msg.reply("Already guessed.")
    else:
        game["guessed"].add(g)
        if g not in game["word"]:
            game["lives"] -= 1
    if game["lives"] <= 0:
        return await finish("💀 Out of lives.")
    if set(game["word"]) <= game["guessed"]:
        return await finish(f"🎉 Solved by {msg.sender}!")
    await bot.say(board())


@bot.command("stop")
async def stop(msg, args):
    if game:
        await finish("Game stopped.")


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
afterglow allure amorous aroused backless bikini blindfold blowjob blush bodice bondage boner
boobies booty boudoir braless brazen breasts breathless bukkake butthole caress catsuit centerfold
chastity cheeky choker cleavage climax clitoris cockring condom corset cougar craving creampie
cuddle cupid curves deepthroat dildo doggy dominatrix ecstasy edging embrace enchant entice
erection erogenous erotic erotica escort euphoria fantasy fetish fingering fishnets flirt flirty
fondle foreplay frisky gangbang garter gigolo glamour goddess groan handcuffs handjob harem
heartthrob hedonist hentai hickey honeymoon horndog horny hottie impulse indulge innuendo intimate
jerking jiggle juicy kamasutra kinky kissable kisses lapdance latex libido licking lingerie
lipstick lovebite lovemaking lover lovesick lubricant lustful makeout massage mattress midnight
miniskirt missionary mistletoe mistress moaning moist motorboat naked naughty necking nibble
nightcap nightgown nightie nipple nipples nudity nylon orgasm panties passion peaches petting
pinup playmate playroom pleasure poledance polyamory pornstar pouty provoke pucker quickie quiver
randy rapture raunchy ravish rimjob rimming risque romance romping rubdown satin saucy scandal
scantily scissoring seduce seductive sensual sensuous sexiness sexpot sexting sexual shagging
shibari shimmy shiver showgirl silky sinful sixtynine sizzle skimpy skinnydip sleepwear slippery
smoldering smooch smutty snogging snuggle spanking spicy spooning squeeze squirting stamina steamy
stiletto stockings straddle strapless strapon stripper striptease strokes studly submissive
succubus sultry sweaty sweetheart swinger swoon taboo tantric tease tempting temptress thighs thong
threesome thrill throbbing thrust tickle ticklish tingle titillate titties tongue topless tryst
twerking undies undress underwear unzip vibrator vixen voyeur vulva wanking wanton waxplay whipped
wicked wildcat winking yearning yummy
""".split()

bot.run()
