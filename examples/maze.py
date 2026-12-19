"""
3D First-Person Maze Shooter Bot for PureTalk (Raycaster + Z-Buffered Enemies).

Requirements:
  pip install numpy pillow

Usage:
  python examples/maze3d.py
  python examples/maze3d.py --size 6 --rooms global_sfw_lounge global_nsfw_den --reward 20
"""

import argparse
import functools
import io
import math
import os
import random
import re
import subprocess
from collections import deque
from dataclasses import dataclass
from typing import Optional

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from puretalk import Bot
from puretalk.client import PureTalkError


RENDER_W, RENDER_H = 240, 180  # Internal raycaster resolution
SCALE = 2  # Upscaled to 480x360
BAR_H = 6
TEX_SIZE = 64
SPR_SIZE = 32


# ---------------------------------------------------------------- CLI Args

parser = argparse.ArgumentParser(description="PureTalk 3D Maze Shooter Bot")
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

MAZE_SIZE = max(4, min(cli_args.size, 25))
REWARD = max(0, cli_args.reward)


# ---------------------------------------------------------------- Fonts & Sprites


@functools.lru_cache(maxsize=16)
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
    try:
        out = subprocess.check_output(
            ["fc-match", "-f", "%{file}", "sans:bold" if bold else "sans"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        if out:
            candidates.insert(0, out)
    except Exception:
        pass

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

    # 1. Stone Brick Wall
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

    # 2. Glowing Exit Portal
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

    # 3. Ceiling & Floor Gradient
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


def build_enemy_sprite() -> tuple[np.ndarray, np.ndarray]:
    """Generates a 32x32 RGBA pixel-art Crimson Stalker sprite + glowing eyes mask."""
    img = Image.new("RGBA", (SPR_SIZE, SPR_SIZE), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # Horns (amber/bone)
    d.polygon(
        [(7, 9), (4, 2), (10, 6)], fill=(245, 158, 11, 255), outline=(20, 10, 10, 255)
    )
    d.polygon(
        [(25, 9), (28, 2), (22, 6)], fill=(245, 158, 11, 255), outline=(20, 10, 10, 255)
    )

    # Head
    d.ellipse([9, 5, 23, 17], fill=(153, 27, 27, 255), outline=(15, 10, 10, 255))

    # Torso & broad shoulders
    d.polygon(
        [(6, 17), (26, 17), (23, 27), (9, 27)],
        fill=(127, 29, 29, 255),
        outline=(15, 10, 10, 255),
    )
    # Chest rib accent
    d.rectangle([12, 19, 20, 24], fill=(185, 28, 28, 255))

    # Clawed arms reaching outward
    d.polygon(
        [(6, 17), (2, 22), (5, 25), (9, 20)],
        fill=(153, 27, 27, 255),
        outline=(15, 10, 10, 255),
    )
    d.polygon(
        [(26, 17), (30, 22), (27, 25), (23, 20)],
        fill=(153, 27, 27, 255),
        outline=(15, 10, 10, 255),
    )
    # White claws
    d.point([(2, 23), (3, 24), (29, 23), (28, 24)], fill=(244, 244, 245, 255))

    # Legs
    d.rectangle([10, 27, 14, 31], fill=(69, 10, 10, 255))
    d.rectangle([18, 27, 22, 31], fill=(69, 10, 10, 255))

    # Jagged grin
    d.line([(12, 14), (20, 14)], fill=(254, 240, 138, 255), width=1)
    d.point([(13, 13), (16, 13), (19, 13)], fill=(255, 255, 255, 255))

    # Glowing crimson/bright eyes
    eyes_img = Image.new("L", (SPR_SIZE, SPR_SIZE), 0)
    ed = ImageDraw.Draw(eyes_img)
    for xy in [(12, 10), (13, 10), (19, 10), (20, 10)]:
        d.point(xy, fill=(255, 50, 50, 255))
        ed.point(xy, fill=255)

    return np.array(img, dtype=np.uint8), (np.array(eyes_img) > 0)


TEX_STONE, TEX_EXIT, BG_RGB = build_textures()
SPR_ENEMY, SPR_EYES = build_enemy_sprite()


# ---------------------------------------------------------------- Maze & Enemy Spawner


@dataclass
class Enemy:
    id: int
    x: int
    y: int
    alive: bool = True


def generate_maze(
    rooms: int, seed: Optional[int] = None
) -> tuple[np.ndarray, int, int, int, list[Enemy]]:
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

    # Light braiding (~15% loops so you can kite/flank enemies!)
    for y in range(1, h - 1, 2):
        for x in range(1, w - 1, 2):
            open_neighbors = sum(
                1
                for dx, dy in ((0, -1), (1, 0), (0, 1), (-1, 0))
                if maze[y + dy, x + dx] == 0
            )
            if open_neighbors == 1 and rng.random() < 0.15:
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

    # BFS from start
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

    # Exit portal at farthest dead-end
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

    # Spawn enemies at least 5 steps away from start
    min_spawn_dist = min(5, max(3, dist_map[farthest] // 2))
    spawn_pool = [pos for pos, d in dist_map.items() if d >= min_spawn_dist]
    rng.shuffle(spawn_pool)
    enemy_count = max(2, min(6, rooms // 2))
    enemies = [
        Enemy(id=i + 1, x=pos[0], y=pos[1])
        for i, pos in enumerate(spawn_pool[:enemy_count])
    ]

    return maze, sx, sy, start_dir, enemies


def bfs_distances(
    maze: np.ndarray, start_x: int, start_y: int
) -> dict[tuple[int, int], int]:
    h, w = maze.shape
    dist = {(start_x, start_y): 0}
    q = deque([(start_x, start_y)])
    while q:
        cx, cy = q.popleft()
        for dx, dy in ((0, -1), (1, 0), (0, 1), (-1, 0)):
            nx, ny = cx + dx, cy + dy
            if (
                0 <= nx < w
                and 0 <= ny < h
                and maze[ny, nx] == 0
                and (nx, ny) not in dist
            ):
                dist[(nx, ny)] = dist[(cx, cy)] + 1
                q.append((nx, ny))
    return dist


# ---------------------------------------------------------------- 3D Raycaster + Z-Buffered Sprites


def cast_rays(maze: np.ndarray, px: float, py: float, theta: float):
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

    return dir_x, dir_y, plane_x, plane_y, ray_dx, ray_dy, perp_dist, side, tile


def render_3d_view(
    maze: np.ndarray,
    px: float,
    py: float,
    theta: float,
    steps: int,
    kills: int,
    total_enemies: int,
    sprites: list[tuple[float, float, float, bool]],  # (sx, sy, explode_t, flash)
    radar_text: str,
    radar_color: str,
    escaped: bool = False,
    dead: bool = False,
    shooting_t: float = 0.0,
    banner: str = "",
) -> Image.Image:
    dir_x, dir_y, plane_x, plane_y, ray_dx, ray_dy, perp_dist, side, tile = cast_rays(
        maze, px, py, theta
    )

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
    frame_rgb = np.where(wall_mask[:, :, None], wall_px, BG_RGB).copy()

    # --- Z-Buffered Enemy Sprites ---
    det = plane_x * dir_y - dir_x * plane_y
    if abs(det) > 1e-8 and sprites:
        inv_det = 1.0 / det
        cam_sprites = []
        for sx, sy, explode_t, flash in sprites:
            dx, dy = sx - px, sy - py
            tx = inv_det * (dir_y * dx - dir_x * dy)
            tz = inv_det * (-plane_y * dx + plane_x * dy)
            if tz > 0.12:
                cam_sprites.append((tz, tx, explode_t, flash))

        # Back-to-front painter sort
        cam_sprites.sort(key=lambda item: item[0], reverse=True)

        for tz, tx, explode_t, flash in cam_sprites:
            screen_x = int((RENDER_W / 2.0) * (1.0 + tx / tz))
            spr_scale = 0.85 * (1.0 + explode_t * 0.4)
            spr_h = int((RENDER_H / tz) * spr_scale)
            spr_w = spr_h
            if spr_h <= 1:
                continue

            y_bot = int(RENDER_H / 2.0 + (RENDER_H / tz) * 0.48)
            y_top = y_bot - spr_h
            x_left = screen_x - spr_w // 2
            x_right = x_left + spr_w

            vx0, vx1 = max(0, x_left), min(RENDER_W, x_right)
            vy0, vy1 = max(0, y_top), min(RENDER_H, y_bot)
            if vx0 >= vx1 or vy0 >= vy1:
                continue

            cols = np.arange(vx0, vx1)
            vis_cols = tz < perp_dist[cols]
            if not np.any(vis_cols):
                continue

            rows = np.arange(vy0, vy1)
            tex_u = np.clip(
                ((cols - x_left) * SPR_SIZE / spr_w).astype(np.int32), 0, SPR_SIZE - 1
            )
            tex_v = np.clip(
                ((rows - y_top) * SPR_SIZE / spr_h).astype(np.int32), 0, SPR_SIZE - 1
            )

            patch = SPR_ENEMY[tex_v[:, None], tex_u[None, :]]
            eyes_patch = SPR_EYES[tex_v[:, None], tex_u[None, :]]

            if explode_t > 0.0:
                # Dissolve pixels stochastically as monster bursts
                rng = np.random.default_rng(int(explode_t * 1000))
                keep = rng.random(patch.shape[:2]) > explode_t
                alpha_mask = (patch[:, :, 3] > 128) & vis_cols[None, :] & keep
            else:
                alpha_mask = (patch[:, :, 3] > 128) & vis_cols[None, :]

            if not np.any(alpha_mask):
                continue

            if flash:
                shaded_rgb = np.full(
                    patch[:, :, :3].shape, [255, 240, 180], dtype=np.uint8
                )
            elif explode_t > 0.0:
                shaded_rgb = np.full(
                    patch[:, :, :3].shape, [255, 110, 40], dtype=np.uint8
                )
            else:
                efog = max(0.22, min(1.0, 1.0 / (1.0 + 0.10 * (tz**1.35))))
                shaded_rgb = np.clip(
                    patch[:, :, :3].astype(np.float32) * efog, 0, 255
                ).astype(np.uint8)
                # Keep glowing eyes bright red in the dark!
                shaded_rgb = np.where(
                    eyes_patch[:, :, None], patch[:, :, :3], shaded_rgb
                )

            frame_rgb[vy0:vy1, vx0:vx1] = np.where(
                alpha_mask[:, :, None], shaded_rgb, frame_rgb[vy0:vy1, vx0:vx1]
            )

    # Crimson death tint if caught
    if dead:
        red_overlay = np.zeros_like(frame_rgb, dtype=np.float32)
        red_overlay[:, :, 0] = 180
        frame_rgb = np.clip(
            frame_rgb.astype(np.float32) * 0.55 + red_overlay * 0.45, 0, 255
        ).astype(np.uint8)

    img = Image.fromarray(frame_rgb, mode="RGB").resize(
        (RENDER_W * SCALE, RENDER_H * SCALE), Image.NEAREST
    )
    draw = ImageDraw.Draw(img)
    W, H = img.size

    # --- Retro Blaster Weapon + Laser Beam ---
    if not dead and not escaped:
        # Center crosshair
        cx, cy = W // 2, H // 2
        draw.line([(cx - 8, cy), (cx - 3, cy)], fill="#22d3ee", width=2)
        draw.line([(cx + 3, cy), (cx + 8, cy)], fill="#22d3ee", width=2)
        draw.line([(cx, cy - 8), (cx, cy - 3)], fill="#22d3ee", width=2)
        draw.line([(cx, cy + 3), (cx, cy + 8)], fill="#22d3ee", width=2)

        # Blaster recoil offset when shooting
        recoil = int(math.sin(shooting_t * math.pi) * 14) if shooting_t > 0 else 0
        gx, gy = W // 2, H - 10 + recoil
        if shooting_t > 0 and shooting_t < 0.45:
            # Bright plasma beam from barrel to crosshair
            draw.line([(gx, gy - 54), (cx, cy)], fill="#38bdf8", width=6)
            draw.line([(gx, gy - 54), (cx, cy)], fill="#ffffff", width=2)
            # Muzzle flash
            draw.ellipse([gx - 18, gy - 72, gx + 18, gy - 36], fill="#fef08a")
            draw.ellipse([gx - 10, gy - 64, gx + 10, gy - 44], fill="#38bdf8")

        # Gun barrel & grip
        draw.polygon(
            [
                (gx - 18, gy + 12),
                (gx + 18, gy + 12),
                (gx + 12, gy - 42),
                (gx - 12, gy - 42),
            ],
            fill="#334155",
            outline="#0f172a",
            width=2,
        )
        draw.rectangle(
            [gx - 7, gy - 56, gx + 7, gy - 40],
            fill="#64748b",
            outline="#0f172a",
            width=2,
        )
        draw.rectangle([gx - 4, gy - 34, gx + 4, gy - 12], fill="#22d3ee")

    # --- HUD Header ---
    names = ["N", "E", "S", "W"]
    dir_idx = round((theta % (2 * math.pi)) / (math.pi / 2)) % 4
    f_hud = load_font(17, bold=True)
    f_big = load_font(28, bold=True)

    draw.rectangle([0, 0, W, 36], fill="#09090b")
    draw.text(
        (10, 8),
        f"DIR:{names[dir_idx]}  KILLS:{kills}/{total_enemies}",
        font=f_hud,
        fill="#e4e4e7",
    )

    rb = draw.textbbox((0, 0), radar_text, font=f_hud)
    draw.text((W - (rb[2] - rb[0]) - 10, 8), radar_text, font=f_hud, fill=radar_color)

    if banner and not escaped and not dead:
        draw.rectangle([0, 36, W, 62], fill="#18181b")
        draw.text((10, 40), banner, font=f_hud, fill="#fbbf24")

    if escaped:
        draw.rectangle(
            [36, H // 2 - 50, W - 36, H // 2 + 50],
            fill="#052e16",
            outline="#22c55e",
            width=3,
        )
        win_txt = "YOU ESCAPED!"
        sub_txt = f"Steps: {steps} | Kills: {kills}/{total_enemies} — !maze new"
        b1 = draw.textbbox((0, 0), win_txt, font=f_big)
        b2 = draw.textbbox((0, 0), sub_txt, font=f_hud)
        draw.text(
            ((W - (b1[2] - b1[0])) / 2, H // 2 - 36),
            win_txt,
            font=f_big,
            fill="#4ade80",
        )
        draw.text(
            ((W - (b2[2] - b2[0])) / 2, H // 2 + 8), sub_txt, font=f_hud, fill="#dcfce7"
        )

    if dead:
        draw.rectangle(
            [36, H // 2 - 50, W - 36, H // 2 + 50],
            fill="#450a0a",
            outline="#ef4444",
            width=3,
        )
        dead_txt = "YOU DIED!"
        sub_txt = f"Caught by a Stalker! Kills: {kills}/{total_enemies} — !maze new"
        b1 = draw.textbbox((0, 0), dead_txt, font=f_big)
        b2 = draw.textbbox((0, 0), sub_txt, font=f_hud)
        draw.text(
            ((W - (b1[2] - b1[0])) / 2, H // 2 - 36),
            dead_txt,
            font=f_big,
            fill="#fca5a5",
        )
        draw.text(
            ((W - (b2[2] - b2[0])) / 2, H // 2 + 8), sub_txt, font=f_hud, fill="#fecaca"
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

    quantized = [
        f.quantize(palette=palette_ref, dither=Image.Dither.NONE) for f in bar_frames
    ]

    # Pause 400ms on first frame, play motion smoothly at 65ms/frame, then hold final frame for 3.0s
    p_frames = [quantized[0]] + quantized + [quantized[-1]] * 5
    durations = [200, 200] + [65] * (len(quantized) - 2) + [500] * 6

    buf = io.BytesIO()
    p_frames[0].save(
        buf,
        format="GIF",
        save_all=True,
        append_images=p_frames[1:],
        duration=durations,
        loop=0,
        disposal=2,
        optimize=False,
    )
    return buf.getvalue()


# ---------------------------------------------------------------- Game Logic


class MazeGame:
    DIR_VECTORS = [(0, -1), (1, 0), (0, 1), (-1, 0)]  # N, E, S, W

    def __init__(self, rooms: int):
        self.rooms = rooms
        self.best_steps: Optional[int] = None
        self.busy = False
        self.reset()

    def reset(self) -> None:
        self.maze, self.gx, self.gy, self.dir_idx, self.enemies = generate_maze(
            self.rooms
        )
        self.steps = 0
        self.kills = 0
        self.escaped = False
        self.dead = False

    def theta(self) -> float:
        return self.dir_idx * (math.pi / 2.0)

    def alive_enemies(self) -> list[Enemy]:
        return [e for e in self.enemies if e.alive]

    def radar_info(self) -> tuple[str, str, int]:
        """Returns (hud_text, color, min_dist)."""
        alive = self.alive_enemies()
        if not alive:
            return "RADAR: ALL CLEAR", "#4ade80", 999

        dists = bfs_distances(self.maze, self.gx, self.gy)
        nearest = min(alive, key=lambda e: dists.get((e.x, e.y), 999))
        d = dists.get((nearest.x, nearest.y), 999)

        if d == 1:
            # Tell player which direction the adjacent enemy is!
            dx, dy = nearest.x - self.gx, nearest.y - self.gy
            vx, vy = self.DIR_VECTORS[self.dir_idx]
            dot = dx * vx + dy * vy
            cross = vx * dy - vy * dx
            if dot == 1:
                rel = "AHEAD! !shoot!"
            elif dot == -1:
                rel = "BEHIND YOU!"
            elif cross > 0:
                rel = "ON YOUR RIGHT!"
            else:
                rel = "ON YOUR LEFT!"
            return f"DANGER 1m ({rel})", "#ef4444", 1
        elif d == 2:
            return "PROXIMITY: 2m!", "#fb923c", 2
        elif d <= 5:
            return f"MOTION: {d}m", "#facc15", d
        else:
            return f"MOTION: {d}m", "#94a3b8", d

    def active_sprites(self) -> list[tuple[float, float, float, bool]]:
        return [(e.x + 0.5, e.y + 0.5, 0.0, False) for e in self.alive_enemies()]

    def advance_enemies(
        self, allow_lethal: bool = True
    ) -> tuple[list[tuple[Enemy, int, int, int, int]], bool]:
        """
        Moves each alive enemy 1 BFS tile closer to player.
        Returns (movements=[(enemy, old_x, old_y, new_x, new_y)], caught_player).
        """
        dists = bfs_distances(self.maze, self.gx, self.gy)
        occupied = {(e.x, e.y) for e in self.alive_enemies()}
        movements: list[tuple[Enemy, int, int, int, int]] = []
        caught = False

        # Move closest enemies first
        ordered = sorted(self.alive_enemies(), key=lambda e: dists.get((e.x, e.y), 999))
        for e in ordered:
            cur_d = dists.get((e.x, e.y), 999)
            if cur_d == 1 and not allow_lethal:
                # Turning in place gives 1 fair chance to shoot an adjacent enemy
                continue

            best_pos = None
            best_d = cur_d
            for dx, dy in ((0, -1), (1, 0), (0, 1), (-1, 0)):
                nx, ny = e.x + dx, e.y + dy
                nd = dists.get((nx, ny), 999)
                if nd < best_d and (
                    (nx, ny) not in occupied or (nx, ny) == (self.gx, self.gy)
                ):
                    best_d = nd
                    best_pos = (nx, ny)

            if best_pos:
                old_x, old_y = e.x, e.y
                occupied.discard((old_x, old_y))
                e.x, e.y = best_pos
                occupied.add(best_pos)
                movements.append((e, old_x, old_y, e.x, e.y))
                if (e.x, e.y) == (self.gx, self.gy):
                    caught = True
                    break

        return movements, caught

    def current_png(self, banner: str = "") -> bytes:
        r_txt, r_col, _ = self.radar_info()
        frame = render_3d_view(
            self.maze,
            self.gx + 0.5,
            self.gy + 0.5,
            self.theta(),
            self.steps,
            self.kills,
            len(self.enemies),
            self.active_sprites(),
            r_txt,
            r_col,
            escaped=self.escaped,
            dead=self.dead,
            banner=banner,
        )
        return encode_png(frame)

    def render_enemy_step_frames(
        self,
        frames: list[Image.Image],
        movements: list[tuple[Enemy, int, int, int, int]],
        caught: bool,
        banner: str = "",
    ) -> None:
        if not movements:
            return
        r_txt, r_col, _ = self.radar_info()
        n_sub = 5
        moving_ids = {e.id: (ox, oy, nx, ny) for e, ox, oy, nx, ny in movements}
        for k in range(1, n_sub + 1):
            t = k / n_sub
            spr = []
            for e in self.alive_enemies():
                if e.id in moving_ids:
                    ox, oy, nx, ny = moving_ids[e.id]
                    spr.append(
                        (ox + (nx - ox) * t + 0.5, oy + (ny - oy) * t + 0.5, 0.0, False)
                    )
                else:
                    spr.append((e.x + 0.5, e.y + 0.5, 0.0, False))
            frames.append(
                render_3d_view(
                    self.maze,
                    self.gx + 0.5,
                    self.gy + 0.5,
                    self.theta(),
                    self.steps,
                    self.kills,
                    len(self.enemies),
                    spr,
                    r_txt,
                    r_col,
                    dead=(caught and k == n_sub),
                    banner=banner,
                )
            )

    def shoot(self) -> tuple[bytes, Optional[Enemy], bool]:
        """Fires blaster down the corridor. Returns (gif_bytes, hit_enemy, died)."""
        px, py = self.gx + 0.5, self.gy + 0.5
        theta = self.theta()
        dir_x, dir_y, plane_x, plane_y, _, _, perp_dist, _, _ = cast_rays(
            self.maze, px, py, theta
        )

        det = plane_x * dir_y - dir_x * plane_y
        inv_det = 1.0 / det if abs(det) > 1e-8 else 0.0

        target: Optional[Enemy] = None
        best_tz = 999.0
        for e in self.alive_enemies():
            dx, dy = (e.x + 0.5) - px, (e.y + 0.5) - py
            tx = inv_det * (dir_y * dx - dir_x * dy)
            tz = inv_det * (-plane_y * dx + plane_x * dy)
            if 0.1 < tz <= 7.5 and abs(tx / tz) <= 0.24:
                sx = int(max(0, min(RENDER_W - 1, (RENDER_W / 2.0) * (1.0 + tx / tz))))
                if tz < perp_dist[sx] and tz < best_tz:
                    best_tz = tz
                    target = e

        frames: list[Image.Image] = []
        r_txt, r_col, _ = self.radar_info()

        # Render shot + hit explosion animation
        n_shot = 7
        for k in range(n_shot):
            t = k / max(1, n_shot - 1)
            spr = []
            for e in self.alive_enemies():
                if target is not None and e.id == target.id:
                    flash = k in (1, 2)
                    explode_t = max(0.0, (k - 2) / (n_shot - 3)) if k >= 2 else 0.0
                    spr.append((e.x + 0.5, e.y + 0.5, explode_t, flash))
                else:
                    spr.append((e.x + 0.5, e.y + 0.5, 0.0, False))

            frames.append(
                render_3d_view(
                    self.maze,
                    px,
                    py,
                    theta,
                    self.steps,
                    self.kills + (1 if target and k >= 3 else 0),
                    len(self.enemies),
                    spr,
                    r_txt,
                    r_col,
                    shooting_t=t,
                )
            )

        if target is not None:
            target.alive = False
            self.kills += 1

        # Remaining enemies advance 1 tile (gunfire alerts them!)
        banner = (
            f"Direct hit! Stalker eliminated!"
            if target
            else "Missed! No Stalker in sights."
        )
        movements, caught = self.advance_enemies(allow_lethal=True)
        if caught:
            self.dead = True
        self.render_enemy_step_frames(frames, movements, caught, banner=banner)

        r_txt, r_col, _ = self.radar_info()
        frames.append(
            render_3d_view(
                self.maze,
                px,
                py,
                theta,
                self.steps,
                self.kills,
                len(self.enemies),
                self.active_sprites(),
                r_txt,
                r_col,
                dead=self.dead,
                banner="" if self.dead else banner,
            )
        )
        return encode_gif(frames), target, self.dead

    def execute_chain(
        self, tokens: list[tuple[str, int]]
    ) -> tuple[bytes, str, bool, bool]:
        """Returns (gif_bytes, banner_text, newly_escaped, died)."""
        r_txt, r_col, _ = self.radar_info()
        frames = [
            render_3d_view(
                self.maze,
                self.gx + 0.5,
                self.gy + 0.5,
                self.theta(),
                self.steps,
                self.kills,
                len(self.enemies),
                self.active_sprites(),
                r_txt,
                r_col,
            )
        ]
        banner = ""
        cur_theta = self.theta()

        for act, count in tokens:
            if self.escaped or self.dead:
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
                    n_sub = 6 if act != "uturn" else 9
                    r_txt, r_col, _ = self.radar_info()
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
                                self.kills,
                                len(self.enemies),
                                self.active_sprites(),
                                r_txt,
                                r_col,
                            )
                        )
                    self.dir_idx = (
                        self.dir_idx
                        + (-1 if act == "left" else (1 if act == "right" else 2))
                    ) % 4
                    cur_theta = end_theta

                    # Turning moves distant enemies (>1 tile away) without instant-killing from behind
                    movements, caught = self.advance_enemies(allow_lethal=False)
                    self.render_enemy_step_frames(frames, movements, caught)

                    # Stop chain if an enemy got adjacent so player can react and !shoot
                    _, _, min_d = self.radar_info()
                    if min_d == 1:
                        banner = "Stalker close! Use !shoot!"
                        break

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

                    # Walking directly onto an enemy tile kills you
                    if any(e.x == nx and e.y == ny for e in self.alive_enemies()):
                        self.dead = True
                        r_txt, r_col, _ = self.radar_info()
                        frames.append(
                            render_3d_view(
                                self.maze,
                                self.gx + 0.5 + dx * 0.45,
                                self.gy + 0.5 + dy * 0.45,
                                cur_theta,
                                self.steps + 1,
                                self.kills,
                                len(self.enemies),
                                self.active_sprites(),
                                r_txt,
                                r_col,
                                dead=True,
                            )
                        )
                        break

                    sx, sy = self.gx + 0.5, self.gy + 0.5
                    n_sub = 5
                    r_txt, r_col, _ = self.radar_info()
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
                                self.kills,
                                len(self.enemies),
                                self.active_sprites(),
                                r_txt,
                                r_col,
                                escaped=(target_cell == 2 and k == n_sub),
                            )
                        )
                    self.steps += 1
                    if target_cell == 2:
                        self.escaped = True
                        break
                    self.gx, self.gy = nx, ny

                    # Enemies advance 1 step after each player step
                    movements, caught = self.advance_enemies(allow_lethal=True)
                    if caught:
                        self.dead = True
                    self.render_enemy_step_frames(frames, movements, caught)
                    if self.dead:
                        break

                    _, _, min_d = self.radar_info()
                    if min_d == 1:
                        banner = "Stalker right next to you! !shoot!"
                        break
                if banner or self.dead or self.escaped:
                    break

        if not self.escaped and not self.dead:
            r_txt, r_col, _ = self.radar_info()
            frames.append(
                render_3d_view(
                    self.maze,
                    self.gx + 0.5,
                    self.gy + 0.5,
                    self.theta(),
                    self.steps,
                    self.kills,
                    len(self.enemies),
                    self.active_sprites(),
                    r_txt,
                    r_col,
                    banner=banner,
                )
            )

        return encode_gif(frames), banner, self.escaped, self.dead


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
    if game.dead:
        return await msg.reply(
            "💀 You died! Type `!maze new` to respawn in a fresh maze."
        )
    if game.busy:
        return await msg.reply(
            "⏳ Still rendering the previous turn, try again in a second!"
        )

    try:
        tokens = parse_commands(move_str)
    except ValueError as e:
        return await msg.reply(str(e))

    if not tokens:
        return await msg.reply(
            "Give me a move! e.g. `!go 2f r f`, `!f`, `!l`, `!r`, `!shoot`"
        )

    game.busy = True
    try:
        gif_bytes, banner, newly_escaped, died = game.execute_chain(tokens)
        if died:
            caption = f"💀 {msg.sender} was caught by a Stalker! (Kills: {game.kills}/{len(game.enemies)}, Steps: {game.steps}) — Type `!maze new`!"
        elif newly_escaped:
            record_msg = ""
            if game.best_steps is None or game.steps < game.best_steps:
                game.best_steps = game.steps
                record_msg = " 🏆 New room record!"
            caption = (
                f"🎉 {msg.sender} ESCAPED in {game.steps} steps (Kills: {game.kills}/{len(game.enemies)})!{record_msg}\n"
                f"Type `!maze new` to play again."
            )
        else:
            note = f" — {banner}" if banner else ""
            caption = f"🧭 {msg.sender}: `{move_str.strip()}` (Steps: {game.steps} | Kills: {game.kills}/{len(game.enemies)}){note}"

        await msg.send_media(gif_bytes, caption=caption, filename="maze.gif")

        if newly_escaped and REWARD > 0:
            try:
                await msg.pay(REWARD, f"Escaped the 3D Maze in {game.steps} steps!")
                await msg.say(f"🪙 Paid {REWARD} coins to {msg.sender}!")
            except PureTalkError as e:
                print(f"[Maze3DBot] Could not pay reward: {e}")
    finally:
        game.busy = False


async def handle_shoot(msg):
    game = get_game(msg.room, create=False)
    if not game:
        return await msg.reply("No 3D maze active yet! Type `!maze` to start.")
    if game.dead:
        return await msg.reply("💀 You're dead! Type `!maze new` to respawn.")
    if game.escaped:
        return await msg.reply("Already escaped! Type `!maze new` for another maze.")
    if game.busy:
        return await msg.reply("⏳ Wait a second, rendering previous turn!")

    game.busy = True
    try:
        gif_bytes, hit_enemy, died = game.shoot()
        if died:
            caption = f"💀 {msg.sender} missed and got mauled by a Stalker! — Type `!maze new`!"
        elif hit_enemy:
            caption = f"💥 {msg.sender} blasted a Stalker! (Kills: {game.kills}/{len(game.enemies)})"
        else:
            caption = f"🔫 {msg.sender} fired at empty stone! (Enemies keep moving...)"
        await msg.send_media(gif_bytes, caption=caption, filename="maze.gif")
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

    if sub in ("new", "reset") or game.escaped or game.dead:
        game.reset()
        return await msg.send_media(
            game.current_png(),
            caption=(
                f"👹 Fresh {MAZE_SIZE}×{MAZE_SIZE} Dungeon! {len(game.enemies)} Stalkers are hunting you.\n"
                f"Reach the green Exit Portal & `!shoot` before they reach you! (`!go 2f r`, `!f`, `!l`, `!r`, `!mhelp`)"
            ),
            filename="maze.png",
        )

    await msg.send_media(
        game.current_png(),
        caption=f"🧭 3D Maze (Steps: {game.steps} | Kills: {game.kills}/{len(game.enemies)}) — `!go`, `!shoot`, `!mhelp`",
        filename="maze.png",
    )


@bot.command("shoot")
async def cmd_shoot(msg, args):
    await handle_shoot(msg)


@bot.command("fire")
async def cmd_fire(msg, args):
    await handle_shoot(msg)


@bot.command("pew")
async def cmd_pew(msg, args):
    await handle_shoot(msg)


@bot.command("x")
async def cmd_x(msg, args):
    await handle_shoot(msg)


@bot.command("look")
async def cmd_look(msg, args):
    game = get_game(msg.room, create=False)
    if not game:
        return await msg.reply("No maze active here. Type `!maze` to start!")
    await msg.send_media(
        game.current_png(),
        caption=f"👀 Current view (Steps: {game.steps} | Kills: {game.kills}/{len(game.enemies)})",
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


@bot.command("mhelp")
async def cmd_mhelp(msg, args):
    await msg.reply(
        "👹 **3D Maze Shooter Controls**\n"
        "• `!maze` / `!maze new` — Enter or restart dungeon\n"
        "• `!shoot` / `!fire` / `!pew` / `!x` — Blast a Stalker in your crosshairs!\n"
        "• `!go <moves>` — Chain moves, e.g. `!go 2f r 3f` (stops early if a Stalker closes in)\n"
        "• `!f [n]` / `!b [n]` — Step forward / backward\n"
        "• `!l` / `!r` / `!u` — Turn 90° left / 90° right / 180°\n"
        "• `!sl` / `!sr` / `!look` — Strafe or check static PNG view"
    )


if __name__ == "__main__":
    print(
        f"Starting Maze3DBot ({MAZE_SIZE}x{MAZE_SIZE} Shooter) in rooms: {', '.join(cli_args.rooms)}"
    )
    bot.run()
