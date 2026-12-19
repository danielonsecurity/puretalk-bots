"""
Endless 10-in-1 Visual Puzzle Bot for PureTalk (No coins, no multi-level locks).

Requirements:
  pip install pillow

Usage:
  python examples/puzzles.py
  python examples/puzzles.py --rooms global_sfw_lounge global_nsfw_den

Chat commands:
  !puzzle          Start or show the current puzzle
  !next / !skip    Throw a new random puzzle
  !pick <name>     Jump to a specific puzzle (laser, pipes, lights, dials, wave, wires, keypad, matrix, scale, sokoban)
  !p <input>       Submit a move/answer for the active puzzle (aliases: !pz, !try)
  !phelp           Show controls and puzzle list
"""

import argparse
import asyncio
import functools
import io
import math
import os
import random
import re
import subprocess
from collections import deque
from typing import Optional

from PIL import Image, ImageDraw, ImageFont

from puretalk import Bot


IMG_W, IMG_H = 760, 540
BAR_H = 6


# ---------------------------------------------------------------- CLI Args

parser = argparse.ArgumentParser(description="PureTalk 10-in-1 Visual Puzzle Bot")
parser.add_argument(
    "-r",
    "--rooms",
    nargs="+",
    default=["global_sfw_lounge", "global_nsfw_den"],
    help="Room IDs to join",
)
cli_args = parser.parse_args()


# ---------------------------------------------------------------- Fonts & Drawing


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
    for p in candidates:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def draw_centered(
    draw: ImageDraw.ImageDraw, cx: float, cy: float, text: str, font, fill
) -> None:
    tb = draw.textbbox((0, 0), text, font=font)
    draw.text(
        (cx - (tb[0] + tb[2]) / 2.0, cy - (tb[1] + tb[3]) / 2.0),
        text,
        font=font,
        fill=fill,
    )


def draw_shape(
    draw: ImageDraw.ImageDraw,
    shape: str,
    cx: float,
    cy: float,
    r: float,
    fill: str,
    outline: str = "#09090b",
) -> None:
    if shape == "CIRCLE":
        draw.ellipse(
            [cx - r, cy - r, cx + r, cy + r], fill=fill, outline=outline, width=2
        )
    elif shape == "SQUARE":
        draw.rectangle(
            [cx - r * 0.85, cy - r * 0.85, cx + r * 0.85, cy + r * 0.85],
            fill=fill,
            outline=outline,
            width=2,
        )
    elif shape == "DIAMOND":
        draw.polygon(
            [(cx, cy - r), (cx + r, cy), (cx, cy + r), (cx - r, cy)],
            fill=fill,
            outline=outline,
            width=2,
        )
    elif shape == "TRIANGLE":
        draw.polygon(
            [(cx, cy - r), (cx + r, cy + r * 0.85), (cx - r, cy + r * 0.85)],
            fill=fill,
            outline=outline,
            width=2,
        )
    elif shape == "STAR":
        pts = []
        for k in range(10):
            ang = math.radians(k * 36 - 90)
            rad = r if k % 2 == 0 else r * 0.45
            pts.append((cx + rad * math.cos(ang), cy + rad * math.sin(ang)))
        draw.polygon(pts, fill=fill, outline=outline, width=2)


def encode_png(frame: Image.Image) -> bytes:
    buf = io.BytesIO()
    frame.save(buf, format="PNG")
    return buf.getvalue()


def encode_gif(frames: list[Image.Image]) -> tuple[bytes, str]:
    if len(frames) <= 1:
        return encode_png(frames[0]), "puzzle.png"

    bar_frames = []
    total = len(frames)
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
    p_frames = [quantized[0]] + quantized + [quantized[-1]] * 5
    durations = [180, 180] + [75] * (len(quantized) - 2) + [500] * 6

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
    return buf.getvalue(), "puzzle.gif"


# ---------------------------------------------------------------- 1. Laser Mirrors


class LaserPuzzle:
    key = "laser"
    name = "LASER MIRROR MATRIX"
    hint = "Use `!p B3` (or `!rot B3`) to flip a mirror"

    def __init__(self):
        self.size = 5
        self.grid: list[list[Optional[str]]] = [[None] * 5 for _ in range(5)]
        self.start_row = 0
        self.target_row = 4
        self._generate()

    def _trace(
        self, max_seg: Optional[int] = None
    ) -> tuple[list[tuple[float, float]], bool]:
        dx, dy = 1, 0
        cx, cy = 0, self.start_row
        pts: list[tuple[float, float]] = [(-0.4, self.start_row + 0.5)]
        visited = set()

        for _ in range(30):
            if max_seg is not None and len(pts) - 1 >= max_seg:
                break
            if (cx, cy, dx, dy) in visited:
                break
            visited.add((cx, cy, dx, dy))

            if not (0 <= cx < self.size and 0 <= cy < self.size):
                return pts, (cx == self.size and cy == self.target_row and dx == 1)

            m = self.grid[cy][cx]
            if m in ("/", "\\"):
                pts.append((cx + 0.5, cy + 0.5))
                dx, dy = (-dy, -dx) if m == "/" else (dy, dx)
            else:
                pts.append((cx + 0.5 + dx * 0.5, cy + 0.5 + dy * 0.5))

            cx += dx
            cy += dy
            if cx == self.size and cy == self.target_row and dx == 1:
                pts.append((self.size + 0.4, self.target_row + 0.5))
                return pts, True
            if not (0 <= cx < self.size and 0 <= cy < self.size):
                pts.append((cx + 0.5 - dx * 0.5, cy + 0.5 - dy * 0.5))
                return pts, False
        return pts, False

    def _generate(self) -> None:
        while True:
            self.grid = [[None] * 5 for _ in range(5)]
            self.start_row = random.randint(0, 4)
            c1 = random.randint(1, 3)
            r2 = random.choice([r for r in range(5) if r != self.start_row])
            c2 = random.choice([c for c in range(1, 5) if c != c1])
            self.target_row = r2

            going_down = r2 > self.start_row
            self.grid[self.start_row][c1] = "\\" if going_down else "/"
            going_right = c2 > c1
            self.grid[r2][c1] = (
                ("\\" if going_right else "/")
                if going_down
                else ("/" if going_right else "\\")
            )

            if not going_right:
                r3 = random.choice(
                    [r for r in range(5) if r not in (self.start_row, r2)]
                )
                self.target_row = r3
                down2 = r3 > r2
                self.grid[r2][c2] = "/" if down2 else "\\"
                self.grid[r3][c2] = "\\" if down2 else "/"
                key_mirrors = [(c1, self.start_row), (c1, r2), (c2, r2), (c2, r3)]
            else:
                key_mirrors = [(c1, self.start_row), (c1, r2)]

            if not self._trace()[1]:
                continue

            empties = [
                (x, y) for y in range(5) for x in range(5) if self.grid[y][x] is None
            ]
            random.shuffle(empties)
            for dx, dy in empties[:4]:
                self.grid[dy][dx] = random.choice(["/", "\\"])

            random.shuffle(key_mirrors)
            for mx, my in key_mirrors[:2]:
                self.grid[my][mx] = "/" if self.grid[my][mx] == "\\" else "\\"

            if not self._trace()[1]:
                break

    def render(
        self,
        draw: ImageDraw.ImageDraw,
        x0: int,
        y0: int,
        w: int,
        h: int,
        max_seg: Optional[int] = None,
    ) -> None:
        f_lbl = load_font(17, bold=True)
        cell = 58
        gx0 = x0 + (w - cell * 5) // 2
        gy0 = y0 + (h - cell * 5) // 2 + 10

        for i in range(5):
            draw_centered(
                draw, gx0 + i * cell + cell / 2, gy0 - 18, "ABCDE"[i], f_lbl, "#fde68a"
            )
            draw_centered(
                draw, gx0 - 20, gy0 + i * cell + cell / 2, str(i + 1), f_lbl, "#fde68a"
            )

        for r in range(5):
            for c in range(5):
                cx0, cy0 = gx0 + c * cell, gy0 + r * cell
                draw.rectangle(
                    [cx0, cy0, cx0 + cell, cy0 + cell],
                    fill="#0f172a",
                    outline="#334155",
                    width=2,
                )
                m = self.grid[r][c]
                if m == "/":
                    draw.line(
                        [(cx0 + 10, cy0 + cell - 10), (cx0 + cell - 10, cy0 + 10)],
                        fill="#38bdf8",
                        width=6,
                    )
                elif m == "\\":
                    draw.line(
                        [(cx0 + 10, cy0 + 10), (cx0 + cell - 10, cy0 + cell - 10)],
                        fill="#38bdf8",
                        width=6,
                    )

        ey = gy0 + self.start_row * cell + cell // 2
        draw.rectangle([gx0 - 12, ey - 10, gx0, ey + 10], fill="#ef4444")
        ty = gy0 + self.target_row * cell + cell // 2
        draw.ellipse(
            [gx0 + 5 * cell + 6, ty - 14, gx0 + 5 * cell + 34, ty + 14],
            fill="#16a34a",
            outline="#86efac",
            width=3,
        )

        pts, hit = self._trace(max_seg=max_seg)
        px_pts = [(gx0 + px * cell, gy0 + py * cell) for px, py in pts]
        if len(px_pts) >= 2:
            draw.line(px_pts, fill="#4ade80" if hit else "#ef4444", width=5)
            draw.line(px_pts, fill="#ffffff", width=1)

    def handle(self, cmd: str) -> tuple[bool, bool, str, bool]:
        parts = cmd.strip().upper().split()
        coord = (
            parts[1]
            if len(parts) == 2 and parts[0] in ("ROT", "FLIP", "TURN")
            else (parts[0] if len(parts) == 1 else "")
        )
        if len(coord) == 2 and coord[0] in "ABCDE" and coord[1] in "12345":
            c, r = "ABCDE".index(coord[0]), int(coord[1]) - 1
            if self.grid[r][c] is None:
                return True, False, f"No mirror at {coord}!", False
            self.grid[r][c] = "/" if self.grid[r][c] == "\\" else "\\"
            _, ok = self._trace()
            return (
                True,
                ok,
                (
                    f"Flipped {coord} — LASER LOCKED!"
                    if ok
                    else f"Flipped mirror {coord}."
                ),
                True,
            )
        return False, False, "", False


# ---------------------------------------------------------------- 2. Pipe Circuit


class PipePuzzle:
    key = "pipes"
    name = "PIPE CIRCUIT"
    hint = "Use `!p B2` or `!p A1 B2` to rotate pipes 90°"

    OPPOSITE = {"N": "S", "S": "N", "E": "W", "W": "E"}
    DIRS = {"N": (0, -1), "E": (1, 0), "S": (0, 1), "W": (-1, 0)}
    ROTATE_CW = {"N": "E", "E": "S", "S": "W", "W": "N"}

    def __init__(self):
        self.size = 4
        self.grid: list[list[frozenset[str]]] = []
        self.start_r = 0
        self.end_r = 3
        self._generate()

    def _rotate(self, ports: frozenset[str], times: int = 1) -> frozenset[str]:
        res = ports
        for _ in range(times % 4):
            res = frozenset(self.ROTATE_CW[p] for p in res)
        return res

    def _powered_cells(self) -> tuple[set[tuple[int, int]], bool]:
        powered: set[tuple[int, int]] = set()
        if "W" not in self.grid[self.start_r][0]:
            return powered, False
        q = deque([(0, self.start_r)])
        powered.add((0, self.start_r))
        while q:
            cx, cy = q.popleft()
            for port in self.grid[cy][cx]:
                dx, dy = self.DIRS[port]
                nx, ny = cx + dx, cy + dy
                if (
                    0 <= nx < self.size
                    and 0 <= ny < self.size
                    and (nx, ny) not in powered
                ):
                    if self.OPPOSITE[port] in self.grid[ny][nx]:
                        powered.add((nx, ny))
                        q.append((nx, ny))
        solved = (self.size - 1, self.end_r) in powered and (
            "E" in self.grid[self.end_r][self.size - 1]
        )
        return powered, solved

    def _generate(self) -> None:
        while True:
            self.start_r = random.randint(0, 3)
            self.end_r = random.randint(0, 3)

            path = [(0, self.start_r)]
            visited = {(0, self.start_r)}

            def dfs(cx: int, cy: int) -> bool:
                if (cx, cy) == (3, self.end_r):
                    return len(path) >= 5
                moves = list(self.DIRS.items())
                random.shuffle(moves)
                for _, (dx, dy) in moves:
                    nx, ny = cx + dx, cy + dy
                    if 0 <= nx < 4 and 0 <= ny < 4 and (nx, ny) not in visited:
                        visited.add((nx, ny))
                        path.append((nx, ny))
                        if dfs(nx, ny):
                            return True
                        path.pop()
                        visited.remove((nx, ny))
                return False

            if not dfs(0, self.start_r):
                continue

            grid: list[list[Optional[frozenset[str]]]] = [[None] * 4 for _ in range(4)]
            for i, (cx, cy) in enumerate(path):
                ports = set()
                if i == 0:
                    ports.add("W")
                else:
                    px, py = path[i - 1]
                    for name, (dx, dy) in self.DIRS.items():
                        if (cx + dx, cy + dy) == (px, py):
                            ports.add(name)
                if i == len(path) - 1:
                    ports.add("E")
                else:
                    nx, ny = path[i + 1]
                    for name, (dx, dy) in self.DIRS.items():
                        if (cx + dx, cy + dy) == (nx, ny):
                            ports.add(name)
                grid[cy][cx] = frozenset(ports)

            decoy_shapes = [
                frozenset({"N", "S"}),
                frozenset({"E", "W"}),
                frozenset({"N", "E"}),
                frozenset({"E", "S"}),
                frozenset({"S", "W"}),
                frozenset({"W", "N"}),
                frozenset({"N", "E", "W"}),
            ]
            for r in range(4):
                for c in range(4):
                    if grid[r][c] is None:
                        grid[r][c] = random.choice(decoy_shapes)

            self.grid = [[cell for cell in row if cell is not None] for row in grid]

            scramble_pool = path[:]
            random.shuffle(scramble_pool)
            for cx, cy in scramble_pool[:5]:
                self.grid[cy][cx] = self._rotate(
                    self.grid[cy][cx], random.randint(1, 3)
                )

            if not self._powered_cells()[1]:
                break

    def render(
        self, draw: ImageDraw.ImageDraw, x0: int, y0: int, w: int, h: int
    ) -> None:
        f_lbl = load_font(17, bold=True)
        cell = 74
        gx0 = x0 + (w - cell * 4) // 2
        gy0 = y0 + (h - cell * 4) // 2 + 8

        for i in range(4):
            draw_centered(
                draw, gx0 + i * cell + cell / 2, gy0 - 18, "ABCD"[i], f_lbl, "#fde68a"
            )
            draw_centered(
                draw, gx0 - 22, gy0 + i * cell + cell / 2, str(i + 1), f_lbl, "#fde68a"
            )

        powered, solved = self._powered_cells()

        py_in = gy0 + self.start_r * cell + cell // 2
        draw.rectangle([gx0 - 12, py_in - 12, gx0, py_in + 12], fill="#38bdf8")
        py_out = gy0 + self.end_r * cell + cell // 2
        bulb_col = "#facc15" if solved else "#334155"
        draw.ellipse(
            [gx0 + 4 * cell + 8, py_out - 16, gx0 + 4 * cell + 40, py_out + 16],
            fill=bulb_col,
            outline="#fef08a" if solved else "#64748b",
            width=3,
        )

        for r in range(4):
            for c in range(4):
                cx0, cy0 = gx0 + c * cell, gy0 + r * cell
                mx, my = cx0 + cell // 2, cy0 + cell // 2
                is_on = (c, r) in powered
                bg = "#0c4a6e" if is_on else "#0f172a"
                pcol = "#38bdf8" if is_on else "#64748b"
                draw.rectangle(
                    [cx0, cy0, cx0 + cell, cy0 + cell],
                    fill=bg,
                    outline="#334155",
                    width=2,
                )

                for p in self.grid[r][c]:
                    dx, dy = self.DIRS[p]
                    draw.line(
                        [(mx, my), (mx + dx * (cell // 2), my + dy * (cell // 2))],
                        fill=pcol,
                        width=14,
                    )
                    if is_on:
                        draw.line(
                            [(mx, my), (mx + dx * (cell // 2), my + dy * (cell // 2))],
                            fill="#bae6fd",
                            width=4,
                        )
                draw.ellipse([mx - 7, my - 7, mx + 7, my + 7], fill=pcol)

    def handle(self, cmd: str) -> tuple[bool, bool, str, bool]:
        tokens = cmd.strip().upper().split()
        if tokens and tokens[0] in ("ROT", "TURN", "SPIN"):
            tokens = tokens[1:]
        coords = [
            t for t in tokens if len(t) == 2 and t[0] in "ABCD" and t[1] in "1234"
        ]
        if not coords or len(coords) != len(tokens):
            return False, False, "", False
        for coord in coords:
            c, r = "ABCD".index(coord[0]), int(coord[1]) - 1
            self.grid[r][c] = self._rotate(self.grid[r][c], 1)
        _, solved = self._powered_cells()
        msg = (
            "CIRCUIT COMPLETE — POWER RESTORED!"
            if solved
            else f"Rotated {', '.join(coords)}."
        )
        return True, solved, msg, False


# ---------------------------------------------------------------- 3. Lights Out


class LightsOutPuzzle:
    key = "lights"
    name = "LIGHTS OUT (4x4)"
    hint = "Use `!p B2` or `!p A1 C3` — tapping flips + neighbors. Light all 16!"

    def __init__(self):
        self.size = 4
        self.grid = [[True] * 4 for _ in range(4)]
        while all(all(row) for row in self.grid):
            self.grid = [[True] * 4 for _ in range(4)]
            picks = random.sample(
                [(c, r) for r in range(4) for c in range(4)], random.randint(3, 5)
            )
            for c, r in picks:
                self._tap(c, r)

    def _tap(self, c: int, r: int) -> None:
        for dx, dy in ((0, 0), (0, -1), (1, 0), (0, 1), (-1, 0)):
            nc, nr = c + dx, r + dy
            if 0 <= nc < self.size and 0 <= nr < self.size:
                self.grid[nr][nc] = not self.grid[nr][nc]

    def render(
        self, draw: ImageDraw.ImageDraw, x0: int, y0: int, w: int, h: int
    ) -> None:
        f_lbl = load_font(17, bold=True)
        cell = 72
        gx0 = x0 + (w - cell * 4) // 2
        gy0 = y0 + (h - cell * 4) // 2 + 8

        for i in range(4):
            draw_centered(
                draw, gx0 + i * cell + cell / 2, gy0 - 18, "ABCD"[i], f_lbl, "#fde68a"
            )
            draw_centered(
                draw, gx0 - 22, gy0 + i * cell + cell / 2, str(i + 1), f_lbl, "#fde68a"
            )

        for r in range(4):
            for c in range(4):
                cx0, cy0 = gx0 + c * cell + 3, gy0 + r * cell + 3
                lit = self.grid[r][c]
                fill = "#22c55e" if lit else "#1e293b"
                out = "#86efac" if lit else "#475569"
                draw.rounded_rectangle(
                    [cx0, cy0, cx0 + cell - 6, cy0 + cell - 6],
                    radius=10,
                    fill=fill,
                    outline=out,
                    width=3,
                )

    def handle(self, cmd: str) -> tuple[bool, bool, str, bool]:
        tokens = cmd.strip().upper().split()
        if tokens and tokens[0] in ("TAP", "FLIP", "PRESS"):
            tokens = tokens[1:]
        coords = [
            t for t in tokens if len(t) == 2 and t[0] in "ABCD" and t[1] in "1234"
        ]
        if not coords or len(coords) != len(tokens):
            return False, False, "", False
        for coord in coords:
            self._tap("ABCD".index(coord[0]), int(coord[1]) - 1)
        solved = all(all(row) for row in self.grid)
        return (
            True,
            solved,
            ("ALL 16 LIGHTS ON!" if solved else f"Tapped {', '.join(coords)}."),
            False,
        )


# ---------------------------------------------------------------- 4. Coupled Dials


class GearDialsPuzzle:
    key = "dials"
    name = "COUPLED GEAR DIALS"
    hint = "Use `!p A` or `!p B 2` — align all 4 dials to 1!"

    def __init__(self):
        self.dials = [1, 1, 1, 1]
        partners = [1, 2, 3, 0] if random.random() < 0.5 else [2, 3, 0, 1]
        self.links = [[i, partners[i]] for i in range(4)]
        while self.dials == [1, 1, 1, 1]:
            self.dials = [1, 1, 1, 1]
            for _ in range(random.randint(4, 7)):
                self._apply_turn(random.randint(0, 3))

    def _apply_turn(self, idx: int) -> None:
        for t in self.links[idx]:
            self.dials[t] = (self.dials[t] % 4) + 1

    def render(
        self, draw: ImageDraw.ImageDraw, x0: int, y0: int, w: int, h: int
    ) -> None:
        f_title = load_font(18, bold=True)
        f_num = load_font(28, bold=True)
        f_sub = load_font(15, bold=True)
        draw_centered(
            draw, x0 + w / 2, y0 + 22, "ALIGN ALL 4 DIALS TO [ 1 ]", f_title, "#fde68a"
        )

        names = "ABCD"
        spacing = 155
        start_x = x0 + (w - spacing * 3) // 2
        cy = y0 + h // 2 - 10
        rad = 52
        for i in range(4):
            cx = start_x + i * spacing
            val = self.dials[i]
            aligned = val == 1
            draw.ellipse(
                [cx - rad, cy - rad, cx + rad, cy + rad],
                fill="#052e16" if aligned else "#0f172a",
                outline="#22c55e" if aligned else "#38bdf8",
                width=4,
            )
            ang = math.radians((val - 1) * 90 - 90)
            draw.ellipse(
                [
                    cx + (rad - 12) * math.cos(ang) - 6,
                    cy + (rad - 12) * math.sin(ang) - 6,
                    cx + (rad - 12) * math.cos(ang) + 6,
                    cy + (rad - 12) * math.sin(ang) + 6,
                ],
                fill="#facc15",
            )
            draw_centered(draw, cx, cy, str(val), f_num, "#ffffff")
            draw_centered(
                draw, cx, cy + rad + 24, f"Dial {names[i]}", f_title, "#e4e4e7"
            )
            draw_centered(
                draw,
                cx,
                cy + rad + 48,
                f"({'+'.join(names[j] for j in self.links[i])})",
                f_sub,
                "#94a3b8",
            )

    def handle(self, cmd: str) -> tuple[bool, bool, str, bool]:
        parts = cmd.strip().upper().split()
        if parts[0] in ("TURN", "DIAL", "GEAR") and len(parts) >= 2:
            parts = parts[1:]
        if not parts or parts[0] not in ("A", "B", "C", "D"):
            return False, False, "", False
        idx = "ABCD".index(parts[0])
        times = (
            max(1, min(3, int(parts[1])))
            if len(parts) >= 2 and parts[1].isdigit()
            else 1
        )
        for _ in range(times):
            self._apply_turn(idx)
        solved = self.dials == [1, 1, 1, 1]
        return (
            True,
            solved,
            ("ALL DIALS ALIGNED!" if solved else f"Turned Dial {parts[0]}."),
            False,
        )


# ---------------------------------------------------------------- 5. Oscilloscope Wave


class WavePuzzle:
    key = "wave"
    name = "OSCILLOSCOPE WAVE SYNC"
    hint = "Use `!p wave 2 3 1` (or `!freq 2`, `!amp 3`, `!phase 1`)"

    def __init__(self):
        self.t_freq = random.randint(1, 4)
        self.t_amp = random.randint(1, 3)
        self.t_phase = random.randint(0, 3)
        while True:
            self.freq = random.randint(1, 4)
            self.amp = random.randint(1, 3)
            self.phase = random.randint(0, 3)
            if (self.freq, self.amp, self.phase) != (
                self.t_freq,
                self.t_amp,
                self.t_phase,
            ):
                break

    def render(
        self, draw: ImageDraw.ImageDraw, x0: int, y0: int, w: int, h: int
    ) -> None:
        f_lbl = load_font(16, bold=True)
        pad = 36
        sx0, sy0 = x0 + pad, y0 + 20
        sw, sh = w - pad * 2, h - 76
        mid_y = sy0 + sh / 2

        draw.rectangle(
            [sx0, sy0, sx0 + sw, sy0 + sh], fill="#020617", outline="#334155", width=2
        )
        for gx in range(1, 8):
            draw.line(
                [(sx0 + gx * sw / 8, sy0), (sx0 + gx * sw / 8, sy0 + sh)],
                fill="#0f172a",
                width=1,
            )
        draw.line([(sx0, mid_y), (sx0 + sw, mid_y)], fill="#1e293b", width=2)

        def pts(fr: int, am: int, ph: int):
            return [
                (
                    sx0 + i,
                    mid_y
                    - (am / 3.2)
                    * (sh / 2 - 12)
                    * math.sin(fr * (i / sw) * 2.0 * math.pi + ph * (math.pi / 2)),
                )
                for i in range(0, sw + 1, 4)
            ]

        t_pts = pts(self.t_freq, self.t_amp, self.t_phase)
        for i in range(0, len(t_pts) - 1, 2):
            draw.line([t_pts[i], t_pts[i + 1]], fill="#ef4444", width=4)
        draw.line(pts(self.freq, self.amp, self.phase), fill="#22c55e", width=4)
        draw_centered(
            draw,
            x0 + w / 2,
            y0 + h - 22,
            f"YOUR WAVE: freq={self.freq}  amp={self.amp}  phase={self.phase}  (Match dashed red)",
            f_lbl,
            "#86efac",
        )

    def handle(self, cmd: str) -> tuple[bool, bool, str, bool]:
        parts = cmd.strip().lower().split()
        try:
            if parts[0] in ("wave", "sync", "w") and len(parts) == 4:
                self.freq, self.amp, self.phase = (
                    max(1, min(4, int(parts[1]))),
                    max(1, min(3, int(parts[2]))),
                    int(parts[3]) % 4,
                )
            elif parts[0] in ("freq", "f") and len(parts) == 2:
                self.freq = max(1, min(4, int(parts[1])))
            elif parts[0] in ("amp", "a") and len(parts) == 2:
                self.amp = max(1, min(3, int(parts[1])))
            elif parts[0] in ("phase", "p") and len(parts) == 2:
                self.phase = int(parts[1]) % 4
            else:
                return False, False, "", False
        except ValueError:
            return True, False, "Use numbers! e.g. `!p wave 2 3 1` or `!freq 3`", False

        solved = (self.freq, self.amp, self.phase) == (
            self.t_freq,
            self.t_amp,
            self.t_phase,
        )
        return (
            True,
            solved,
            (
                "SIGNAL SYNCED!"
                if solved
                else f"Tuned: freq={self.freq}, amp={self.amp}, phase={self.phase}."
            ),
            False,
        )


# ---------------------------------------------------------------- 6. Logic Wires


class WiresPuzzle:
    key = "wires"
    name = "LOGIC WIRE PANEL"
    hint = "Use `!p 2` or `!p blue` (or `!cut blue`)"

    COLORS = [
        ("RED", "#ef4444"),
        ("BLUE", "#3b82f6"),
        ("GREEN", "#22c55e"),
        ("YELLOW", "#eab308"),
        ("PURPLE", "#a855f7"),
    ]
    SHAPES = ["STAR", "TRIANGLE", "CIRCLE", "DIAMOND"]

    def __init__(self):
        colors = random.sample(self.COLORS, 5)
        self.wires = [
            {
                "color": colors[i][0],
                "hex": colors[i][1],
                "shape": random.choice(self.SHAPES),
                "led": random.choice([True, False]),
            }
            for i in range(5)
        ]

        leds_on = sum(1 for w in self.wires if w["led"])
        stars = [i for i, w in enumerate(self.wires) if w["shape"] == "STAR"]
        blue_idx = next(i for i, w in enumerate(self.wires) if w["color"] == "BLUE")
        red_idx = next(i for i, w in enumerate(self.wires) if w["color"] == "RED")
        green_idx = next(i for i, w in enumerate(self.wires) if w["color"] == "GREEN")
        yellow_idx = next(i for i, w in enumerate(self.wires) if w["color"] == "YELLOW")

        self.rules = [
            "1. If 3+ LEDs are GREEN (ON), cut BLUE.",
            "2. Else if 2+ STARS exist, cut the 2nd STAR.",
            "3. Else if RED's LED is ON, cut the wire ABOVE YELLOW (or #5 if YELLOW is #1).",
            "4. Otherwise, cut GREEN.",
        ]
        if leds_on >= 3:
            self.correct_idx = blue_idx
        elif len(stars) >= 2:
            self.correct_idx = stars[1]
        elif self.wires[red_idx]["led"]:
            self.correct_idx = (yellow_idx - 1) if yellow_idx > 0 else 4
        else:
            self.correct_idx = green_idx

    def render(
        self, draw: ImageDraw.ImageDraw, x0: int, y0: int, w: int, h: int
    ) -> None:
        f_num = load_font(17, bold=True)
        f_rule = load_font(14, bold=True)
        wx0, wx1 = x0 + 28, x0 + 310
        start_y, gap = y0 + 44, 52

        for i, wire in enumerate(self.wires):
            cy = start_y + i * gap
            draw_centered(draw, wx0 - 12, cy, str(i + 1), f_num, "#e4e4e7")
            draw.ellipse(
                [wx0 + 6, cy - 10, wx0 + 26, cy + 10],
                fill="#22c55e" if wire["led"] else "#3f3f46",
                outline="#09090b",
                width=2,
            )
            draw.line([(wx0 + 32, cy), (wx1 - 36, cy)], fill=wire["hex"], width=12)
            draw_shape(
                draw,
                wire["shape"],
                wx1 - 14,
                cy,
                13,
                "#facc15" if wire["shape"] == "STAR" else "#f8fafc",
            )

        nx0, ny0, nx1, ny1 = x0 + 335, y0 + 24, x0 + w - 20, y0 + h - 24
        draw.rounded_rectangle(
            [nx0, ny0, nx1, ny1], radius=10, fill="#fef3c7", outline="#d97706", width=3
        )
        draw.text(
            (nx0 + 14, ny0 + 12),
            "MANUAL (LED=ON is bright green):",
            font=f_rule,
            fill="#92400e",
        )
        y_txt = ny0 + 44
        for rule in self.rules:
            line = ""
            for wd in rule.split():
                if len(line) + len(wd) + 1 > 40:
                    draw.text((nx0 + 14, y_txt), line, font=f_rule, fill="#1c1917")
                    y_txt += 22
                    line = "   " + wd
                else:
                    line = (line + " " + wd).strip()
            if line:
                draw.text((nx0 + 14, y_txt), line, font=f_rule, fill="#1c1917")
                y_txt += 28

    def handle(self, cmd: str) -> tuple[bool, bool, str, bool]:
        parts = cmd.strip().upper().split()
        target = (
            parts[1]
            if len(parts) == 2 and parts[0] in ("CUT", "SNIP")
            else (parts[0] if len(parts) == 1 else "")
        )
        idx = (
            int(target) - 1
            if target.isdigit() and 1 <= int(target) <= 5
            else next(
                (i for i, w in enumerate(self.wires) if target == w["color"]), None
            )
        )
        if idx is None:
            return False, False, "", False
        if idx == self.correct_idx:
            return (
                True,
                True,
                f"Cut #{idx + 1} ({self.wires[idx]['color']}) — CORRECT WIRE!",
                False,
            )
        return (
            True,
            False,
            f"Wrong wire #{idx + 1} ({self.wires[idx]['color']})! Re-read the note.",
            False,
        )


# ---------------------------------------------------------------- 7. Mastermind Keypad


class KeypadPuzzle:
    key = "keypad"
    name = "MASTERMIND KEYPAD (1-6)"
    hint = "Use `!p 1425` (4 unique digits 1-6)"

    def __init__(self):
        self.secret = "".join(random.sample("123456", 4))
        self.history: list[tuple[str, int, int]] = []

    def render(
        self, draw: ImageDraw.ImageDraw, x0: int, y0: int, w: int, h: int
    ) -> None:
        f_title = load_font(17, bold=True)
        f_row = load_font(22, bold=True)
        f_leg = load_font(14, bold=True)

        draw_centered(
            draw, x0 + w / 2, y0 + 20, "CRACK 4 UNIQUE DIGITS (1-6)", f_title, "#fde68a"
        )

        # Draw crisp color-dot legend (no emoji font required!)
        ly = y0 + h - 22
        draw.ellipse([x0 + 135, ly - 8, x0 + 151, ly + 8], fill="#22c55e")
        draw.text((x0 + 158, ly - 8), "= Exact spot", font=f_leg, fill="#86efac")
        draw.ellipse([x0 + 295, ly - 8, x0 + 311, ly + 8], fill="#eab308")
        draw.text((x0 + 318, ly - 8), "= Wrong spot", font=f_leg, fill="#fde047")
        draw.ellipse([x0 + 465, ly - 8, x0 + 481, ly + 8], fill="#334155")
        draw.text((x0 + 488, ly - 8), "= Not in code", font=f_leg, fill="#94a3b8")

        if not self.history:
            draw_centered(
                draw,
                x0 + w / 2,
                y0 + h / 2 - 10,
                "Type `!p 1234` to try your first code",
                f_title,
                "#94a3b8",
            )
            return
        ry = y0 + 48
        for g, bulls, cows in self.history[-5:]:
            bx = x0 + 140
            for ch in g:
                draw.rounded_rectangle(
                    [bx, ry, bx + 42, ry + 38],
                    radius=6,
                    fill="#1e293b",
                    outline="#475569",
                    width=2,
                )
                draw_centered(draw, bx + 21, ry + 19, ch, f_row, "#ffffff")
                bx += 50
            px = bx + 24
            for _ in range(bulls):
                draw.ellipse([px, ry + 9, px + 20, ry + 29], fill="#22c55e")
                px += 26
            for _ in range(cows):
                draw.ellipse([px, ry + 9, px + 20, ry + 29], fill="#eab308")
                px += 26
            for _ in range(4 - bulls - cows):
                draw.ellipse([px, ry + 9, px + 20, ry + 29], fill="#334155")
                px += 26
            ry += 46

    def handle(self, cmd: str) -> tuple[bool, bool, str, bool]:
        parts = cmd.strip().lower().split()
        guess = (
            parts[1]
            if len(parts) == 2 and parts[0] in ("code", "pin", "try")
            else (parts[0] if len(parts) == 1 else "")
        )
        if not (
            len(guess) == 4 and guess.isdigit() and all(c in "123456" for c in guess)
        ):
            return False, False, "", False
        if len(set(guess)) != 4:
            return True, False, "Use 4 UNIQUE digits (1-6, no repeats)!", False
        bulls = sum(1 for a, b in zip(guess, self.secret) if a == b)
        cows = sum(1 for c in guess if c in self.secret) - bulls
        self.history.append((guess, bulls, cows))
        solved = bulls == 4
        return (
            True,
            solved,
            (
                f"CODE {guess} CRACKED!"
                if solved
                else f"{guess}: {bulls} exact, {cows} misplaced."
            ),
            False,
        )


# ---------------------------------------------------------------- 8. Visual Pattern Matrix


class MatrixPuzzle:
    key = "matrix"
    name = "PATTERN MATRIX (3x3)"
    hint = "Use `!p A`, `!p B`, `!p C`, or `!p D` to fill `[ ? ]`"

    SHAPES = ["CIRCLE", "SQUARE", "TRIANGLE", "DIAMOND"]
    COLORS = [
        ("RED", "#ef4444"),
        ("BLUE", "#3b82f6"),
        ("GREEN", "#22c55e"),
        ("YELLOW", "#eab308"),
    ]

    def __init__(self):
        shapes = random.sample(self.SHAPES, 3)
        colors = random.sample(self.COLORS, 3)
        counts = [1, 2, 3]
        random.shuffle(counts)

        s_mode = random.choice(["row_cycle", "col_const", "diag"])
        c_mode = random.choice(["col_cycle", "row_const", "diag"])
        n_mode = random.choice(["row_inc", "col_inc", "diag"])

        def pick_attr(mode: str, r: int, c: int, pool):
            if mode == "row_const":
                return pool[r]
            if mode == "col_const":
                return pool[c]
            if mode in ("row_cycle", "row_inc"):
                return pool[(r + c) % 3] if mode == "row_cycle" else pool[c]
            if mode in ("col_cycle", "col_inc"):
                return pool[(r + 2 * c) % 3] if mode == "col_cycle" else pool[r]
            return pool[(r - c) % 3]

        self.grid = [
            [
                (
                    pick_attr(s_mode, r, c, shapes),
                    pick_attr(c_mode, r, c, colors)[1],
                    pick_attr(n_mode, r, c, counts),
                )
                for c in range(3)
            ]
            for r in range(3)
        ]
        answer = self.grid[2][2]

        distractors = set()
        while len(distractors) < 3:
            cand = (
                random.choice(shapes),
                random.choice(colors)[1],
                random.choice(counts),
            )
            if cand != answer:
                distractors.add(cand)

        self.options = [answer] + list(distractors)
        random.shuffle(self.options)
        self.correct_letter = "ABCD"[self.options.index(answer)]

    def _draw_tile(
        self,
        draw: ImageDraw.ImageDraw,
        cx: float,
        cy: float,
        size: int,
        item: tuple[str, str, int],
    ) -> None:
        shape, color, count = item
        draw_shape(draw, shape, cx, cy, size * 0.38, color, outline="#0f172a")
        offsets = {1: [(0, 0)], 2: [(-7, 0), (7, 0)], 3: [(-8, 5), (8, 5), (0, -7)]}[
            count
        ]
        for ox, oy in offsets:
            draw.ellipse(
                [cx + ox - 3.5, cy + oy - 3.5, cx + ox + 3.5, cy + oy + 3.5],
                fill="#ffffff",
                outline="#09090b",
                width=1,
            )

    def render(
        self, draw: ImageDraw.ImageDraw, x0: int, y0: int, w: int, h: int
    ) -> None:
        f_lbl = load_font(18, bold=True)
        f_q = load_font(30, bold=True)
        cell = 78
        gx0 = x0 + 60
        gy0 = y0 + (h - cell * 3) // 2

        for r in range(3):
            for c in range(3):
                cx0, cy0 = gx0 + c * cell, gy0 + r * cell
                draw.rectangle(
                    [cx0 + 2, cy0 + 2, cx0 + cell - 2, cy0 + cell - 2],
                    fill="#1e293b",
                    outline="#475569",
                    width=2,
                )
                if r == 2 and c == 2:
                    draw_centered(
                        draw, cx0 + cell / 2, cy0 + cell / 2, "?", f_q, "#facc15"
                    )
                else:
                    self._draw_tile(
                        draw, cx0 + cell / 2, cy0 + cell / 2, cell, self.grid[r][c]
                    )

        ox0 = gx0 + cell * 3 + 65
        draw.text((ox0, gy0), "PICK MISSING TILE:", font=f_lbl, fill="#fde68a")
        for i, opt in enumerate(self.options):
            col_i, row_i = i % 2, i // 2
            bx = ox0 + col_i * 125
            by = gy0 + 42 + row_i * 105
            draw.rounded_rectangle(
                [bx, by, bx + 100, by + 88],
                radius=10,
                fill="#0f172a",
                outline="#38bdf8",
                width=2,
            )
            self._draw_tile(draw, bx + 50, by + 38, 72, opt)
            draw_centered(draw, bx + 50, by + 76, "ABCD"[i], f_lbl, "#fde68a")

    def handle(self, cmd: str) -> tuple[bool, bool, str, bool]:
        parts = cmd.strip().upper().split()
        pick = (
            parts[1]
            if len(parts) == 2 and parts[0] in ("PICK", "ANS")
            else (parts[0] if len(parts) == 1 else "")
        )
        if pick not in ("A", "B", "C", "D"):
            return False, False, "", False
        solved = pick == self.correct_letter
        return (
            True,
            solved,
            (
                f"Choice {pick} — PATTERN SOLVED!"
                if solved
                else f"Not {pick}! Check shape, color & dot count."
            ),
            False,
        )


# ---------------------------------------------------------------- 9. Balance Scales


class ScalePuzzle:
    key = "scale"
    name = "BALANCE SCALES"
    hint = "Use `!p 14` or `!ans 14` (find the missing weight)"

    def __init__(self):
        shapes = random.sample(["SQUARE", "CIRCLE", "TRIANGLE", "DIAMOND"], 3)
        colors = random.sample(["#ef4444", "#3b82f6", "#22c55e", "#facc15"], 3)
        weights = random.sample(range(2, 10), 3)
        self.items = [
            {"shape": shapes[i], "color": colors[i], "w": weights[i]} for i in range(3)
        ]
        a, b, c = self.items
        self.clues = [
            ([a, a], a["w"] * 2),
            ([a, b], a["w"] + b["w"]),
            ([b, c, c], b["w"] + c["w"] * 2),
        ]
        self.question = [a, b, c]
        self.answer = a["w"] + b["w"] + c["w"]

    def _draw_scale(
        self,
        draw: ImageDraw.ImageDraw,
        cx: float,
        cy: float,
        left_items: list[dict],
        right_label: str,
        highlight: bool = False,
    ) -> None:
        f_w = load_font(20, bold=True)
        beam_w = 240
        draw.polygon(
            [(cx, cy + 8), (cx - 14, cy + 32), (cx + 14, cy + 32)], fill="#94a3b8"
        )
        draw.line(
            [(cx - beam_w / 2, cy + 8), (cx + beam_w / 2, cy + 8)],
            fill="#e2e8f0",
            width=4,
        )

        lx = cx - beam_w / 2 + 40
        draw.line([(lx - 45, cy + 4), (lx + 45, cy + 4)], fill="#cbd5e1", width=3)
        n = len(left_items)
        start_x = lx - (n - 1) * 18
        for i, it in enumerate(left_items):
            draw_shape(draw, it["shape"], start_x + i * 36, cy - 16, 15, it["color"])

        rx = cx + beam_w / 2 - 40
        draw.line([(rx - 36, cy + 4), (rx + 36, cy + 4)], fill="#cbd5e1", width=3)
        draw.rounded_rectangle(
            [rx - 28, cy - 32, rx + 28, cy],
            radius=6,
            fill="#052e16" if highlight else "#1e293b",
            outline="#facc15" if highlight else "#475569",
            width=2,
        )
        draw_centered(
            draw, rx, cy - 16, right_label, f_w, "#facc15" if highlight else "#ffffff"
        )

    def render(
        self, draw: ImageDraw.ImageDraw, x0: int, y0: int, w: int, h: int
    ) -> None:
        positions = [
            (x0 + 185, y0 + 82),
            (x0 + w - 185, y0 + 82),
            (x0 + 185, y0 + 230),
            (x0 + w - 185, y0 + 230),
        ]
        for i, (items, total) in enumerate(self.clues):
            self._draw_scale(draw, positions[i][0], positions[i][1], items, f"{total}")
        self._draw_scale(
            draw, positions[3][0], positions[3][1], self.question, "?", highlight=True
        )

    def handle(self, cmd: str) -> tuple[bool, bool, str, bool]:
        parts = cmd.strip().lower().split()
        val_str = (
            parts[1]
            if len(parts) == 2 and parts[0] in ("ans", "weight", "w")
            else (parts[0] if len(parts) == 1 else "")
        )
        if not val_str.isdigit():
            return False, False, "", False
        guess = int(val_str)
        solved = guess == self.answer
        return (
            True,
            solved,
            (
                f"{guess} — PERFECTLY BALANCED!"
                if solved
                else f"{guess} doesn't balance the scale!"
            ),
            False,
        )


# ---------------------------------------------------------------- 10. Mini Sokoban


class SokobanPuzzle:
    key = "sokoban"
    name = "MINI SOKOBAN"
    hint = "Use `!p 2r u l` (`u/d/l/r`) — push crates onto green pads!"

    def __init__(self):
        self.size = 7
        self.walls: set[tuple[int, int]] = set()
        self.goals: set[tuple[int, int]] = set()
        self.crates: set[tuple[int, int]] = set()
        self.px, self.py = 1, 1
        self._last_frames: list[tuple[int, int, set[tuple[int, int]]]] = []
        self._generate()

    def _generate(self) -> None:
        while True:
            self.walls = {
                (x, y) for x in range(7) for y in range(7) if x in (0, 6) or y in (0, 6)
            }
            interior = [(x, y) for x in range(1, 6) for y in range(1, 6)]
            self.walls.update(random.sample(interior, random.randint(3, 4)))
            open_cells = [p for p in interior if p not in self.walls]
            if len(open_cells) < 12:
                continue

            goal_list = random.sample(open_cells, 2)
            self.goals = set(goal_list)
            self.crates = set(goal_list)

            p_cands = [
                (goal_list[0][0] + dx, goal_list[0][1] + dy)
                for dx, dy in ((0, -1), (1, 0), (0, 1), (-1, 0))
                if (goal_list[0][0] + dx, goal_list[0][1] + dy) not in self.walls
                and (goal_list[0][0] + dx, goal_list[0][1] + dy) not in self.crates
            ]
            if not p_cands:
                continue
            self.px, self.py = random.choice(p_cands)

            for _ in range(35):
                dirs = [(0, -1), (1, 0), (0, 1), (-1, 0)]
                random.shuffle(dirs)
                moved = False
                for dx, dy in dirs:
                    cx, cy = self.px - dx, self.py - dy
                    nx, ny = self.px + dx, self.py + dy
                    if (
                        (cx, cy) in self.crates
                        and (nx, ny) not in self.walls
                        and (nx, ny) not in self.crates
                        and random.random() < 0.7
                    ):
                        self.crates.remove((cx, cy))
                        self.crates.add((self.px, self.py))
                        self.px, self.py = nx, ny
                        moved = True
                        break
                    elif (nx, ny) not in self.walls and (nx, ny) not in self.crates:
                        self.px, self.py = nx, ny
                        moved = True
                        break
                if not moved:
                    break

            if self.crates != self.goals:
                break

    def render(
        self, draw: ImageDraw.ImageDraw, x0: int, y0: int, w: int, h: int
    ) -> None:
        cell = 46
        gx0 = x0 + (w - cell * self.size) // 2
        gy0 = y0 + (h - cell * self.size) // 2

        for y in range(self.size):
            for x in range(self.size):
                cx0, cy0 = gx0 + x * cell, gy0 + y * cell
                if (x, y) in self.walls:
                    draw.rectangle(
                        [cx0, cy0, cx0 + cell, cy0 + cell],
                        fill="#334155",
                        outline="#1e293b",
                        width=2,
                    )
                else:
                    draw.rectangle(
                        [cx0, cy0, cx0 + cell, cy0 + cell],
                        fill="#0f172a",
                        outline="#1e293b",
                        width=1,
                    )
                    if (x, y) in self.goals:
                        draw.ellipse(
                            [cx0 + 10, cy0 + 10, cx0 + cell - 10, cy0 + cell - 10],
                            fill="#052e16",
                            outline="#22c55e",
                            width=3,
                        )

                if (x, y) in self.crates:
                    on_goal = (x, y) in self.goals
                    fill = "#22c55e" if on_goal else "#d97706"
                    out = "#86efac" if on_goal else "#fde68a"
                    draw.rounded_rectangle(
                        [cx0 + 5, cy0 + 5, cx0 + cell - 5, cy0 + cell - 5],
                        radius=6,
                        fill=fill,
                        outline=out,
                        width=3,
                    )
                    draw.line(
                        [(cx0 + 9, cy0 + 9), (cx0 + cell - 9, cy0 + cell - 9)],
                        fill=out,
                        width=2,
                    )
                    draw.line(
                        [(cx0 + cell - 9, cy0 + 9), (cx0 + 9, cy0 + cell - 9)],
                        fill=out,
                        width=2,
                    )

                if (x, y) == (self.px, self.py):
                    draw.ellipse(
                        [cx0 + 8, cy0 + 8, cx0 + cell - 8, cy0 + cell - 8],
                        fill="#38bdf8",
                        outline="#ffffff",
                        width=3,
                    )

    def handle(self, cmd: str) -> tuple[bool, bool, str, bool]:
        ALIASES = {
            "u": (0, -1),
            "up": (0, -1),
            "d": (0, 1),
            "down": (0, 1),
            "l": (-1, 0),
            "left": (-1, 0),
            "r": (1, 0),
            "right": (1, 0),
        }
        steps: list[tuple[int, int]] = []
        for raw in cmd.strip().lower().split():
            m = re.fullmatch(r"(\d+)?([a-z]+)(\d+)?", raw)
            if not m:
                return False, False, "", False
            pre, name, suf = m.groups()
            if (pre and suf) or name not in ALIASES:
                return False, False, "", False
            n = max(1, min(int(pre or suf or 1), 10))
            steps.extend([ALIASES[name]] * n)

        if not steps:
            return False, False, "", False

        self._last_frames = [(self.px, self.py, set(self.crates))]
        for dx, dy in steps:
            nx, ny = self.px + dx, self.py + dy
            if (nx, ny) in self.walls:
                break
            if (nx, ny) in self.crates:
                cx, cy = nx + dx, ny + dy
                if (cx, cy) in self.walls or (cx, cy) in self.crates:
                    break
                self.crates.remove((nx, ny))
                self.crates.add((cx, cy))
            self.px, self.py = nx, ny
            self._last_frames.append((self.px, self.py, set(self.crates)))

        solved = self.crates == self.goals
        return (
            True,
            solved,
            ("ALL CRATES PLACED!" if solved else "Moved!"),
            len(self._last_frames) > 1,
        )


# ---------------------------------------------------------------- Puzzle Box State

PUZZLE_TYPES = [
    LaserPuzzle,
    PipePuzzle,
    LightsOutPuzzle,
    GearDialsPuzzle,
    WavePuzzle,
    WiresPuzzle,
    KeypadPuzzle,
    MatrixPuzzle,
    ScalePuzzle,
    SokobanPuzzle,
]


class RoomPuzzleBox:
    def __init__(self):
        self.solved_count = 0
        self.tries = 0
        self.solved = False
        self.busy = False
        self.last_note = "Fresh puzzle! Use `!p ...` to solve or `!next` to skip."
        self.puzzle = self._spawn()

    def _spawn(self, forced_key: Optional[str] = None):
        if forced_key:
            cls = next((p for p in PUZZLE_TYPES if p.key == forced_key), None)
            if cls:
                return cls()
        prev_key = getattr(getattr(self, "puzzle", None), "key", None)
        pool = [p for p in PUZZLE_TYPES if p.key != prev_key]
        return random.choice(pool)()

    def next_puzzle(self, forced_key: Optional[str] = None) -> None:
        self.tries = 0
        self.solved = False
        self.puzzle = self._spawn(forced_key)
        self.last_note = "Fresh puzzle! Use `!p ...` to solve or `!next` to skip."

    def render_frame(
        self, flash_col: Optional[str] = None, laser_max_seg: Optional[int] = None
    ) -> Image.Image:
        img = Image.new("RGB", (IMG_W, IMG_H), "#09090b")
        draw = ImageDraw.Draw(img)

        f_hud = load_font(17, bold=True)
        f_title = load_font(19, bold=True)
        f_big = load_font(30, bold=True)

        draw.rectangle([0, 0, IMG_W, 46], fill="#18181b")
        draw.text((16, 12), self.puzzle.name, font=f_title, fill="#38bdf8")

        right_txt = f"SOLVED: {self.solved_count}   |   TRIES: {self.tries}"
        rb = draw.textbbox((0, 0), right_txt, font=f_hud)
        draw.text(
            (IMG_W - (rb[2] - rb[0]) - 16, 13), right_txt, font=f_hud, fill="#facc15"
        )

        px0, py0, pw, ph = 16, 56, IMG_W - 32, 390
        draw.rounded_rectangle(
            [px0, py0, px0 + pw, py0 + ph],
            radius=14,
            fill="#111827",
            outline=flash_col or "#334155",
            width=3,
        )

        if isinstance(self.puzzle, LaserPuzzle):
            self.puzzle.render(draw, px0, py0, pw, ph, max_seg=laser_max_seg)
        else:
            self.puzzle.render(draw, px0, py0, pw, ph)

        if self.solved:
            draw.rounded_rectangle(
                [140, 200, IMG_W - 140, 305],
                radius=14,
                fill="#052e16",
                outline="#22c55e",
                width=4,
            )
            draw_centered(draw, IMG_W / 2, 235, "PUZZLE SOLVED!", f_big, "#4ade80")
            draw_centered(
                draw,
                IMG_W / 2,
                278,
                f"Solved in {self.tries} tries! Next puzzle incoming...",
                f_hud,
                "#dcfce7",
            )

        draw.rectangle([0, IMG_H - 84, IMG_W, IMG_H], fill="#18181b")
        draw.text((16, IMG_H - 74), self.last_note, font=f_hud, fill="#facc15")
        draw.text(
            (16, IMG_H - 40),
            f"{self.puzzle.hint}   |   `!next` / `!pick <name>`",
            font=load_font(14, bold=True),
            fill="#94a3b8",
        )
        return img

    def current_png(self) -> bytes:
        return encode_png(self.render_frame())


# ---------------------------------------------------------------- Bot Wiring

bot = Bot("PuzzleBot", rooms=cli_args.rooms)
boxes: dict[str, RoomPuzzleBox] = {}


def get_box(room: str, create: bool = False) -> Optional[RoomPuzzleBox]:
    if room not in boxes and create:
        boxes[room] = RoomPuzzleBox()
    return boxes.get(room)


async def process_input(msg, raw_cmd: str):
    box = get_box(msg.room, create=True)
    if box is None:
        return
    if box.busy:
        return await msg.reply("⏳ Hang on, still updating the previous move!")
    if not raw_cmd.strip():
        return await msg.reply(box.puzzle.hint)

    recognized, solved, note, animate = box.puzzle.handle(raw_cmd)
    if not recognized:
        return await msg.reply(
            f"Invalid input for **{box.puzzle.name}**. {box.puzzle.hint}"
        )

    box.busy = True
    try:
        box.tries += 1
        box.last_note = f"{msg.sender}: {note}"
        if solved:
            box.solved = True
            box.solved_count += 1

        # Build output PNG or GIF
        if isinstance(box.puzzle, LaserPuzzle) and animate:
            pts, _ = box.puzzle._trace()
            frames = [box.render_frame(laser_max_seg=k) for k in range(1, len(pts))]
            if solved:
                frames.append(box.render_frame(flash_col="#22c55e"))
            media_bytes, filename = encode_gif(frames)
        elif isinstance(box.puzzle, SokobanPuzzle) and animate:
            frames = []
            saved_p = (box.puzzle.px, box.puzzle.py, set(box.puzzle.crates))
            for fpx, fpy, fcrates in box.puzzle._last_frames:
                box.puzzle.px, box.puzzle.py, box.puzzle.crates = fpx, fpy, fcrates
                frames.append(box.render_frame())
            box.puzzle.px, box.puzzle.py, box.puzzle.crates = saved_p
            if solved:
                frames.append(box.render_frame(flash_col="#22c55e"))
            media_bytes, filename = encode_gif(frames)
        else:
            flash = "#22c55e" if solved else None
            media_bytes, filename = (
                encode_png(box.render_frame(flash_col=flash)),
                "puzzle.png",
            )

        if solved:
            caption = f"🎉 {msg.sender} solved **{box.puzzle.name}** in {box.tries} tries! (Total solved: {box.solved_count})"
        else:
            caption = f"🧩 {box.last_note}"

        await msg.send_media(media_bytes, caption=caption, filename=filename)

        # Auto-throw next random puzzle after a brief pause!
        if solved:
            await asyncio.sleep(1.5)
            box.next_puzzle()
            await msg.send_media(
                box.current_png(),
                caption=f"🆕 Next up: **{box.puzzle.name}**! {box.puzzle.hint}",
                filename="puzzle.png",
            )
    finally:
        box.busy = False


@bot.command("puzzle")
async def cmd_puzzle(msg, args):
    sub = args.strip().lower()
    if sub == "help":
        return await cmd_phelp(msg, "")

    box = get_box(msg.room, create=True)
    if box is None:
        return

    if sub in ("next", "new", "skip"):
        box.next_puzzle()
    elif sub in [p.key for p in PUZZLE_TYPES]:
        box.next_puzzle(forced_key=sub)

    await msg.send_media(
        box.current_png(),
        caption=f"🧩 **{box.puzzle.name}** — {box.puzzle.hint}",
        filename="puzzle.png",
    )


@bot.command("next")
async def cmd_next(msg, args):
    box = get_box(msg.room, create=True)
    if box is None or box.busy:
        return
    box.next_puzzle()
    await msg.send_media(
        box.current_png(),
        caption=f"🔀 Skipped! Next puzzle: **{box.puzzle.name}** — {box.puzzle.hint}",
        filename="puzzle.png",
    )


@bot.command("skip")
async def cmd_skip(msg, args):
    await cmd_next(msg, args)


@bot.command("pick")
async def cmd_pick(msg, args):
    key = args.strip().lower()
    valid = [p.key for p in PUZZLE_TYPES]
    if key not in valid:
        return await msg.reply(
            f"Available puzzles: `{', '.join(valid)}` (e.g. `!pick pipes`)"
        )
    box = get_box(msg.room, create=True)
    if box is None or box.busy:
        return
    box.next_puzzle(forced_key=key)
    await msg.send_media(
        box.current_png(),
        caption=f"🧩 **{box.puzzle.name}** — {box.puzzle.hint}",
        filename="puzzle.png",
    )


@bot.command("p")
async def cmd_p(msg, args):
    await process_input(msg, args)


@bot.command("pz")
async def cmd_pz(msg, args):
    await process_input(msg, args)


@bot.command("try")
async def cmd_try(msg, args):
    await process_input(msg, args)


# Direct convenience shortcuts
@bot.command("rot")
async def cmd_rot(msg, args):
    await process_input(msg, f"rot {args}")


@bot.command("tap")
async def cmd_tap(msg, args):
    await process_input(msg, f"tap {args}")


@bot.command("turn")
async def cmd_turn(msg, args):
    await process_input(msg, f"turn {args}")


@bot.command("cut")
async def cmd_cut(msg, args):
    await process_input(msg, f"cut {args}")


@bot.command("code")
async def cmd_code(msg, args):
    await process_input(msg, f"code {args}")


@bot.command("wave")
async def cmd_wave(msg, args):
    await process_input(msg, f"wave {args}")


@bot.command("freq")
async def cmd_freq(msg, args):
    await process_input(msg, f"freq {args}")


@bot.command("amp")
async def cmd_amp(msg, args):
    await process_input(msg, f"amp {args}")


@bot.command("phase")
async def cmd_phase(msg, args):
    await process_input(msg, f"phase {args}")


@bot.command("ans")
async def cmd_ans(msg, args):
    await process_input(msg, f"ans {args}")


@bot.command("phelp")
async def cmd_phelp(msg, args):
    names = ", ".join(p.key for p in PUZZLE_TYPES)
    await msg.reply(
        "🧩 **Visual Puzzle Bot**\n"
        "• `!puzzle` — Show current puzzle\n"
        "• `!p <input>` (or `!pz <input>`) — Solve/move (e.g. `!p B3`, `!p 1425`, `!p cut blue`, `!p 2r u`)\n"
        "• `!next` / `!skip` — Throw a new random puzzle\n"
        f"• `!pick <name>` — Pick from: `{names}`"
    )


if __name__ == "__main__":
    print(f"Starting PuzzleBot (10 puzzle types) in rooms: {', '.join(cli_args.rooms)}")
    bot.run()
