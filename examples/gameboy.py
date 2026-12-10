"""
Turn-by-turn Game Boy Tetris bot for PureTalk.

Usage:
  python examples/tetris.py "path/to/Tetris (JUE) (V1.1) [!].gb"
  python examples/tetris.py "Tetris.gb" --rooms global_sfw_lounge global_nsfw_den --undo-cost 5

Chat commands:
  !tetris           Start a game (or show the current board)
  !tetris reset     Start a fresh Level 0 game
  !t <moves>        Play moves in a chain, e.g. `!t 3l a drop` or `!t 2r b d`
  !l / !r / !a / !b Quick single moves (optional count, e.g. `!l 3` or `!a`)
  !drop             Drop current piece until it locks
  !undo             Rewind 1 turn
  !thelp            Show controls in chat
"""

import argparse
import io
import os
import re
import sys
from pathlib import Path
from typing import Optional

import numpy as np
from PIL import Image, ImageDraw
from pyboy import PyBoy
from pyboy.plugins.game_wrapper_tetris import GameWrapperTetris

from puretalk import Bot


ALIASES = {
    "l": "left",
    "left": "left",
    "r": "right",
    "right": "right",
    "a": "a",  # Rotate clockwise
    "b": "b",  # Rotate counter-clockwise
    "rot": "a",
    "d": "drop",
    "drop": "drop",
}

SCALE = 3  # 160x144 -> 480x432
BAR_H = 6  # Bottom progress bar height in GIFs
MAX_UNDO = 20
SAVES_DIR = Path("saves")


# ---------------------------------------------------------------- CLI Args

parser = argparse.ArgumentParser(description="PureTalk Game Boy Tetris Bot")
parser.add_argument("rom", help="Path to Tetris .gb ROM")
parser.add_argument(
    "-r",
    "--rooms",
    nargs="+",
    default=["global_sfw_lounge", "global_nsfw_den"],
    help="Room IDs to join (default: global_sfw_lounge global_nsfw_den)",
)
parser.add_argument(
    "--undo-cost",
    type=int,
    default=0,
    help="Optional PureTalk coin cost to use !undo (default: 0 = free)",
)
cli_args = parser.parse_args()

if not os.path.isfile(cli_args.rom):
    print(f"ROM not found: {cli_args.rom}")
    sys.exit(1)

ROM_PATH = cli_args.rom
UNDO_COST = max(0, cli_args.undo_cost)


# ---------------------------------------------------------------- Image / GIF Helpers


def grab_frame(pyboy: PyBoy) -> Image.Image:
    raw = pyboy.screen.image
    img = (raw if raw is not None else Image.new("RGB", (160, 144))).convert("RGB")
    return img.resize((img.width * SCALE, img.height * SCALE), Image.NEAREST)


def encode_png(frame: Image.Image) -> bytes:
    buf = io.BytesIO()
    frame.save(buf, format="PNG")
    return buf.getvalue()


def add_progress_bar(frame: Image.Image, ratio: float, done: bool) -> Image.Image:
    w, h = frame.size
    out = Image.new("RGB", (w, h + BAR_H), "#18181b")
    out.paste(frame, (0, 0))
    draw = ImageDraw.Draw(out)
    fill_w = max(1, int(w * max(0.0, min(1.0, ratio))))
    bar_color = (
        "#22c55e" if done else "#facc15"
    )  # Green when settled, yellow while moving
    draw.rectangle([0, h, fill_w - 1, h + BAR_H - 1], fill=bar_color)
    return out


def encode_gif(frames: list[Image.Image]) -> bytes:
    total = len(frames)
    if total == 1:
        return encode_png(frames[0])

    # Stamp progress bar on animating frames and green settled bar on final hold frames
    bar_frames = [
        add_progress_bar(f, (i + 1) / total, done=(i == total - 1))
        for i, f in enumerate(frames)
    ]
    settled_frame = bar_frames[-1]

    # Build a single shared 32-color palette containing both yellow and green bar colors
    sample = Image.new("RGB", (settled_frame.width, settled_frame.height * 2))
    sample.paste(bar_frames[0], (0, 0))
    sample.paste(settled_frame, (0, settled_frame.height))
    palette_ref = sample.quantize(colors=32, method=Image.Quantize.FASTOCTREE)

    p_frames = [
        f.quantize(palette=palette_ref, dither=Image.Dither.NONE) for f in bar_frames
    ]
    # Hold the green final frame for ~900ms (15 x 60ms) using uniform frame timing
    p_frames.extend([p_frames[-1]] * 15)

    buf = io.BytesIO()
    p_frames[0].save(
        buf,
        format="GIF",
        save_all=True,
        append_images=p_frames[1:],
        duration=60,
        loop=0,
        disposal=2,
        optimize=False,
    )
    return buf.getvalue()


def parse_turn(line: str) -> list[tuple[str, int]]:
    actions = []
    for raw in line.strip().lower().split():
        m_wait = re.fullmatch(r"(?:w|wait)(\d+)?", raw)
        if m_wait:
            frames = int(m_wait.group(1) or 30)
            actions.append(("wait", max(3, min(frames, 300))))
            continue

        m_btn = re.fullmatch(r"(\d+)?([a-z]+)(\d+)?", raw)
        if not m_btn:
            raise ValueError(f"Invalid command token: '{raw}'")
        prefix_n, name, suffix_n = m_btn.groups()
        if prefix_n and suffix_n:
            raise ValueError(f"Invalid repeat syntax: '{raw}'")
        if name not in ALIASES:
            raise ValueError(
                f"Unknown move '{name}'. Use l, r, a, b, drop (e.g. `3l a drop`)."
            )

        count = int(prefix_n or suffix_n or 1)
        act = ALIASES[name]
        if act == "drop":
            actions.append(("drop", 1))
        else:
            actions.append((act, max(1, min(count, 10))))
    return actions


class RoomTetris:
    """Manages one independent PyBoy Tetris instance for a specific room."""

    def __init__(self, room_id: str):
        self.room_id = room_id
        self.pyboy = PyBoy(ROM_PATH, window="null")
        self.pyboy.set_emulation_speed(0)

        wrapper = self.pyboy.game_wrapper
        if not isinstance(wrapper, GameWrapperTetris):
            self.pyboy.stop()
            raise RuntimeError(
                f"ROM '{ROM_PATH}' did not load GameWrapperTetris (got {type(wrapper).__name__})."
            )
        self.tetris: GameWrapperTetris = wrapper

        self.undo_stack: list[io.BytesIO] = []
        self.busy = False

        SAVES_DIR.mkdir(parents=True, exist_ok=True)
        safe_name = re.sub(r"[^a-zA-Z0-9_-]", "_", room_id)
        self.state_file = SAVES_DIR / f"tetris_{safe_name}.state"

        # Boot straight to Level 0, or resume saved state if one exists
        self.tetris.start_game()
        if self.state_file.exists():
            try:
                with open(self.state_file, "rb") as f:
                    self.pyboy.load_state(f)
            except Exception as e:
                print(f"[{room_id}] Failed to load state ({e}), starting fresh.")
        self.pyboy.tick(4, True, False)

    def save_to_disk(self) -> None:
        with open(self.state_file, "wb") as f:
            self.pyboy.save_state(f)

    def snapshot(self) -> None:
        buf = io.BytesIO()
        self.pyboy.save_state(buf)
        buf.seek(0)
        self.undo_stack.append(buf)
        if len(self.undo_stack) > MAX_UNDO:
            self.undo_stack.pop(0)

    def undo(self) -> bool:
        if not self.undo_stack:
            return False
        buf = self.undo_stack.pop()
        buf.seek(0)
        self.pyboy.load_state(buf)
        self.pyboy.tick(1, True, False)
        self.save_to_disk()
        return True

    def reset(self) -> bytes:
        self.undo_stack.clear()
        self.tetris.reset_game()
        self.pyboy.tick(4, True, False)
        self.save_to_disk()
        return encode_png(grab_frame(self.pyboy))

    def current_png(self) -> bytes:
        return encode_png(grab_frame(self.pyboy))

    def status_line(self) -> str:
        t = self.tetris
        if t.game_over():
            return f"💀 GAME OVER! Final Score: {t.score} | Lines: {t.lines} — type `!tetris reset` to play again"
        return f"🧱 Score: {t.score} | Lines: {t.lines} | Lvl: {t.level} | Next: {t.next_tetromino()}"

    def step(self, actions: list[tuple[str, int]]) -> tuple[bytes, str]:
        """
        Executes actions and returns (media_bytes, filename).
        - If actions include 'drop' or 'wait': returns animated GIF ('tetris.gif').
        - If actions are only nudges/rotations: returns crisp static PNG ('tetris.png').
        """
        self.snapshot()
        frames = [grab_frame(self.pyboy)]
        stride = 3
        animate = any(act in ("drop", "wait") for act, _ in actions)

        for act, count in actions:
            if self.tetris.game_over():
                break

            if act == "wait":
                for _ in range(max(1, count // stride)):
                    self.pyboy.tick(stride)
                    frames.append(grab_frame(self.pyboy))

            elif act == "drop":
                lines_before = self.tetris.lines
                prev_area = np.array(self.tetris.game_area(), copy=True)
                unchanged_steps = 0

                self.pyboy.button_press("down")
                for _ in range(90):
                    self.pyboy.tick(stride)
                    frames.append(grab_frame(self.pyboy))
                    if self.tetris.game_over():
                        break
                    curr_area = np.array(self.tetris.game_area(), copy=True)
                    if np.array_equal(curr_area, prev_area):
                        unchanged_steps += 1
                        if unchanged_steps >= 3:
                            break
                    else:
                        unchanged_steps = 0
                        prev_area = curr_area
                self.pyboy.button_release("down")

                if not self.tetris.game_over():
                    for _ in range(4):
                        self.pyboy.tick(stride)
                        frames.append(grab_frame(self.pyboy))
                    if self.tetris.lines > lines_before:
                        for _ in range(28):
                            self.pyboy.tick(stride)
                            frames.append(grab_frame(self.pyboy))

            else:
                for _ in range(count):
                    self.pyboy.button_press(act)
                    self.pyboy.tick(3)
                    self.pyboy.button_release(act)
                    self.pyboy.tick(5)
                    if animate:
                        frames.append(grab_frame(self.pyboy))

        # Final settle tick so LCD/tilemap is 100% caught up
        self.pyboy.tick(2)
        final_frame = grab_frame(self.pyboy)
        frames.append(final_frame)

        self.save_to_disk()

        if not animate:
            return encode_png(final_frame), "tetris.png"

        if len(frames) > 55:
            step_n = len(frames) // 45
            frames = frames[::step_n] + [frames[-1]]

        return encode_gif(frames), "tetris.gif"

    def close(self) -> None:
        self.pyboy.stop()


# ---------------------------------------------------------------- Bot Wiring

bot = Bot("TetrisBot", rooms=cli_args.rooms)
games: dict[str, RoomTetris] = {}


def get_game(room: str, create: bool = False) -> Optional[RoomTetris]:
    if room not in games and create:
        games[room] = RoomTetris(room)
    return games.get(room)


async def execute_moves(msg, move_str: str):
    game = get_game(msg.room, create=False)
    if not game:
        return await msg.reply(
            "No Tetris game active here yet. Type `!tetris` to start!"
        )

    if game.tetris.game_over():
        return await msg.reply(
            f"Game is over (Score: {game.tetris.score})! Type `!tetris reset` to start a new one."
        )

    if game.busy:
        return await msg.reply(
            "⏳ Still uploading the previous turn, try again in a second!"
        )

    try:
        actions = parse_turn(move_str)
    except ValueError as e:
        return await msg.reply(str(e))

    if not actions:
        return await msg.reply("Give me a move! e.g. `!t 3l a drop` or `!drop`")

    game.busy = True
    try:
        media_bytes, filename = game.step(actions)
        await msg.send_media(
            media_bytes,
            caption=f"{game.status_line()}  ({msg.sender}: `{move_str.strip()}`)",
            filename=filename,
        )
    finally:
        game.busy = False


@bot.command("tetris")
async def cmd_tetris(msg, args):
    sub = args.strip().lower()
    if sub == "help":
        return await cmd_help(msg, "")

    game = get_game(msg.room, create=True)
    if game is None:
        return

    if sub == "reset" or game.tetris.game_over():
        png_bytes = game.reset()
        return await msg.send_media(
            png_bytes,
            caption=f"🎮 Fresh Game Boy Tetris started by {msg.sender}!\n{game.status_line()}\nPlay: `!t 3l a drop`, `!l`, `!r`, `!a`, `!b`, `!drop`",
            filename="tetris.png",
        )

    await msg.send_media(
        game.current_png(),
        caption=f"{game.status_line()}\nPlay: `!t 3l a drop`, `!l`, `!r`, `!a`, `!b`, `!drop`, `!thelp`",
        filename="tetris.png",
    )


@bot.command("t")
async def cmd_t(msg, args):
    await execute_moves(msg, args)


@bot.command("m")
async def cmd_m(msg, args):
    await execute_moves(msg, args)


@bot.command("drop")
async def cmd_drop(msg, args):
    moves = f"{args.strip()} drop".strip()
    await execute_moves(msg, moves)


@bot.command("l")
async def cmd_left(msg, args):
    n = args.strip() if args.strip().isdigit() else ""
    await execute_moves(msg, f"{n}l")


@bot.command("r")
async def cmd_right(msg, args):
    n = args.strip() if args.strip().isdigit() else ""
    await execute_moves(msg, f"{n}r")


@bot.command("a")
async def cmd_a(msg, args):
    n = args.strip() if args.strip().isdigit() else ""
    await execute_moves(msg, f"{n}a")


@bot.command("b")
async def cmd_b(msg, args):
    n = args.strip() if args.strip().isdigit() else ""
    await execute_moves(msg, f"{n}b")


@bot.command("undo")
async def cmd_undo(msg, args):
    game = get_game(msg.room, create=False)
    if not game:
        return await msg.reply("No Tetris game running in this room.")
    if not game.undo_stack:
        return await msg.reply("Nothing to undo!")

    if UNDO_COST > 0:
        paid = await msg.charge(UNDO_COST, "Rewind 1 Tetris move")
        if not paid:
            return await msg.reply("Undo cancelled (not paid).")

    if game.undo():
        await msg.send_media(
            game.current_png(),
            caption=f"⏪ {msg.sender} rewound 1 turn!\n{game.status_line()}",
            filename="tetris.png",
        )


@bot.command("thelp")
async def cmd_help(msg, args):
    await msg.reply(
        "🧱 **Tetris Controls**\n"
        "• `!tetris` / `!tetris reset` — Start or reset\n"
        "• `!t <chain>` — Chain moves in 1 turn, e.g. `!t 3l a drop` or `!t 2r b d`\n"
        "• `!l [n]` / `!r [n]` — Move left/right (e.g. `!l 3`)\n"
        "• `!a` / `!b` — Rotate clockwise / counter-clockwise\n"
        "• `!drop` — Drop piece until it locks\n"
        "• `!undo` — Rewind 1 turn" + (f" ({UNDO_COST} coins)" if UNDO_COST else "")
    )


if __name__ == "__main__":
    print(f"Starting TetrisBot in rooms: {', '.join(cli_args.rooms)}")
    try:
        bot.run()
    finally:
        for g in games.values():
            g.close()
