"""r/place collaborative pixel canvas for PureTalk.

Usage:
  python examples/place.py --size 5 --timeout 10
  python examples/place.py -s 16x16 -t 5 -r global_sfw_lounge global_nsfw_den

Chat commands:
  !place               Show the current canvas
  !paint <x> <y> <clr> Paint a pixel (1-based coordinates, e.g. !paint 3 2 red)
  !p <x> <y> <clr>     Short alias for !paint
  !colors              Show supported color names
  !reset               Clear the room's canvas back to white
"""

import argparse
import io
import os
import sys
import time

from PIL import Image, ImageColor, ImageDraw, ImageFont
from puretalk import Bot


# ---------------------------------------------------------------- CLI Arguments


def parse_size(raw: str) -> tuple[int, int]:
    raw = raw.strip().lower()
    if "x" in raw:
        parts = raw.split("x", 1)
        w, h = int(parts[0]), int(parts[1])
    else:
        w = h = int(raw)
    if not (1 <= w <= 100 and 1 <= h <= 100):
        raise argparse.ArgumentTypeError("Canvas dimensions must be between 1 and 100.")
    return w, h


parser = argparse.ArgumentParser(description="PureTalk r/place pixel canvas bot")
parser.add_argument(
    "-s",
    "--size",
    type=parse_size,
    default="16",
    help="Canvas size, e.g. 5 or 16x12 (default: 16)",
)
parser.add_argument(
    "-t",
    "--timeout",
    type=float,
    default=10.0,
    help="Cooldown seconds between pixels per user (default: 10)",
)
parser.add_argument(
    "-r",
    "--rooms",
    nargs="+",
    default=["global_sfw_lounge", "global_nsfw_den"],
    help="Room IDs to join",
)
cli_args = parser.parse_args()

WIDTH, HEIGHT = cli_args.size
TIMEOUT = max(0.0, cli_args.timeout)


# ---------------------------------------------------------------- Colors

COLOR_ALIASES = {
    "grey": "gray",
    "light grey": "lightgray",
    "dark grey": "darkgray",
    "light blue": "lightblue",
    "dark blue": "darkblue",
    "light green": "lightgreen",
    "dark green": "darkgreen",
    "hot pink": "hotpink",
    "sky blue": "skyblue",
    "lime green": "limegreen",
    "dark red": "darkred",
    "navy blue": "navy",
    "mint": "mediumspringgreen",
    "peach": "peachpuff",
    "burgundy": "maroon",
    "cream": "cornsilk",
}

POPULAR_COLORS = [
    "red",
    "crimson",
    "orange",
    "gold",
    "yellow",
    "lime",
    "green",
    "teal",
    "cyan",
    "skyblue",
    "blue",
    "navy",
    "purple",
    "magenta",
    "pink",
    "hotpink",
    "brown",
    "black",
    "gray",
    "white",
]


def parse_color(raw: str):
    c = raw.strip().lower()
    if not c:
        return None
    if c in COLOR_ALIASES:
        c = COLOR_ALIASES[c]
    for candidate in (c, c.replace(" ", "")):
        try:
            rgb = ImageColor.getrgb(candidate)
            return rgb[:3]
        except ValueError:
            continue
    return None


# ---------------------------------------------------------------- Fonts & Renderer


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


def render_canvas(state: dict) -> bytes:
    """Renders the room's pixel grid with axis numbers and a highlight on the last pixel."""
    grid = state["grid"]
    last_pixel = state["last_pixel"]  # (x, y) 1-based or None
    last_info = state["last_info"]

    cell = max(8, min(80, 480 // max(WIDTH, HEIGHT)))
    grid_w = WIDTH * cell
    grid_h = HEIGHT * cell

    pad_left = 44
    pad_top = 48
    pad_right = 24
    pad_bottom = 44

    img_w = pad_left + grid_w + pad_right
    img_h = pad_top + grid_h + pad_bottom

    img = Image.new("RGB", (img_w, img_h), "#18181b")
    draw = ImageDraw.Draw(img)

    f_title = load_font(16, bold=True)
    f_axis = load_font(12 if cell >= 18 else 10, bold=True)
    f_foot = load_font(13)

    # Header
    draw.text(
        (pad_left, 10), f"r/place ({WIDTH}x{HEIGHT})", font=f_title, fill="#f4f4f5"
    )

    # Axis step so labels don't collide on large canvases
    max_dim = max(WIDTH, HEIGHT)
    step = 1 if max_dim <= 20 else (2 if max_dim <= 40 else 5)

    # Draw pixels
    for y in range(HEIGHT):
        for x in range(WIDTH):
            x0 = pad_left + x * cell
            y0 = pad_top + y * cell
            rgb = grid[y][x]
            outline = "#3f3f46" if cell >= 12 else None
            draw.rectangle(
                [x0, y0, x0 + cell - 1, y0 + cell - 1], fill=rgb, outline=outline
            )

    # Column labels (1..WIDTH)
    for x in range(WIDTH):
        if (x + 1) == 1 or (x + 1) % step == 0 or (x + 1) == WIDTH:
            label = str(x + 1)
            bbox = draw.textbbox((0, 0), label, font=f_axis)
            tw = bbox[2] - bbox[0]
            cx = pad_left + x * cell + (cell - tw) / 2
            draw.text((cx, pad_top - 18), label, font=f_axis, fill="#a1a1aa")

    # Row labels (1..HEIGHT)
    for y in range(HEIGHT):
        if (y + 1) == 1 or (y + 1) % step == 0 or (y + 1) == HEIGHT:
            label = str(y + 1)
            bbox = draw.textbbox((0, 0), label, font=f_axis)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            cy = pad_top + y * cell + (cell - th) / 2 - 2
            draw.text((pad_left - tw - 10, cy), label, font=f_axis, fill="#a1a1aa")

    # Outer border around canvas
    draw.rectangle(
        [pad_left - 1, pad_top - 1, pad_left + grid_w, pad_top + grid_h],
        outline="#71717a",
        width=2,
    )

    # Highlight last painted pixel
    if last_pixel:
        lx, ly = last_pixel
        x0 = pad_left + (lx - 1) * cell
        y0 = pad_top + (ly - 1) * cell
        # Contrasting highlight frame
        r, g, b = grid[ly - 1][lx - 1]
        bright = (r * 0.299 + g * 0.587 + b * 0.114) > 150
        ring = "#000000" if bright else "#ffffff"
        draw.rectangle([x0, y0, x0 + cell - 1, y0 + cell - 1], outline=ring, width=2)

    # Footer
    footer_text = last_info or f"!paint <x> <y> <color>  (1..{WIDTH}, 1..{HEIGHT})"
    draw.text(
        (pad_left, pad_top + grid_h + 14), footer_text, font=f_foot, fill="#a1a1aa"
    )

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ---------------------------------------------------------------- Bot & State

bot = Bot("PlaceBot", rooms=cli_args.rooms)

canvases: dict[str, dict] = {}
cooldowns: dict[tuple[str, str], float] = {}


def get_canvas(room: str) -> dict:
    if room not in canvases:
        canvases[room] = {
            "grid": [[(255, 255, 255) for _ in range(WIDTH)] for _ in range(HEIGHT)],
            "last_pixel": None,
            "last_info": None,
        }
    return canvases[room]


async def handle_paint(msg, args: str):
    parts = args.strip().split(None, 2)
    if len(parts) < 3:
        return await msg.reply(
            f"Usage: !paint <x> <y> <color>  (e.g. `!paint 1 1 red` or `!paint {WIDTH} {HEIGHT} #00ff88`)"
        )

    try:
        x = int(parts[0])
        y = int(parts[1])
    except ValueError:
        return await msg.reply(
            f"Coordinates must be numbers from 1 to {WIDTH} (x) and 1 to {HEIGHT} (y)."
        )

    if not (1 <= x <= WIDTH and 1 <= y <= HEIGHT):
        return await msg.reply(f"Out of bounds! Use x: 1..{WIDTH}, y: 1..{HEIGHT}.")

    color_str = parts[2].strip()
    rgb = parse_color(color_str)
    if rgb is None:
        return await msg.reply(
            f"Unknown color '{color_str}'. Try !colors or a #hex code."
        )

    # Cooldown check (only enforced once input is valid)
    room = msg.room
    now = time.monotonic()
    key = (room, msg.sender)
    if TIMEOUT > 0:
        elapsed = now - cooldowns.get(key, 0.0)
        if elapsed < TIMEOUT:
            wait_left = TIMEOUT - elapsed
            return await msg.reply(
                f"⏳ Cooldown: wait {wait_left:.1f}s before painting your next pixel."
            )

    cooldowns[key] = now
    state = get_canvas(room)
    state["grid"][y - 1][x - 1] = rgb
    state["last_pixel"] = (x, y)
    state["last_info"] = f"Last: {msg.sender} painted ({x}, {y}) {color_str}"

    png = render_canvas(state)
    await msg.send_media(png, caption=f"🎨 {msg.sender} painted ({x}, {y}) {color_str}")


@bot.command("paint")
async def paint_cmd(msg, args):
    await handle_paint(msg, args)


@bot.command("p")
async def paint_alias(msg, args):
    await handle_paint(msg, args)


@bot.command("place")
async def show_place(msg, args):
    state = get_canvas(msg.room)
    png = render_canvas(state)
    await msg.send_media(
        png,
        caption=f"🖼️ r/place ({WIDTH}x{HEIGHT}) — paint with `!paint <x> <y> <color>` (cooldown: {TIMEOUT:g}s)",
    )


@bot.command("canvas")
async def show_canvas_alias(msg, args):
    await show_place(msg, args)


@bot.command("colors")
async def list_colors(msg, args):
    await msg.reply(
        "🎨 Popular colors: "
        + ", ".join(POPULAR_COLORS)
        + "\n(Plus 140+ CSS color names like `crimson`, `skyblue`, `lavender`, or any `#hex` code like `#ff0055`!)"
    )


@bot.command("reset")
async def reset_canvas(msg, args):
    canvases.pop(msg.room, None)
    state = get_canvas(msg.room)
    png = render_canvas(state)
    await msg.send_media(png, caption=f"🧹 Canvas reset by {msg.sender}!")


if __name__ == "__main__":
    print(
        f"Starting PlaceBot ({WIDTH}x{HEIGHT}, timeout={TIMEOUT}s) in rooms: {', '.join(cli_args.rooms)}"
    )
    bot.run()
