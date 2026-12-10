"""
3D First-Person Maze Bot for PureTalk (Wolfenstein-style raycaster).

Requirements:
  pip install numpy pillow

Usage:
  python examples/maze3d.py
  python examples/maze3d.py --size 7 --rooms global_sfw_lounge global_nsfw_den --reward 15
"""

import argparse
import io
import math
import os
import random
import re
from collections import deque
from pathlib import Path
from typing import Optional

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from puretalk import Bot
from puretalk.client import PureTalkError


RENDER_W, RENDER_H = 240, 180  # Internal raycaster resolution
SCALE = 2  # Upscaled to 480x360
BAR_H = 6
TEX_SIZE = 64


# ---------------------------------------------------------------- CLI Args

parser = argparse.ArgumentParser(description="PureTalk 3D First-Person Maze Bot")
parser.add_argument(
    "-s",
    "--size",
    type=int,
    default=6,
    help="Maze room grid size (default: 6 -> 13x13 tiles)",
)
parser.add_argument(
    "-r",
    "--rooms",
    nargs="+",
    default=["global_sfw_lounge", "global_nsfw_den"],
    help="Room IDs to join",
)
parser.add_argument(
    "--reward",
    type=int,
    default=0,
    help="Optional PureTalk coin reward paid to the player who escapes (default: 0)",
)
cli_args = parser.parse_args()

MAZE_SIZE = max(3, min(cli_args.size, 25))
REWARD = max(0, cli_args.reward)


# ---------------------------------------------------------------- Fonts & Textures


def load_font(size: int, bold: bool = False):
    candidates = [
        (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
            if bold
            else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
        ),
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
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


def build_textures() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    y, x = np.mgrid[0:TEX_SIZE, 0:TEX_SIZE]

    # 1. Dungeon Stone Brick Texture
    stone = np.zeros((TEX_SIZE, TEX_SIZE, 3), dtype=np.float32)
    rng = np.random.default_rng(42)
    noise = rng.integers(-14, 15, size=(TEX_SIZE, TEX_SIZE, 1))
    stone[:, :] = [110, 118, 134]
    stone = np.clip(stone + noise, 40, 180)

    brick_h = 16
    row_idx = y // brick_h
    mortar_h = y % brick_h == 0
    offset_x = (x + (row_idx % 2) * 16) % 32
    mortar_v = offset_x == 0
    mortar = mortar_h | mortar_v
    stone[mortar] = [48, 52, 62]

    highlight = ((y % brick_h == 1) | (offset_x == 1)) & ~mortar
    stone[highlight] = np.clip(stone[highlight] + 22, 0, 220)

    # 2. Glowing Exit Portal Texture
    exit_tex = np.zeros((TEX_SIZE, TEX_SIZE, 3), dtype=np.float32)
    cx, cy = TEX_SIZE / 2.0, TEX_SIZE / 2.0
    dist = np.sqrt(((x - cx) / 22.0) ** 2 + ((y - cy) / 26.0) ** 2)
    exit_tex[:, :] = stone * 0.85
    arch = ((np.abs(x - cx) < 20) & (y > 14) & (y < 60)) | (dist < 0.88)
    pulse = np.clip(1.0 - dist * 0.65, 0.25, 1.0)
    exit_tex[arch, 0] = 30 * pulse[arch]
    exit_tex[arch, 1] = 235 * pulse[arch]
    exit_tex[arch, 2] = 150 * pulse[arch]
    core = dist < 0.42
    exit_tex[core] = [215, 255, 225]

    # 3. Ceiling & Floor Gradient Background
    bg = np.zeros((RENDER_H, RENDER_W, 3), dtype=np.uint8)
    half = RENDER_H // 2
    for row in range(half):
        t = (half - row) / half
        c_val = int(14 + 26 * (t**1.4))
        bg[row, :] = (c_val, c_val + 4, c_val + 12)
    for row in range(half, RENDER_H):
        t = (row - half) / half
        bg[row, :] = (int(16 + 44 * t), int(16 + 40 * t), int(20 + 36 * t))

    return stone.astype(np.uint8), exit_tex.astype(np.uint8), bg


TEX_STONE, TEX_EXIT, BG_RGB = build_textures()


# ---------------------------------------------------------------- Maze Generator


def generate_maze(
    rooms: int, seed: Optional[int] = None
) -> tuple[np.ndarray, int, int, int]:
    rng = random.Random(seed)
    h = w = rooms * 2 + 1
    maze = np.ones((h, w), dtype=np.int32)

    sx, sy = 1, 1
    maze[sy, sx] = 0
    stack = [(sx, sy)]
    dirs = [(0, -2), (2, 0), (0, 2), (-2, 0)]

    while stack:
        cx, cy = stack[-1]
        shuffled = dirs[:]
        rng.shuffle(shuffled)
        carved = False
        for dx, dy in shuffled:
            nx, ny = cx + dx, cy + dy
            if 1 <= nx < w - 1 and 1 <= ny < h - 1 and maze[ny, nx] == 1:
                maze[cy + dy // 2, cx + dx // 2] = 0
                maze[ny, nx] = 0
                stack.append((nx, ny))
                carved = True
                break
        if not carved:
            stack.pop()

    # Light braiding (~12% of dead-ends open a loop)
    for y in range(1, h - 1, 2):
        for x in range(1, w - 1, 2):
            open_neighbors = sum(
                1
                for dx, dy in ((0, -1), (1, 0), (0, 1), (-1, 0))
                if maze[y + dy, x + dx] == 0
            )
            if open_neighbors == 1 and rng.random() < 0.12:
                candidates = [
                    (x + dx, y + dy)
                    for dx, dy in ((0, -1), (1, 0), (0, 1), (-1, 0))
                    if 1 <= x + 2 * dx < w - 1
                    and 1 <= y + 2 * dy < h - 1
                    and maze[y + dy, x + dx] == 1
                ]
                if candidates:
                    wx, wy = rng.choice(candidates)
                    maze[wy, wx] = 0

    # BFS to place Exit Portal at the farthest reachable cell
    dist_map = {(sx, sy): 0}
    parent_map: dict[tuple[int, int], Optional[tuple[int, int]]] = {(sx, sy): None}
    q = deque([(sx, sy)])
    farthest = (sx, sy)

    while q:
        cx, cy = q.popleft()
        if dist_map[(cx, cy)] > dist_map[farthest]:
            farthest = (cx, cy)
        for dx, dy in ((0, -1), (1, 0), (0, 1), (-1, 0)):
            nx, ny = cx + dx, cy + dy
            if maze[ny, nx] == 0 and (nx, ny) not in dist_map:
                dist_map[(nx, ny)] = dist_map[(cx, cy)] + 1
                parent_map[(nx, ny)] = (cx, cy)
                q.append((nx, ny))

    fx, fy = farthest
    prev = parent_map.get(farthest)
    placed_exit = False
    if prev:
        adx, ady = fx - prev[0], fy - prev[1]
        if maze[fy + ady, fx + adx] == 1:
            maze[fy + ady, fx + adx] = 2
            placed_exit = True
    if not placed_exit:
        for dx, dy in ((0, -1), (1, 0), (0, 1), (-1, 0)):
            if maze[fy + dy, fx + dx] == 1:
                maze[fy + dy, fx + dx] = 2
                break

    dir_vectors = [(0, -1), (1, 0), (0, 1), (-1, 0)]
    start_dir = 1
    for i, (dx, dy) in enumerate(dir_vectors):
        if maze[sy + dy, sx + dx] == 0:
            start_dir = i
            break

    return maze, sx, sy, start_dir


# ---------------------------------------------------------------- Vectorized 3D Raycaster


def render_3d_view(
    maze: np.ndarray,
    px: float,
    py: float,
    theta: float,
    steps: int,
    escaped: bool = False,
    banner: str = "",
) -> Image.Image:
    maze_h, maze_w = maze.shape
    fov = 0.66

    dir_x = math.sin(theta)
    dir_y = -math.cos(theta)
    plane_x = math.cos(theta) * fov
    plane_y = math.sin(theta) * fov

    camera_x = np.linspace(-1.0, 1.0, RENDER_W, dtype=np.float32)
    ray_dx = dir_x + plane_x * camera_x
    ray_dy = dir_y + plane_y * camera_x

    safe_dx = np.where(np.abs(ray_dx) < 1e-8, 1e-8, ray_dx)
    safe_dy = np.where(np.abs(ray_dy) < 1e-8, 1e-8, ray_dy)

    delta_x = np.abs(1.0 / safe_dx)
    delta_y = np.abs(1.0 / safe_dy)

    map_x = np.full(RENDER_W, int(math.floor(px)), dtype=np.int32)
    map_y = np.full(RENDER_W, int(math.floor(py)), dtype=np.int32)

    step_x = np.where(ray_dx < 0, -1, 1)
    step_y = np.where(ray_dy < 0, -1, 1)

    side_dist_x = np.where(
        ray_dx < 0, (px - map_x) * delta_x, (map_x + 1.0 - px) * delta_x
    )
    side_dist_y = np.where(
        ray_dy < 0, (py - map_y) * delta_y, (map_y + 1.0 - py) * delta_y
    )

    hit = np.zeros(RENDER_W, dtype=bool)
    side = np.zeros(RENDER_W, dtype=np.int32)
    tile = np.zeros(RENDER_W, dtype=np.int32)

    for _ in range(maze_h + maze_w + 4):
        active = ~hit
        if not np.any(active):
            break

        step_in_x = active & (side_dist_x < side_dist_y)
        step_in_y = active & ~step_in_x

        side_dist_x = np.where(step_in_x, side_dist_x + delta_x, side_dist_x)
        map_x = np.where(step_in_x, map_x + step_x, map_x)
        side = np.where(step_in_x, 0, side)

        side_dist_y = np.where(step_in_y, side_dist_y + delta_y, side_dist_y)
        map_y = np.where(step_in_y, map_y + step_y, map_y)
        side = np.where(step_in_y, 1, side)

        cx = np.clip(map_x, 0, maze_w - 1)
        cy = np.clip(map_y, 0, maze_h - 1)
        cell = maze[cy, cx]

        newly_hit = active & (cell > 0)
        hit |= newly_hit
        tile = np.where(newly_hit, cell, tile)

    perp_dist = np.where(side == 0, side_dist_x - delta_x, side_dist_y - delta_y)
    perp_dist = np.maximum(perp_dist, 0.08)

    wall_x = np.where(side == 0, py + perp_dist * ray_dy, px + perp_dist * ray_dx)
    wall_x = wall_x - np.floor(wall_x)
    tex_x = np.clip((wall_x * TEX_SIZE).astype(np.int32), 0, TEX_SIZE - 1)

    line_h = np.maximum(1, (RENDER_H / perp_dist).astype(np.int32))
    draw_start = np.clip(-line_h // 2 + RENDER_H // 2, 0, RENDER_H)
    draw_end = np.clip(line_h // 2 + RENDER_H // 2, 0, RENDER_H)

    ys = np.arange(RENDER_H, dtype=np.float32)[:, None]
    tex_y = (
        (ys - (RENDER_H / 2.0 - line_h[None, :] / 2.0)) / line_h[None, :]
    ) * TEX_SIZE
    tex_y = np.clip(tex_y.astype(np.int32), 0, TEX_SIZE - 1)

    stone_px = TEX_STONE[tex_y, tex_x[None, :]]
    exit_px = TEX_EXIT[tex_y, tex_x[None, :]]
    is_exit = (tile == 2)[None, :, None]
    wall_px = np.where(is_exit, exit_px, stone_px).astype(np.float32)

    side_shade = np.where(side == 1, 0.72, 1.0)[None, :, None]
    fog = np.clip(1.0 / (1.0 + 0.12 * (perp_dist**1.35)), 0.14, 1.0)[None, :, None]
    fog = np.where(is_exit, np.maximum(fog, 0.65), fog)
    wall_px = np.clip(wall_px * side_shade * fog, 0, 255).astype(np.uint8)

    wall_mask = (ys >= draw_start[None, :]) & (ys < draw_end[None, :])
    frame_rgb = np.where(wall_mask[:, :, None], wall_px, BG_RGB)

    img = Image.fromarray(frame_rgb, mode="RGB").resize(
        (RENDER_W * SCALE, RENDER_H * SCALE), Image.NEAREST
    )
    draw = ImageDraw.Draw(img)

    names = ["NORTH", "EAST", "SOUTH", "WEST"]
    dir_idx = round((theta % (2 * math.pi)) / (math.pi / 2)) % 4
    f_hud = load_font(15, bold=True)
    f_big = load_font(26, bold=True)

    W, H = img.size
    draw.rectangle([0, 0, W, 30], fill="#09090b")
    draw.text((12, 6), f"COMPASS: {names[dir_idx]}", font=f_hud, fill="#facc15")
    steps_txt = f"STEPS: {steps}"
    bbox = draw.textbbox((0, 0), steps_txt, font=f_hud)
    draw.text((W - (bbox[2] - bbox[0]) - 12, 6), steps_txt, font=f_hud, fill="#e4e4e7")

    if banner and not escaped:
        draw.rectangle([0, H - 28, W, H], fill="#18181b")
        draw.text((12, H - 23), banner, font=f_hud, fill="#f87171")

    if escaped:
        draw.rectangle(
            [40, H // 2 - 48, W - 40, H // 2 + 48],
            fill="#052e16",
            outline="#22c55e",
            width=3,
        )
        win_txt = "YOU ESCAPED!"
        sub_txt = f"Solved in {steps} steps! Type !maze new"
        b1 = draw.textbbox((0, 0), win_txt, font=f_big)
        b2 = draw.textbbox((0, 0), sub_txt, font=f_hud)
        draw.text(
            ((W - (b1[2] - b1[0])) / 2, H // 2 - 34),
            win_txt,
            font=f_big,
            fill="#4ade80",
        )
        draw.text(
            ((W - (b2[2] - b2[0])) / 2, H // 2 + 8), sub_txt, font=f_hud, fill="#dcfce7"
        )

    return img


# ---------------------------------------------------------------- Encoding


def encode_png(frame: Image.Image) -> bytes:
    buf = io.BytesIO()
    frame.save(buf, format="PNG")
    return buf.getvalue()


def encode_gif(frames: list[Image.Image]) -> bytes:
    if len(frames) > 55:
        step = len(frames) // 45
        frames = frames[::step] + [frames[-1]]

    total = len(frames)
    if total == 1:
        return encode_png(frames[0])

    bar_frames = []
    for i, f in enumerate(frames):
        w, h = f.size
        out = Image.new("RGB", (w, h + BAR_H), "#18181b")
        out.paste(f, (0, 0))
        d = ImageDraw.Draw(out)
        done = i == total - 1
        fill_w = max(1, int(w * ((i + 1) / total)))
        d.rectangle(
            [0, h, fill_w - 1, h + BAR_H - 1], fill="#22c55e" if done else "#facc15"
        )
        bar_frames.append(out)

    sample = Image.new("RGB", (bar_frames[0].width, bar_frames[0].height * 2))
    sample.paste(bar_frames[0], (0, 0))
    sample.paste(bar_frames[-1], (0, bar_frames[0].height))
    palette_ref = sample.quantize(colors=64, method=Image.Quantize.FASTOCTREE)

    p_frames = [
        f.quantize(palette=palette_ref, dither=Image.Dither.NONE) for f in bar_frames
    ]
    p_frames.extend([p_frames[-1]] * 14)  # Hold green settled frame (~840ms)

    buf = io.BytesIO()
    p_frames[0].save(
        buf,
        format="GIF",
        save_all=True,
        append_images=p_frames[1:],
        duration=55,
        loop=0,
        disposal=2,
        optimize=False,
    )
    return buf.getvalue()


# ---------------------------------------------------------------- Maze State


class MazeGame:
    DIR_VECTORS = [(0, -1), (1, 0), (0, 1), (-1, 0)]  # N, E, S, W

    def __init__(self, rooms: int):
        self.rooms = rooms
        self.undo_stack: list[tuple[int, int, int, int, bool]] = []
        self.best_steps: Optional[int] = None
        self.busy = False
        self.reset()

    def reset(self) -> None:
        self.maze, self.gx, self.gy, self.dir_idx = generate_maze(self.rooms)
        self.steps = 0
        self.escaped = False
        self.undo_stack.clear()

    def theta(self) -> float:
        return self.dir_idx * (math.pi / 2.0)

    def current_png(self) -> bytes:
        frame = render_3d_view(
            self.maze,
            self.gx + 0.5,
            self.gy + 0.5,
            self.theta(),
            self.steps,
            self.escaped,
        )
        return encode_png(frame)

    def snapshot(self) -> None:
        self.undo_stack.append(
            (self.gx, self.gy, self.dir_idx, self.steps, self.escaped)
        )
        if len(self.undo_stack) > 25:
            self.undo_stack.pop(0)

    def undo(self) -> bool:
        if not self.undo_stack:
            return False
        self.gx, self.gy, self.dir_idx, self.steps, self.escaped = self.undo_stack.pop()
        return True

    def execute_chain(self, tokens: list[tuple[str, int]]) -> tuple[bytes, str, bool]:
        """Returns (gif_bytes, banner_text, newly_escaped)."""
        was_escaped = self.escaped
        self.snapshot()
        frames = [
            render_3d_view(
                self.maze,
                self.gx + 0.5,
                self.gy + 0.5,
                self.theta(),
                self.steps,
                self.escaped,
            )
        ]
        banner = ""
        cur_theta = self.theta()

        for act, count in tokens:
            if self.escaped:
                break

            if act in ("left", "right", "uturn"):
                delta = (
                    -math.pi / 2
                    if act == "left"
                    else (math.pi / 2 if act == "right" else math.pi)
                )
                for _ in range(count):
                    start_theta = cur_theta
                    end_theta = cur_theta + delta
                    n_sub = 7 if act != "uturn" else 10
                    for k in range(1, n_sub + 1):
                        t = k / n_sub
                        ease = t * t * (3 - 2 * t)
                        frames.append(
                            render_3d_view(
                                self.maze,
                                self.gx + 0.5,
                                self.gy + 0.5,
                                start_theta + delta * ease,
                                self.steps,
                            )
                        )
                    self.dir_idx = (
                        self.dir_idx
                        + (-1 if act == "left" else (1 if act == "right" else 2))
                    ) % 4
                    cur_theta = end_theta

            elif act in ("forward", "backward", "strafe_left", "strafe_right"):
                offset = {
                    "forward": 0,
                    "strafe_right": 1,
                    "backward": 2,
                    "strafe_left": 3,
                }[act]
                move_dir = (self.dir_idx + offset) % 4
                dx, dy = self.DIR_VECTORS[move_dir]

                for _ in range(count):
                    nx, ny = self.gx + dx, self.gy + dy
                    target_cell = int(self.maze[ny, nx])
                    if target_cell == 1:
                        banner = "Bonk! Wall in the way."
                        break

                    sx, sy = self.gx + 0.5, self.gy + 0.5
                    n_sub = 6
                    for k in range(1, n_sub + 1):
                        t = k / n_sub
                        ease = t * t * (3 - 2 * t)
                        scale_dist = 0.65 if target_cell == 2 else 1.0
                        frames.append(
                            render_3d_view(
                                self.maze,
                                sx + dx * ease * scale_dist,
                                sy + dy * ease * scale_dist,
                                cur_theta,
                                self.steps + 1,
                                escaped=(target_cell == 2 and k == n_sub),
                            )
                        )
                    self.steps += 1
                    if target_cell == 2:
                        self.escaped = True
                        break
                    self.gx, self.gy = nx, ny
                if banner:
                    break

        if not self.escaped:
            frames.append(
                render_3d_view(
                    self.maze,
                    self.gx + 0.5,
                    self.gy + 0.5,
                    self.theta(),
                    self.steps,
                    False,
                    banner=banner,
                )
            )

        newly_escaped = self.escaped and not was_escaped
        return encode_gif(frames), banner, newly_escaped


def parse_commands(line: str) -> list[tuple[str, int]]:
    ALIASES = {
        "f": "forward",
        "forward": "forward",
        "w": "forward",
        "up": "forward",
        "b": "backward",
        "back": "backward",
        "backward": "backward",
        "s": "backward",
        "down": "backward",
        "l": "left",
        "left": "left",
        "r": "right",
        "right": "right",
        "u": "uturn",
        "uturn": "uturn",
        "turn": "uturn",
        "180": "uturn",
        "sl": "strafe_left",
        "sr": "strafe_right",
    }
    actions = []
    for raw in line.strip().lower().split():
        if raw == "180":
            actions.append(("uturn", 1))
            continue
        m = re.fullmatch(r"(\d+)?([a-z_]+)(\d+)?", raw)
        if not m:
            raise ValueError(f"Unknown command '{raw}'")
        pre, name, suf = m.groups()
        if pre and suf:
            raise ValueError(f"Invalid repeat format '{raw}'")
        if name not in ALIASES:
            raise ValueError(f"Unknown move '{name}'. Try `!mhelp` for controls.")
        count = int(pre or suf or 1)
        actions.append((ALIASES[name], max(1, min(count, 10))))
    return actions


# ---------------------------------------------------------------- Bot Wiring

bot = Bot("Maze3DBot", rooms=cli_args.rooms)
games: dict[str, MazeGame] = {}


def get_game(room: str, create: bool = False) -> Optional[MazeGame]:
    if room not in games and create:
        games[room] = MazeGame(MAZE_SIZE)
    return games.get(room)


async def handle_move(msg, move_str: str):
    game = get_game(msg.room, create=False)
    if not game:
        return await msg.reply("No 3D maze active yet! Type `!maze` to enter one.")

    if game.escaped:
        return await msg.reply(
            f"Maze already escaped in {game.steps} steps! Type `!maze new` to generate another."
        )

    if game.busy:
        return await msg.reply(
            "⏳ Still rendering the previous move, try again in a second!"
        )

    try:
        tokens = parse_commands(move_str)
    except ValueError as e:
        return await msg.reply(str(e))

    if not tokens:
        return await msg.reply("Give me a move! e.g. `!go 2f r f`, `!f`, `!l`, `!r`")

    game.busy = True
    try:
        gif_bytes, banner, newly_escaped = game.execute_chain(tokens)
        if newly_escaped:
            record_msg = ""
            if game.best_steps is None or game.steps < game.best_steps:
                game.best_steps = game.steps
                record_msg = " 🏆 New room record!"
            caption = (
                f"🎉 {msg.sender} ESCAPED the {MAZE_SIZE}×{MAZE_SIZE} 3D Maze in {game.steps} steps!{record_msg}\n"
                f"Type `!maze new` to play another."
            )
        else:
            note = f" — {banner}" if banner else ""
            caption = (
                f"🧭 {msg.sender}: `{move_str.strip()}` (Steps: {game.steps}){note}"
            )

        await msg.send_media(gif_bytes, caption=caption, filename="maze.gif")

        if newly_escaped and REWARD > 0:
            try:
                await msg.pay(REWARD, f"Escaped the 3D Maze in {game.steps} steps!")
                await msg.say(f"🪙 Paid {REWARD} coins to {msg.sender}!")
            except PureTalkError as e:
                print(f"[Maze3DBot] Could not pay reward: {e}")
    finally:
        game.busy = False


@bot.command("maze")
async def cmd_maze(msg, args):
    sub = args.strip().lower()
    if sub == "help":
        return await cmd_mhelp(msg, "")

    game = get_game(msg.room, create=True)
    if game is None:
        return

    if sub in ("new", "reset") or game.escaped:
        game.reset()
        return await msg.send_media(
            game.current_png(),
            caption=(
                f"🧱 Fresh {MAZE_SIZE}×{MAZE_SIZE} 3D Maze generated by {msg.sender}!\n"
                f"Find the glowing green Exit Portal. Move: `!go 2f r f`, `!f`, `!l`, `!r`, `!mhelp`"
            ),
            filename="maze.png",
        )

    await msg.send_media(
        game.current_png(),
        caption=f"🧭 3D Maze (Steps: {game.steps}) — `!go 2f r f`, `!f`, `!l`, `!r`, `!mhelp`",
        filename="maze.png",
    )


@bot.command("look")
async def cmd_look(msg, args):
    game = get_game(msg.room, create=False)
    if not game:
        return await msg.reply("No maze active here. Type `!maze` to start!")
    await msg.send_media(
        game.current_png(),
        caption=f"👀 Current view (Steps: {game.steps})",
        filename="maze.png",
    )


@bot.command("go")
async def cmd_go(msg, args):
    await handle_move(msg, args)


@bot.command("walk")
async def cmd_walk(msg, args):
    await handle_move(msg, args)


@bot.command("f")
async def cmd_forward(msg, args):
    n = args.strip()
    await handle_move(msg, f"{n}f" if n.isdigit() else "f")


@bot.command("b")
async def cmd_back(msg, args):
    n = args.strip()
    await handle_move(msg, f"{n}b" if n.isdigit() else "b")


@bot.command("l")
async def cmd_left(msg, args):
    n = args.strip()
    await handle_move(msg, f"{n}l" if n.isdigit() else "l")


@bot.command("r")
async def cmd_right(msg, args):
    n = args.strip()
    await handle_move(msg, f"{n}r" if n.isdigit() else "r")


@bot.command("u")
async def cmd_uturn(msg, args):
    await handle_move(msg, "u")


@bot.command("sl")
async def cmd_strafe_left(msg, args):
    n = args.strip()
    await handle_move(msg, f"{n}sl" if n.isdigit() else "sl")


@bot.command("sr")
async def cmd_strafe_right(msg, args):
    n = args.strip()
    await handle_move(msg, f"{n}sr" if n.isdigit() else "sr")


@bot.command("mundo")
async def cmd_undo(msg, args):
    game = get_game(msg.room, create=False)
    if not game:
        return await msg.reply("No maze running here.")
    if game.undo():
        await msg.send_media(
            game.current_png(),
            caption=f"⏪ {msg.sender} rewound 1 move (Steps: {game.steps})",
            filename="maze.png",
        )
    else:
        await msg.reply("Nothing to undo.")


@bot.command("mhelp")
async def cmd_mhelp(msg, args):
    await msg.reply(
        "🧭 **3D Maze Controls**\n"
        "• `!maze` / `!maze new` — Enter or reset maze\n"
        "• `!go <moves>` — Chain moves, e.g. `!go 2f r 3f`\n"
        "• `!f [n]` / `!b [n]` — Walk forward / backward\n"
        "• `!l` / `!r` / `!u` — Turn 90° left / 90° right / 180°\n"
        "• `!sl` / `!sr` — Strafe left / right\n"
        "• `!look` / `!mundo` — View static frame / undo 1 move"
    )


if __name__ == "__main__":
    print(
        f"Starting Maze3DBot ({MAZE_SIZE}x{MAZE_SIZE}) in rooms: {', '.join(cli_args.rooms)}"
    )
    bot.run()
