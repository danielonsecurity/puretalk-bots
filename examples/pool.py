"""
2D Pool / 8-Ball Bot for PureTalk (Tuned for crisp Telegram mobile readability).

Requirements:
  pip install pillow

Usage:
  python examples/pool.py
  python examples/pool.py --rooms global_sfw_lounge global_nsfw_den
"""

import argparse
import copy
import functools
import io
import math
import os
import random
import subprocess
from dataclasses import dataclass
from typing import Optional

from PIL import Image, ImageDraw, ImageFont

from puretalk import Bot
from puretalk.client import PureTalkError


# Logical table coordinates (standard 2:1 ratio)
TABLE_W = 100.0
TABLE_H = 50.0
BALL_R = 2.2
POCKET_CORNER_R = 4.0
POCKET_SIDE_R = 3.6

# Image layout (pixels) — compact canvas + large fonts so it stays sharp in Telegram bubbles
PX_PER_UNIT = 6.4
FELT_W = int(TABLE_W * PX_PER_UNIT)  # 640
FELT_H = int(TABLE_H * PX_PER_UNIT)  # 320
RAIL_PX = 52
HUD_TOP = 42
HUD_BOT = 42
IMG_W = FELT_W + RAIL_PX * 2  # 744
IMG_H = FELT_H + RAIL_PX * 2 + HUD_TOP + HUD_BOT  # 508
BAR_H = 6

# Physics tuning
SUBSTEPS = 8
DT_FRAME = 1.0 / 30.0
DECEL = 60.0
RESTITUTION_BALL = 0.94
RESTITUTION_RAIL = 0.86

POCKETS = [
    (0.5, 0.5, POCKET_CORNER_R),
    (50.0, -0.3, POCKET_SIDE_R),
    (99.5, 0.5, POCKET_CORNER_R),
    (0.5, 49.5, POCKET_CORNER_R),
    (50.0, 50.3, POCKET_SIDE_R),
    (99.5, 49.5, POCKET_CORNER_R),
]

BALL_COLORS = {
    0: "#f8fafc",
    1: "#facc15",
    2: "#2563eb",
    3: "#dc2626",
    4: "#7c3aed",
    5: "#ea580c",
    6: "#16a34a",
    7: "#881337",
    8: "#18181b",
    9: "#facc15",
    10: "#2563eb",
    11: "#dc2626",
    12: "#7c3aed",
    13: "#ea580c",
    14: "#16a34a",
    15: "#881337",
}


# ---------------------------------------------------------------- CLI Args

parser = argparse.ArgumentParser(description="PureTalk 2D Pool / 8-Ball Bot")
parser.add_argument(
    "-r",
    "--rooms",
    nargs="+",
    default=["global_sfw_lounge", "global_nsfw_den"],
    help="Room IDs to join",
)
cli_args = parser.parse_args()


# ---------------------------------------------------------------- Fonts & Encoding


@functools.lru_cache(maxsize=16)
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
        (
            "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf"
            if bold
            else "/usr/share/fonts/TTF/DejaVuSans.ttf"
        ),
        (
            "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf"
            if bold
            else "/usr/share/fonts/dejavu/DejaVuSans.ttf"
        ),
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


def draw_centered_text(
    draw: ImageDraw.ImageDraw, cx: float, cy: float, text: str, font, fill: str
) -> None:
    tb = draw.textbbox((0, 0), text, font=font)
    tx = cx - (tb[0] + tb[2]) / 2.0
    ty = cy - (tb[1] + tb[3]) / 2.0
    draw.text((tx, ty), text, font=font, fill=fill)


def encode_png(frame: Image.Image) -> bytes:
    buf = io.BytesIO()
    frame.save(buf, format="PNG")
    return buf.getvalue()


def encode_gif(frames: list[Image.Image]) -> bytes:
    if len(frames) > 75:
        step = len(frames) // 65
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
    p_frames.extend([p_frames[-1]] * 18)  # Hold green settled frame (~720ms)

    buf = io.BytesIO()
    p_frames[0].save(
        buf,
        format="GIF",
        save_all=True,
        append_images=p_frames[1:],
        duration=40,
        loop=0,
        disposal=2,
        optimize=False,
    )
    return buf.getvalue()


# ---------------------------------------------------------------- Pool Table & Match State


@dataclass
class Ball:
    num: int
    x: float
    y: float
    vx: float = 0.0
    vy: float = 0.0
    pocketed: bool = False


class PoolGame:
    def __init__(self):
        self.balls: list[Ball] = []
        self.aim_deg: float = 0.0
        self.last_note: str = "Open table! `!aim` then `!s 95`."
        self.undo_stack: list[tuple[list[Ball], float, str]] = []
        self.busy: bool = False

        self.mode: str = "open"
        self.players: list[str] = []
        self.turn_idx: int = 0
        self.groups: dict[str, Optional[str]] = {}
        self.bet: int = 0
        self.player_msgs: dict[str, object] = {}
        self.ball_in_hand: bool = False

        self.reset(keep_mode=False)

    def reset(self, keep_mode: bool = False) -> None:
        self.balls = [Ball(0, 25.0, 25.0)]
        spacing = BALL_R * 2.04
        row_dx = spacing * math.cos(math.radians(30))
        solids = [1, 2, 3, 4, 5, 6, 7]
        stripes = [9, 10, 11, 12, 13, 14, 15]
        random.shuffle(solids)
        random.shuffle(stripes)

        slots: list[Optional[int]] = [None] * 15
        slots[4] = 8
        slots[10] = solids.pop()
        slots[14] = stripes.pop()
        rest = solids + stripes
        random.shuffle(rest)
        for i in range(15):
            if slots[i] is None:
                slots[i] = rest.pop()

        idx = 0
        foot_x, foot_y = 73.0, 25.0
        for row in range(5):
            rx = foot_x + row * row_dx
            start_y = foot_y - (row * spacing) / 2.0
            for col in range(row + 1):
                ry = start_y + col * spacing
                jx = random.uniform(-0.02, 0.02)
                jy = random.uniform(-0.02, 0.02)
                num = slots[idx]
                assert num is not None
                self.balls.append(Ball(num, rx + jx, ry + jy))
                idx += 1

        self.aim_deg = 0.0
        self.undo_stack.clear()
        self.ball_in_hand = False
        if not keep_mode:
            self.mode = "open"
            self.players = []
            self.turn_idx = 0
            self.groups = {}
            self.bet = 0
            self.player_msgs = {}
            self.last_note = "Open table! Aim with `!aim` and break with `!s 95`."
        else:
            self.turn_idx = 0
            self.groups = {p: None for p in self.players}
            self.last_note = f"Match started! {self.current_player()} breaks (`!s 95`)."

    def cue(self) -> Ball:
        return self.balls[0]

    def current_player(self) -> Optional[str]:
        if self.mode == "1v1" and self.players:
            return self.players[self.turn_idx]
        return None

    def snapshot(self) -> None:
        self.undo_stack.append(
            (copy.deepcopy(self.balls), self.aim_deg, self.last_note)
        )
        if len(self.undo_stack) > 15:
            self.undo_stack.pop(0)

    def undo(self) -> bool:
        if not self.undo_stack:
            return False
        self.balls, self.aim_deg, self.last_note = self.undo_stack.pop()
        return True

    def raycast_aim(self) -> tuple[float, float, Optional[Ball], float]:
        cue = self.cue()
        rad = math.radians(self.aim_deg)
        dx, dy = math.cos(rad), math.sin(rad)

        t_min = 1e9
        if dx > 1e-9:
            t_min = min(t_min, (TABLE_W - BALL_R - cue.x) / dx)
        elif dx < -1e-9:
            t_min = min(t_min, (BALL_R - cue.x) / dx)
        if dy > 1e-9:
            t_min = min(t_min, (TABLE_H - BALL_R - cue.y) / dy)
        elif dy < -1e-9:
            t_min = min(t_min, (BALL_R - cue.y) / dy)

        hit_ball: Optional[Ball] = None
        diam_sq = (2.0 * BALL_R) ** 2

        for b in self.balls[1:]:
            if b.pocketed:
                continue
            ocx = cue.x - b.x
            ocy = cue.y - b.y
            b_half = ocx * dx + ocy * dy
            c_val = ocx * ocx + ocy * ocy - diam_sq
            disc = b_half * b_half - c_val
            if disc >= 0:
                t = -b_half - math.sqrt(disc)
                if 0.0 <= t < t_min:
                    t_min = t
                    hit_ball = b

        t_min = max(0.0, t_min)
        return cue.x + t_min * dx, cue.y + t_min * dy, hit_ball, t_min

    def shoot(
        self, power: float, shooter: str
    ) -> tuple[bytes, list[int], bool, Optional[str]]:
        cue = self.cue()
        if cue.pocketed:
            raise ValueError("Cue ball is pocketed! Place it with `!cue <x> <y>`.")

        self.snapshot()
        power = max(1.0, min(100.0, power))
        speed0 = power * 1.6
        rad = math.radians(self.aim_deg)
        cue.vx = math.cos(rad) * speed0
        cue.vy = math.sin(rad) * speed0

        frames = [self.render(show_aim=False)]
        newly_pocketed: list[int] = []
        sub_dt = DT_FRAME / SUBSTEPS

        for _ in range(220):
            moving = False
            for _ in range(SUBSTEPS):
                for b in self.balls:
                    if b.pocketed:
                        continue
                    spd = math.hypot(b.vx, b.vy)
                    if spd > 0.0:
                        moving = True
                        b.x += b.vx * sub_dt
                        b.y += b.vy * sub_dt
                        new_spd = max(0.0, spd - DECEL * sub_dt) * 0.9988
                        if new_spd < 0.45:
                            b.vx = 0.0
                            b.vy = 0.0
                        else:
                            scale = new_spd / spd
                            b.vx *= scale
                            b.vy *= scale

                for b in self.balls:
                    if b.pocketed:
                        continue
                    for px, py, pr in POCKETS:
                        if math.hypot(b.x - px, b.y - py) < pr:
                            b.pocketed = True
                            b.vx = 0.0
                            b.vy = 0.0
                            newly_pocketed.append(b.num)
                            break

                for b in self.balls:
                    if b.pocketed:
                        continue
                    if b.x < BALL_R:
                        b.x = BALL_R
                        b.vx = abs(b.vx) * RESTITUTION_RAIL
                    elif b.x > TABLE_W - BALL_R:
                        b.x = TABLE_W - BALL_R
                        b.vx = -abs(b.vx) * RESTITUTION_RAIL
                    if b.y < BALL_R:
                        b.y = BALL_R
                        b.vy = abs(b.vy) * RESTITUTION_RAIL
                    elif b.y > TABLE_H - BALL_R:
                        b.y = TABLE_H - BALL_R
                        b.vy = -abs(b.vy) * RESTITUTION_RAIL

                n = len(self.balls)
                min_dist = 2.0 * BALL_R
                for i in range(n):
                    b1 = self.balls[i]
                    if b1.pocketed:
                        continue
                    for j in range(i + 1, n):
                        b2 = self.balls[j]
                        if b2.pocketed:
                            continue
                        dx = b2.x - b1.x
                        dy = b2.y - b1.y
                        dist_sq = dx * dx + dy * dy
                        if dist_sq < min_dist * min_dist and dist_sq > 1e-12:
                            dist = math.sqrt(dist_sq)
                            nx, ny = dx / dist, dy / dist
                            overlap = (min_dist - dist) * 0.5
                            b1.x -= nx * overlap
                            b1.y -= ny * overlap
                            b2.x += nx * overlap
                            b2.y += ny * overlap

                            rvx = b1.vx - b2.vx
                            rvy = b1.vy - b2.vy
                            vn = rvx * nx + rvy * ny
                            if vn > 0.0:
                                imp = (1.0 + RESTITUTION_BALL) * vn * 0.5
                                b1.vx -= imp * nx
                                b1.vy -= imp * ny
                                b2.vx += imp * nx
                                b2.vy += imp * ny

            frames.append(self.render(show_aim=False))
            if not moving:
                break

        scratched = 0 in newly_pocketed
        if scratched:
            cue.pocketed = False
            cue.x, cue.y = 25.0, 25.0
            cue.vx = cue.vy = 0.0

        winner: Optional[str] = None
        obj_sunk = [n for n in newly_pocketed if n != 0]

        if self.mode == "1v1":
            other = self.players[1 - self.turn_idx]
            my_group = self.groups.get(shooter)

            if 8 in obj_sunk:
                if my_group is not None and not scratched:
                    remaining_mine = [
                        b
                        for b in self.balls[1:]
                        if not b.pocketed
                        and (
                            (1 <= b.num <= 7)
                            if my_group == "solids"
                            else (9 <= b.num <= 15)
                        )
                    ]
                    winner = shooter if not remaining_mine else other
                else:
                    winner = other
                self.last_note = f"{winner} WINS the 8-Ball match!"
            else:
                self.ball_in_hand = scratched
                non_eight = [n for n in obj_sunk if n != 8]
                if my_group is None and non_eight and not scratched:
                    first_num = non_eight[0]
                    my_group = "solids" if 1 <= first_num <= 7 else "stripes"
                    self.groups[shooter] = my_group
                    self.groups[other] = "stripes" if my_group == "solids" else "solids"

                kept_turn = False
                if not scratched and non_eight:
                    if my_group == "solids":
                        kept_turn = any(1 <= n <= 7 for n in non_eight)
                    elif my_group == "stripes":
                        kept_turn = any(9 <= n <= 15 for n in non_eight)
                    else:
                        kept_turn = True

                if not kept_turn:
                    self.turn_idx = 1 - self.turn_idx

                next_p = self.current_player()
                if scratched:
                    self.last_note = f"Scratch! Ball-in-hand for {next_p} (`!cue x y`)."
                elif obj_sunk:
                    sunk_txt = ", ".join(f"#{n}" for n in obj_sunk)
                    self.last_note = f"Pocketed {sunk_txt}! Turn: {next_p}."
                else:
                    self.last_note = f"Turn: {next_p}."
        else:
            if scratched:
                self.last_note = "Scratch! Cue ball reset (`!cue x y` to move)."
            elif 8 in obj_sunk:
                remaining = sum(
                    1 for b in self.balls[1:] if not b.pocketed and b.num != 8
                )
                if remaining == 0:
                    winner = shooter
                    self.last_note = f"{shooter} cleared the table! (`!pool reset`)"
                else:
                    self.last_note = f"{shooter} sank the 8-ball early! (`!pool reset`)"
            elif obj_sunk:
                sunk_txt = ", ".join(f"#{n}" for n in obj_sunk)
                self.last_note = f"{shooter} pocketed {sunk_txt}!"
            else:
                self.last_note = f"{shooter} shot at {power:.0f}% power."

        frames.append(self.render(show_aim=True))
        return encode_gif(frames), newly_pocketed, scratched, winner

    # ---------------------------------------------------------------- Renderer

    def to_px(self, x: float, y: float) -> tuple[float, float]:
        return (RAIL_PX + x * PX_PER_UNIT, HUD_TOP + RAIL_PX + y * PX_PER_UNIT)

    def render(self, show_aim: bool = True) -> Image.Image:
        img = Image.new("RGB", (IMG_W, IMG_H), "#111827")
        draw = ImageDraw.Draw(img)

        f_hud = load_font(18, bold=True)
        f_ruler = load_font(17, bold=True)
        f_ball_1 = load_font(16, bold=True)
        f_ball_2 = load_font(13, bold=True)
        f_deg = load_font(15, bold=True)

        # Rails & Felt
        draw.rounded_rectangle(
            [6, HUD_TOP + 6, IMG_W - 6, IMG_H - HUD_BOT - 6],
            radius=18,
            fill="#5c2d16",
            outline="#3b1a0a",
            width=4,
        )
        fx0, fy0 = RAIL_PX, HUD_TOP + RAIL_PX
        fx1, fy1 = fx0 + FELT_W, fy0 + FELT_H
        draw.rectangle([fx0, fy0, fx1, fy1], fill="#14532d", outline="#0a2e1a", width=2)

        hx, _ = self.to_px(25.0, 0)
        draw.line([(hx, fy0 + 2), (hx, fy1 - 2)], fill="#166534", width=2)
        sx, sy = self.to_px(73.0, 25.0)
        draw.ellipse([sx - 4, sy - 4, sx + 4, sy + 4], fill="#166534")

        # Large coordinate rulers
        for xv in range(0, 101, 10):
            px, _ = self.to_px(xv, 0)
            draw.line([(px, fy0 - 8), (px, fy0)], fill="#f59e0b", width=2)
            draw.line([(px, fy1), (px, fy1 + 8)], fill="#f59e0b", width=2)
            lbl = str(xv)
            draw_centered_text(draw, px, fy0 - 22, lbl, f_ruler, "#fef3c7")
            draw_centered_text(draw, px, fy1 + 22, lbl, f_ruler, "#fef3c7")

        for yv in range(0, 51, 10):
            _, py = self.to_px(0, yv)
            draw.line([(fx0 - 8, py), (fx0, py)], fill="#f59e0b", width=2)
            draw.line([(fx1, py), (fx1 + 8, py)], fill="#f59e0b", width=2)
            lbl = str(yv)
            draw_centered_text(draw, fx0 - 24, py, lbl, f_ruler, "#fef3c7")
            draw_centered_text(draw, fx1 + 24, py, lbl, f_ruler, "#fef3c7")

        # Pockets
        for px_u, py_u, pr_u in POCKETS:
            cx, cy = self.to_px(px_u, py_u)
            r_px = pr_u * PX_PER_UNIT
            draw.ellipse(
                [cx - r_px - 3, cy - r_px - 3, cx + r_px + 3, cy + r_px + 3],
                fill="#78350f",
            )
            draw.ellipse([cx - r_px, cy - r_px, cx + r_px, cy + r_px], fill="#09090b")

        # Aiming Aids
        cue = self.cue()
        if show_aim and not cue.pocketed:
            cx_px, cy_px = self.to_px(cue.x, cue.y)
            ring_r = 56
            draw.ellipse(
                [cx_px - ring_r, cy_px - ring_r, cx_px + ring_r, cy_px + ring_r],
                outline="#4ade80",
                width=2,
            )
            for deg in range(0, 360, 45):
                rad = math.radians(deg)
                tx0 = cx_px + (ring_r - 5) * math.cos(rad)
                ty0 = cy_px + (ring_r - 5) * math.sin(rad)
                tx1 = cx_px + (ring_r + 4) * math.cos(rad)
                ty1 = cy_px + (ring_r + 4) * math.sin(rad)
                draw.line([(tx0, ty0), (tx1, ty1)], fill="#86efac", width=2)
                if deg % 90 == 0:
                    lx = cx_px + (ring_r + 18) * math.cos(rad)
                    ly = cy_px + (ring_r + 18) * math.sin(rad)
                    dl = f"{deg}°"
                    # Dark pill backing so degree labels stay super legible over balls
                    draw.rounded_rectangle(
                        [lx - 18, ly - 10, lx + 18, ly + 10], radius=5, fill="#052e16"
                    )
                    draw_centered_text(draw, lx, ly, dl, f_deg, "#bbf7d0")

            gx, gy, hit_ball, _ = self.raycast_aim()
            gx_px, gy_px = self.to_px(gx, gy)
            r_px = BALL_R * PX_PER_UNIT

            dist_px = math.hypot(gx_px - cx_px, gy_px - cy_px)
            if dist_px > 4:
                steps = max(2, int(dist_px / 10))
                for s in range(0, steps, 2):
                    t0 = s / steps
                    t1 = min(1.0, (s + 1) / steps)
                    draw.line(
                        [
                            (
                                cx_px + (gx_px - cx_px) * t0,
                                cy_px + (gy_px - cy_px) * t0,
                            ),
                            (
                                cx_px + (gx_px - cx_px) * t1,
                                cy_px + (gy_px - cy_px) * t1,
                            ),
                        ],
                        fill="#fef08a",
                        width=3,
                    )

            draw.ellipse(
                [gx_px - r_px, gy_px - r_px, gx_px + r_px, gy_px + r_px],
                outline="#fef08a",
                width=2,
            )

            if hit_ball is not None:
                bx_px, by_px = self.to_px(hit_ball.x, hit_ball.y)
                cdx, cdy = hit_ball.x - gx, hit_ball.y - gy
                clen = math.hypot(cdx, cdy)
                if clen > 1e-6:
                    cdx /= clen
                    cdy /= clen
                    ex_px = bx_px + cdx * 58
                    ey_px = by_px + cdy * 58
                    draw.line([(bx_px, by_px), (ex_px, ey_px)], fill="#22d3ee", width=3)
                    draw.ellipse(
                        [ex_px - 4, ey_px - 4, ex_px + 4, ey_px + 4], fill="#22d3ee"
                    )

            rad = math.radians(self.aim_deg)
            stick_start = r_px + 10
            stick_end = r_px + 105
            sx0 = cx_px - math.cos(rad) * stick_start
            sy0 = cy_px - math.sin(rad) * stick_start
            sx1 = cx_px - math.cos(rad) * stick_end
            sy1 = cy_px - math.sin(rad) * stick_end
            draw.line([(sx0, sy0), (sx1, sy1)], fill="#eab308", width=6)
            draw.line(
                [
                    (sx0, sy0),
                    (
                        cx_px - math.cos(rad) * (stick_start + 7),
                        cy_px - math.sin(rad) * (stick_start + 7),
                    ),
                ],
                fill="#38bdf8",
                width=6,
            )

        # Balls
        r_px = BALL_R * PX_PER_UNIT
        for b in self.balls:
            if b.pocketed:
                continue
            bx, by = self.to_px(b.x, b.y)
            draw.ellipse(
                [bx - r_px + 2, by - r_px + 2, bx + r_px + 2, by + r_px + 2],
                fill="#062c16",
            )

            color = BALL_COLORS[b.num]
            if 9 <= b.num <= 15:
                draw.ellipse(
                    [bx - r_px, by - r_px, bx + r_px, by + r_px],
                    fill="#f8fafc",
                    outline="#0f172a",
                    width=2,
                )
                draw.rectangle(
                    [bx - r_px + 1, by - r_px * 0.56, bx + r_px - 1, by + r_px * 0.56],
                    fill=color,
                )
                draw.ellipse(
                    [bx - r_px, by - r_px, bx + r_px, by + r_px],
                    outline="#0f172a",
                    width=2,
                )
            else:
                draw.ellipse(
                    [bx - r_px, by - r_px, bx + r_px, by + r_px],
                    fill=color,
                    outline="#0f172a",
                    width=2,
                )

            if b.num != 0:
                nr = r_px * 0.72
                draw.ellipse(
                    [bx - nr, by - nr, bx + nr, by + nr],
                    fill="#ffffff",
                    outline="#cbd5e1",
                    width=1,
                )
                font = f_ball_1 if b.num < 10 else f_ball_2
                draw_centered_text(draw, bx, by, str(b.num), font, "#09090b")

            draw.ellipse(
                [bx - r_px * 0.5, by - r_px * 0.6, bx - r_px * 0.2, by - r_px * 0.3],
                fill="#ffffff",
            )

        # Top & Bottom HUD
        draw.rectangle([0, 0, IMG_W, HUD_TOP], fill="#09090b")
        aim_txt = f"CUE ({cue.x:.0f},{cue.y:.0f})   AIM {self.aim_deg % 360:.1f}°"
        draw.text((14, 10), aim_txt, font=f_hud, fill="#facc15")

        if self.mode == "1v1":
            cp = self.current_player() or "?"
            grp = self.groups.get(cp) or "open"
            right_txt = f"TURN: {cp} ({grp})"
        else:
            sunk_balls = [b.num for b in self.balls[1:] if b.pocketed]
            right_txt = f"SUNK {len(sunk_balls)}/15"
        sb = draw.textbbox((0, 0), right_txt, font=f_hud)
        draw.text(
            (IMG_W - (sb[2] - sb[0]) - 14, 10), right_txt, font=f_hud, fill="#e4e4e7"
        )

        draw.rectangle([0, IMG_H - HUD_BOT, IMG_W, IMG_H], fill="#09090b")
        draw.text(
            (14, IMG_H - HUD_BOT + 10), self.last_note, font=f_hud, fill="#e4e4e7"
        )

        return img

    def current_png(self) -> bytes:
        return encode_png(self.render(show_aim=True))


# ---------------------------------------------------------------- Bot Wiring

bot = Bot("PoolBot", rooms=cli_args.rooms)
games: dict[str, PoolGame] = {}


def get_game(room: str, create: bool = False) -> Optional[PoolGame]:
    if room not in games and create:
        games[room] = PoolGame()
    return games.get(room)


def check_turn(game: PoolGame, sender: str) -> Optional[str]:
    if game.mode == "waiting":
        return "Waiting for a 2nd player (`!pool join`), or type `!pool open` for open mode."
    if game.mode == "1v1":
        cp = game.current_player()
        if sender != cp:
            return f"It's {cp}'s turn!"
    return None


@bot.command("pool")
async def cmd_pool(msg, args):
    parts = args.strip().lower().split()
    sub = parts[0] if parts else ""

    if sub == "help":
        return await cmd_phelp(msg, "")

    game = get_game(msg.room, create=True)
    if game is None:
        return

    if sub in ("reset", "new"):
        game.reset(keep_mode=False)
        return await msg.send_media(
            game.current_png(),
            caption=f"🎱 Fresh 8-ball rack set up by {msg.sender}! Aim with `!aim` and break with `!s 95`.",
            filename="pool.png",
        )

    if sub == "open":
        game.reset(keep_mode=False)
        return await msg.send_media(
            game.current_png(),
            caption="🎱 Switched to Open Table mode! Anyone can shoot (`!aim`, `!s 80`, `!phelp`).",
            filename="pool.png",
        )

    if sub == "1v1":
        bet = 0
        if len(parts) >= 2:
            try:
                bet = max(0, min(1000, int(parts[1])))
            except ValueError:
                return await msg.reply("Usage: `!pool 1v1` or `!pool 1v1 <coin_bet>`")

        if bet > 0:
            paid = await msg.charge(bet, "8-Ball 1v1 match wager")
            if not paid:
                return await msg.reply("1v1 match cancelled (wager not paid).")

        game.reset(keep_mode=False)
        game.mode = "waiting"
        game.players = [msg.sender]
        game.bet = bet
        game.player_msgs = {msg.sender: msg}
        wager_txt = f" (wager: {bet} coins)" if bet > 0 else ""
        return await msg.say(
            f"🎱 {msg.sender} opened a 1v1 8-Ball match{wager_txt}! Type `!pool join` to play."
        )

    if sub == "join":
        if game.mode != "waiting":
            return await msg.reply(
                "No 1v1 match is waiting right now. Start one with `!pool 1v1`!"
            )
        if msg.sender in game.players:
            return await msg.reply(
                "You already started this match—waiting for an opponent!"
            )

        if game.bet > 0:
            paid = await msg.charge(game.bet, "Join 8-Ball 1v1 match")
            if not paid:
                return await msg.reply("Could not join (wager not paid).")

        game.players.append(msg.sender)
        game.player_msgs[msg.sender] = msg
        game.mode = "1v1"
        game.reset(keep_mode=True)
        return await msg.send_media(
            game.current_png(),
            caption=f"🎱 Match on: {game.players[0]} vs {game.players[1]}! {game.current_player()} breaks (`!s 95`).",
            filename="pool.png",
        )

    await msg.send_media(
        game.current_png(),
        caption=f"🎱 {game.last_note} (`!aim`, `!s <power>`, `!phelp`)",
        filename="pool.png",
    )


@bot.command("aim")
async def cmd_aim(msg, args):
    game = get_game(msg.room, create=True)
    if game is None:
        return
    err = check_turn(game, msg.sender)
    if err:
        return await msg.reply(err)
    if game.busy:
        return await msg.reply("⏳ Shot in progress, wait a second!")

    parts = args.strip().lower().split()
    if not parts:
        return await msg.reply(
            "Usage: `!aim <deg>`, `!aim <x> <y>`, `!aim ball <num>`, or `!aim +2`"
        )

    cue = game.cue()
    try:
        if parts[0] in ("ball", "b") and len(parts) >= 2:
            bnum = int(parts[1])
            target = next(
                (b for b in game.balls if b.num == bnum and not b.pocketed), None
            )
            if not target:
                return await msg.reply(f"Ball #{bnum} is not on the table.")
            game.aim_deg = (
                math.degrees(math.atan2(target.y - cue.y, target.x - cue.x)) % 360
            )
            game.last_note = f"{msg.sender} aimed at Ball #{bnum} ({game.aim_deg:.1f}°)"
        elif parts[0].startswith("b") and parts[0][1:].isdigit():
            bnum = int(parts[0][1:])
            target = next(
                (b for b in game.balls if b.num == bnum and not b.pocketed), None
            )
            if not target:
                return await msg.reply(f"Ball #{bnum} is not on the table.")
            game.aim_deg = (
                math.degrees(math.atan2(target.y - cue.y, target.x - cue.x)) % 360
            )
            game.last_note = f"{msg.sender} aimed at Ball #{bnum} ({game.aim_deg:.1f}°)"
        elif len(parts) == 2:
            tx, ty = float(parts[0]), float(parts[1])
            game.aim_deg = math.degrees(math.atan2(ty - cue.y, tx - cue.x)) % 360
            game.last_note = (
                f"{msg.sender} aimed at ({tx:g}, {ty:g}) -> {game.aim_deg:.1f}°"
            )
        elif parts[0].startswith(("+", "-")):
            delta = float(parts[0])
            game.aim_deg = (game.aim_deg + delta) % 360
            game.last_note = f"{msg.sender} nudged aim to {game.aim_deg:.1f}°"
        else:
            game.aim_deg = float(parts[0]) % 360
            game.last_note = f"{msg.sender} aimed at {game.aim_deg:.1f}°"
    except ValueError:
        return await msg.reply(
            "Invalid aim arguments! Try `!aim 35`, `!aim 74 25`, or `!aim ball 3`."
        )

    await msg.send_media(
        game.current_png(),
        caption=f"🎯 {game.last_note} — type `!s <1..100>` to shoot",
        filename="pool.png",
    )


async def handle_shoot(msg, args: str):
    game = get_game(msg.room, create=True)
    if game is None:
        return
    err = check_turn(game, msg.sender)
    if err:
        return await msg.reply(err)
    if game.busy:
        return await msg.reply("⏳ Still rendering the previous shot!")

    parts = args.strip().lower().split()
    cue = game.cue()
    try:
        if len(parts) == 1:
            power = float(parts[0])
        elif len(parts) == 2:
            game.aim_deg = float(parts[0]) % 360
            power = float(parts[1])
        elif len(parts) == 3:
            tx, ty = float(parts[0]), float(parts[1])
            game.aim_deg = math.degrees(math.atan2(ty - cue.y, tx - cue.x)) % 360
            power = float(parts[2])
        else:
            return await msg.reply(
                "Usage: `!s <power>`, `!s <deg> <power>`, or `!s <x> <y> <power>`"
            )
    except ValueError:
        return await msg.reply("Power and coordinates must be numbers (e.g. `!s 80`).")

    if game.mode == "1v1":
        game.player_msgs[msg.sender] = msg

    game.busy = True
    try:
        gif_bytes, sunk, scratched, winner = game.shoot(power, msg.sender)
        await msg.send_media(
            gif_bytes,
            caption=f"🎱 {game.last_note}",
            filename="pool.gif",
        )

        if winner and game.mode == "1v1":
            pot = game.bet * 2
            if pot > 0 and winner in game.player_msgs:
                try:
                    await game.player_msgs[winner].pay(pot, "Won 8-Ball match!")
                    await msg.say(
                        f"🏆 {winner} wins the match and collects {pot} coins!"
                    )
                except PureTalkError as e:
                    print(f"[PoolBot] Payout failed: {e}")
            else:
                await msg.say(
                    f"🏆 {winner} wins the 8-Ball match! Type `!pool 1v1` or `!pool open` to play again."
                )
            game.mode = "open"
            game.players = []
            game.bet = 0
    except ValueError as e:
        await msg.reply(str(e))
    finally:
        game.busy = False


@bot.command("shoot")
async def cmd_shoot(msg, args):
    await handle_shoot(msg, args)


@bot.command("s")
async def cmd_s(msg, args):
    await handle_shoot(msg, args)


@bot.command("cue")
async def cmd_cue(msg, args):
    game = get_game(msg.room, create=True)
    if game is None:
        return
    err = check_turn(game, msg.sender)
    if err:
        return await msg.reply(err)
    if game.mode == "1v1" and not game.ball_in_hand:
        return await msg.reply(
            "You only get ball-in-hand after your opponent scratches!"
        )

    parts = args.strip().split()
    if len(parts) != 2:
        return await msg.reply("Usage: `!cue <x> <y>` (e.g. `!cue 25 25`)")
    try:
        nx, ny = float(parts[0]), float(parts[1])
    except ValueError:
        return await msg.reply("Coordinates must be numbers.")

    nx = max(BALL_R, min(TABLE_W - BALL_R, nx))
    ny = max(BALL_R, min(TABLE_H - BALL_R, ny))
    cue = game.cue()
    cue.x, cue.y = nx, ny
    cue.pocketed = False
    game.ball_in_hand = False
    game.last_note = f"{msg.sender} placed cue ball at ({nx:.1f}, {ny:.1f})."
    await msg.send_media(
        game.current_png(), caption=f"⚪ {game.last_note}", filename="pool.png"
    )


@bot.command("pundo")
async def cmd_pundo(msg, args):
    game = get_game(msg.room, create=False)
    if not game:
        return await msg.reply("No active table here. Type `!pool` to start!")
    if game.mode == "1v1":
        return await msg.reply("Undo is disabled during 1v1 matches.")
    if game.undo():
        await msg.send_media(
            game.current_png(),
            caption=f"⏪ {msg.sender} undid the last shot.",
            filename="pool.png",
        )
    else:
        await msg.reply("Nothing to undo.")


@bot.command("phelp")
async def cmd_phelp(msg, args):
    await msg.reply(
        "🎱 **Pool / 8-Ball Controls**\n"
        "• `!pool` / `!pool reset` — Show table or rack new balls\n"
        "• `!pool 1v1 [bet]` / `!pool join` / `!pool open` — 1v1 match (with optional coin bet) or open table\n"
        "• `!aim <deg>` / `!aim <x> <y>` / `!aim ball <n>` / `!aim +2` — Preview shot line\n"
        "• `!s <power>` (1..100) — Shoot! (or one-liner `!s 74 25 85`)\n"
        "• `!cue <x> <y>` — Place cue ball (after scratch / open mode)\n"
        "• `!pundo` — Undo last shot (open mode)"
    )


if __name__ == "__main__":
    print(f"Starting PoolBot in rooms: {', '.join(cli_args.rooms)}")
    bot.run()
