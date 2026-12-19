"""
PvP Chess Bot for PureTalk (full FIDE rules, Telegram-friendly board rendering).

Requirements:
  pip install chess pillow

Usage:
  python examples/chess_bot.py
  python examples/chess_bot.py --rooms global_sfw_lounge global_nsfw_den

Chat commands:
  !chess              Show current board
  !chess [bet]        Open a PvP match (optional coin wager, e.g. `!chess 25`)
  !chess join         Join a pending PvP match (White/Black assigned randomly)
  !chess test         Start a sandbox board (anyone can play either side)
  !mv <move>          Play a move in SAN or UCI (`!mv e4`, `!mv e2e4`, `!mv Nf3`, `!mv O-O`)
  !resign             Forfeit the current match
  !draw               Offer or accept a draw
  !cundo              Undo last move (sandbox mode only)
  !chelp              Show controls
"""

import argparse
import functools
import io
import os
import random
import subprocess
from typing import Optional

import chess
from PIL import Image, ImageDraw, ImageFont

from puretalk import Bot
from puretalk.client import PureTalkError


# Board layout (rendered at 2x and downscaled with LANCZOS for crisp anti-aliased pieces)
SQ_FINAL = 80
BORDER_FINAL = 38
HUD_TOP_FINAL = 44
HUD_BOT_FINAL = 44

BOARD_FINAL = SQ_FINAL * 8  # 640
IMG_W = BOARD_FINAL + BORDER_FINAL * 2  # 716
IMG_H = BOARD_FINAL + BORDER_FINAL * 2 + HUD_TOP_FINAL + HUD_BOT_FINAL  # 804

SS = 2  # Supersample multiplier

LIGHT_SQ = (240, 217, 181)
DARK_SQ = (181, 136, 99)
HIGHLIGHT_LIGHT = (246, 246, 105)
HIGHLIGHT_DARK = (186, 202, 68)
CHECK_COLOR = (239, 68, 68)


# ---------------------------------------------------------------- CLI Args

parser = argparse.ArgumentParser(description="PureTalk PvP Chess Bot")
parser.add_argument(
    "-r",
    "--rooms",
    nargs="+",
    default=["global_sfw_lounge", "global_nsfw_den"],
    help="Room IDs to join",
)
cli_args = parser.parse_args()


# ---------------------------------------------------------------- Fonts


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
    draw: ImageDraw.ImageDraw, cx: float, cy: float, text: str, font, fill
) -> None:
    tb = draw.textbbox((0, 0), text, font=font)
    tx = cx - (tb[0] + tb[2]) / 2.0
    ty = cy - (tb[1] + tb[3]) / 2.0
    draw.text((tx, ty), text, font=font, fill=fill)


# ---------------------------------------------------------------- Vector Chess Pieces


def draw_piece(
    draw: ImageDraw.ImageDraw, piece: chess.Piece, x0: float, y0: float, sq: float
) -> None:
    """Draws crisp Staunton-style vector chess pieces inside square (x0, y0, sq)."""
    is_white = piece.color == chess.WHITE
    fill = "#f8fafc" if is_white else "#1e293b"
    outline = "#0f172a" if is_white else "#020617"
    accent = "#94a3b8" if is_white else "#94a3b8"
    lw = max(2, int(sq * 0.032))

    def pt(nx: float, ny: float) -> tuple[float, float]:
        return (x0 + nx * sq, y0 + ny * sq)

    def poly(pts: list[tuple[float, float]], f=fill, out=outline):
        draw.polygon([pt(x, y) for x, y in pts], fill=f, outline=out, width=lw)

    def circ(cx: float, cy: float, r: float, f=fill, out=outline):
        px, py = pt(cx, cy)
        pr = r * sq
        draw.ellipse(
            [px - pr, py - pr, px + pr, py + pr], fill=f, outline=out, width=lw
        )

    def rect(nx0: float, ny0: float, nx1: float, ny1: float, f=fill, out=outline):
        p0, p1 = pt(nx0, ny0), pt(nx1, ny1)
        draw.rectangle([p0[0], p0[1], p1[0], p1[1]], fill=f, outline=out, width=lw)

    def line(nx0: float, ny0: float, nx1: float, ny1: float, f=accent, w_scale=0.028):
        draw.line([pt(nx0, ny0), pt(nx1, ny1)], fill=f, width=max(2, int(sq * w_scale)))

    base = [(0.22, 0.87), (0.78, 0.87), (0.73, 0.76), (0.27, 0.76)]
    ptype = piece.piece_type

    if ptype == chess.PAWN:
        poly([(0.25, 0.87), (0.75, 0.87), (0.71, 0.77), (0.29, 0.77)])
        poly([(0.41, 0.45), (0.59, 0.45), (0.65, 0.77), (0.35, 0.77)])
        rect(0.36, 0.42, 0.64, 0.48)
        circ(0.50, 0.30, 0.145)

    elif ptype == chess.ROOK:
        poly(base)
        poly([(0.33, 0.36), (0.67, 0.36), (0.70, 0.76), (0.30, 0.76)])
        poly(
            [
                (0.25, 0.36),
                (0.25, 0.16),
                (0.36, 0.16),
                (0.36, 0.25),
                (0.44, 0.25),
                (0.44, 0.16),
                (0.56, 0.16),
                (0.56, 0.25),
                (0.64, 0.25),
                (0.64, 0.16),
                (0.75, 0.16),
                (0.75, 0.36),
            ]
        )
        line(0.33, 0.68, 0.67, 0.68)

    elif ptype == chess.BISHOP:
        poly(base)
        poly([(0.35, 0.58), (0.65, 0.58), (0.69, 0.76), (0.31, 0.76)])
        poly(
            [
                (0.50, 0.18),
                (0.65, 0.34),
                (0.66, 0.48),
                (0.60, 0.58),
                (0.40, 0.58),
                (0.34, 0.48),
                (0.35, 0.34),
            ]
        )
        circ(0.50, 0.13, 0.055)
        line(0.44, 0.32, 0.58, 0.46)
        line(0.35, 0.68, 0.65, 0.68)

    elif ptype == chess.KNIGHT:
        poly(base)
        poly(
            [
                (0.30, 0.76),
                (0.34, 0.56),
                (0.46, 0.45),
                (0.33, 0.48),
                (0.21, 0.42),
                (0.23, 0.32),
                (0.40, 0.21),
                (0.44, 0.12),
                (0.51, 0.19),
                (0.59, 0.12),
                (0.61, 0.22),
                (0.73, 0.34),
                (0.76, 0.54),
                (0.70, 0.76),
            ]
        )
        circ(0.38, 0.31, 0.032, f=accent, out=accent)
        line(0.33, 0.69, 0.68, 0.69)

    elif ptype == chess.QUEEN:
        poly([(0.20, 0.87), (0.80, 0.87), (0.74, 0.76), (0.26, 0.76)])
        poly(
            [
                (0.27, 0.76),
                (0.17, 0.32),
                (0.32, 0.51),
                (0.33, 0.23),
                (0.45, 0.48),
                (0.50, 0.19),
                (0.55, 0.48),
                (0.67, 0.23),
                (0.68, 0.51),
                (0.83, 0.32),
                (0.73, 0.76),
            ]
        )
        for tx, ty in (
            (0.17, 0.29),
            (0.33, 0.20),
            (0.50, 0.16),
            (0.67, 0.20),
            (0.83, 0.29),
        ):
            circ(tx, ty, 0.042)
        line(0.29, 0.67, 0.71, 0.67)

    elif ptype == chess.KING:
        rect(0.465, 0.08, 0.535, 0.27)
        rect(0.39, 0.13, 0.61, 0.20)
        poly([(0.20, 0.87), (0.80, 0.87), (0.74, 0.76), (0.26, 0.76)])
        poly(
            [
                (0.27, 0.76),
                (0.19, 0.42),
                (0.29, 0.28),
                (0.43, 0.28),
                (0.50, 0.36),
                (0.57, 0.28),
                (0.71, 0.28),
                (0.81, 0.42),
                (0.73, 0.76),
            ]
        )
        line(0.50, 0.37, 0.50, 0.67)
        line(0.29, 0.67, 0.71, 0.67)


# ---------------------------------------------------------------- Game State & Renderer


class ChessGame:
    def __init__(self):
        self.board = chess.Board()
        self.mode: str = "sandbox"  # "sandbox" | "waiting" | "pvp"
        self.challenger: Optional[str] = None
        self.white: Optional[str] = None
        self.black: Optional[str] = None
        self.bet: int = 0
        self.player_msgs: dict[str, object] = {}
        self.draw_offer_by: Optional[str] = None
        self.last_note: str = "Sandbox mode! Anyone can move (`!mv e4` or `!mv e2e4`)."

    def current_player(self) -> Optional[str]:
        if self.mode != "pvp":
            return None
        return self.white if self.board.turn == chess.WHITE else self.black

    def reset_sandbox(self) -> None:
        self.board.reset()
        self.mode = "sandbox"
        self.challenger = None
        self.white = None
        self.black = None
        self.bet = 0
        self.player_msgs = {}
        self.draw_offer_by = None
        self.last_note = "Sandbox board ready! Move with `!mv e4` or `!mv e2e4`."

    def start_pvp(self, p1: str, p2: str, bet: int, msgs: dict[str, object]) -> None:
        self.board.reset()
        self.mode = "pvp"
        self.challenger = None
        if random.random() < 0.5:
            self.white, self.black = p1, p2
        else:
            self.white, self.black = p2, p1
        self.bet = bet
        self.player_msgs = msgs
        self.draw_offer_by = None
        self.last_note = (
            f"{self.white} (White) vs {self.black} (Black) — White to move!"
        )

    def parse_move(self, raw: str) -> chess.Move:
        s = raw.strip()
        # Normalize 0-0 / 0-0-0 castling shorthand
        if s in ("0-0", "o-o"):
            s = "O-O"
        elif s in ("0-0-0", "o-o-o"):
            s = "O-O-O"

        try:
            return self.board.parse_san(s)
        except ValueError:
            pass

        try:
            return self.board.parse_uci(s.lower())
        except ValueError:
            pass

        raise ValueError(
            f"Illegal or unrecognized move '{raw}'. Examples: `e4`, `e2e4`, `Nf3`, `O-O`, `e7e8q`."
        )

    def render_png(self) -> bytes:
        W, H = IMG_W * SS, IMG_H * SS
        sq = SQ_FINAL * SS
        border = BORDER_FINAL * SS
        hud_top = HUD_TOP_FINAL * SS
        hud_bot = HUD_BOT_FINAL * SS

        img = Image.new("RGB", (W, H), "#18181b")
        draw = ImageDraw.Draw(img)

        f_hud = load_font(19 * SS, bold=True)
        f_coord = load_font(20 * SS, bold=True)

        # Last move & check squares
        last_move = self.board.peek() if self.board.move_stack else None
        last_sqs = {last_move.from_square, last_move.to_square} if last_move else set()
        check_sq = self.board.king(self.board.turn) if self.board.is_check() else None

        bx0 = border
        by0 = hud_top + border

        # Outer board frame
        draw.rectangle(
            [bx0 - 4, by0 - 4, bx0 + sq * 8 + 4, by0 + sq * 8 + 4],
            outline="#78350f",
            width=4 * SS,
        )

        # Squares + pieces
        for rank in range(7, -1, -1):
            row_idx = 7 - rank
            for file_idx in range(8):
                square = chess.square(file_idx, rank)
                is_light = (file_idx + rank) % 2 == 1
                if square == check_sq:
                    sq_color = CHECK_COLOR
                elif square in last_sqs:
                    sq_color = HIGHLIGHT_LIGHT if is_light else HIGHLIGHT_DARK
                else:
                    sq_color = LIGHT_SQ if is_light else DARK_SQ

                x0 = bx0 + file_idx * sq
                y0 = by0 + row_idx * sq
                draw.rectangle([x0, y0, x0 + sq, y0 + sq], fill=sq_color)

                piece = self.board.piece_at(square)
                if piece:
                    draw_piece(draw, piece, x0, y0, sq)

        # File (a-h) & Rank (1-8) labels on outer border
        files = "abcdefgh"
        for i in range(8):
            fx = bx0 + i * sq + sq / 2
            draw_centered_text(draw, fx, by0 - border / 2, files[i], f_coord, "#fde68a")
            draw_centered_text(
                draw, fx, by0 + sq * 8 + border / 2, files[i], f_coord, "#fde68a"
            )

            ry = by0 + i * sq + sq / 2
            rank_lbl = str(8 - i)
            draw_centered_text(draw, bx0 - border / 2, ry, rank_lbl, f_coord, "#fde68a")
            draw_centered_text(
                draw, bx0 + sq * 8 + border / 2, ry, rank_lbl, f_coord, "#fde68a"
            )

        # Top HUD (Players / Turn)
        draw.rectangle([0, 0, W, hud_top], fill="#09090b")
        turn_str = "WHITE" if self.board.turn == chess.WHITE else "BLACK"
        if self.mode == "pvp":
            w_tag = f"⬜ {self.white}"
            b_tag = f"⬛ {self.black}"
            left_col = "#facc15" if self.board.turn == chess.WHITE else "#a1a1aa"
            right_col = "#facc15" if self.board.turn == chess.BLACK else "#a1a1aa"
            draw.text((16 * SS, 11 * SS), w_tag, font=f_hud, fill=left_col)
            tb = draw.textbbox((0, 0), b_tag, font=f_hud)
            draw.text(
                (W - (tb[2] - tb[0]) - 16 * SS, 11 * SS),
                b_tag,
                font=f_hud,
                fill=right_col,
            )
        else:
            draw.text(
                (16 * SS, 11 * SS),
                f"SANDBOX MODE   |   TURN: {turn_str}",
                font=f_hud,
                fill="#facc15",
            )

        # Bottom HUD (Last move / Status)
        draw.rectangle([0, H - hud_bot, W, H], fill="#09090b")
        draw.text(
            (16 * SS, H - hud_bot + 11 * SS), self.last_note, font=f_hud, fill="#e4e4e7"
        )

        # Downsample 2x -> 1x with LANCZOS for super clean edges
        final = img.resize((IMG_W, IMG_H), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        final.save(buf, format="PNG")
        return buf.getvalue()


# ---------------------------------------------------------------- Bot Wiring

bot = Bot("ChessBot", rooms=cli_args.rooms)
games: dict[str, ChessGame] = {}


def get_game(room: str, create: bool = False) -> Optional[ChessGame]:
    if room not in games and create:
        games[room] = ChessGame()
    return games.get(room)


async def settle_pvp(msg, game: ChessGame, winner: Optional[str], reason: str) -> None:
    pot = game.bet * 2
    if pot > 0:
        if winner and winner in game.player_msgs:
            try:
                await game.player_msgs[winner].pay(pot, f"Won Chess match ({reason})")
                await msg.say(f"🪙 Paid {pot} coins to {winner}!")
            except PureTalkError as e:
                print(f"[ChessBot] Payout failed: {e}")
        elif winner is None:
            for p in (game.white, game.black):
                if p and p in game.player_msgs:
                    try:
                        await game.player_msgs[p].pay(
                            game.bet, f"Chess draw refund ({reason})"
                        )
                    except PureTalkError as e:
                        print(f"[ChessBot] Refund failed: {e}")
            await msg.say(f"🪙 Draw — refunded {game.bet} coins to each player.")

    game.mode = "sandbox"
    game.white = None
    game.black = None
    game.bet = 0
    game.draw_offer_by = None


@bot.command("chess")
async def cmd_chess(msg, args):
    parts = args.strip().lower().split()
    sub = parts[0] if parts else ""

    if sub == "help":
        return await cmd_chelp(msg, "")

    game = get_game(msg.room, create=True)
    if game is None:
        return

    if sub in ("test", "sandbox", "free", "reset"):
        if game.mode == "pvp" and not game.board.is_game_over():
            return await msg.reply(
                "A PvP match is currently active! Finish it or `!resign` first."
            )
        game.reset_sandbox()
        return await msg.send_media(
            game.render_png(),
            caption="♟️ Sandbox Chess board ready! Anyone can move (`!mv e4` or `!mv e2e4`).",
            filename="chess.png",
        )

    if sub == "join":
        if game.mode != "waiting" or not game.challenger:
            return await msg.reply(
                "No pending PvP challenge right now. Start one with `!chess 0` or `!chess 25`!"
            )
        if msg.sender == game.challenger:
            return await msg.reply(
                "You can't join your own challenge—wait for someone else (or use `!chess test` to play solo)."
            )

        if game.bet > 0:
            paid = await msg.charge(game.bet, "Join PvP Chess match")
            if not paid:
                return await msg.reply("Challenge not joined (wager not paid).")

        msgs = dict(game.player_msgs)
        msgs[msg.sender] = msg
        game.start_pvp(game.challenger, msg.sender, game.bet, msgs)
        return await msg.send_media(
            game.render_png(),
            caption=f"♟️ Match started! ⬜ {game.white} vs ⬛ {game.black} — {game.white} to move (`!mv e4`).",
            filename="chess.png",
        )

    # Start a PvP challenge if `!chess <bet>` or `!chess pvp`
    if sub == "pvp" or sub.isdigit():
        if game.mode == "pvp" and not game.board.is_game_over():
            return await msg.reply(
                f"A match is already active ({game.white} vs {game.black})."
            )
        bet = 0
        if sub.isdigit():
            bet = max(0, min(1000, int(sub)))
        elif len(parts) >= 2 and parts[1].isdigit():
            bet = max(0, min(1000, int(parts[1])))

        if bet > 0:
            paid = await msg.charge(bet, "Open PvP Chess wager")
            if not paid:
                return await msg.reply("Challenge cancelled (wager not paid).")

        game.board.reset()
        game.mode = "waiting"
        game.challenger = msg.sender
        game.bet = bet
        game.player_msgs = {msg.sender: msg}
        wager_txt = f" for **{bet} coins**" if bet > 0 else ""
        return await msg.say(
            f"♟️ {msg.sender} opened a PvP Chess challenge{wager_txt}! Type `!chess join` to accept."
        )

    # Default `!chess`: show board (or remind if waiting)
    if game.mode == "waiting":
        wager_txt = f" ({game.bet} coins)" if game.bet > 0 else ""
        return await msg.say(
            f"♟️ Waiting for someone to `!chess join` {game.challenger}'s match{wager_txt} (or `!chess test` for sandbox)."
        )

    await msg.send_media(
        game.render_png(),
        caption=f"♟️ {game.last_note} (`!mv <move>`, `!chelp`)",
        filename="chess.png",
    )


async def handle_move(msg, args: str):
    game = get_game(msg.room, create=False)
    if not game:
        return await msg.reply(
            "No Chess game here yet. Start with `!chess pvp` or `!chess test`."
        )
    if game.mode == "waiting":
        return await msg.reply(
            "Waiting for an opponent (`!chess join`) or switch with `!chess test`."
        )
    if game.board.is_game_over(claim_draw=True):
        return await msg.reply(
            "This game is over! Start another with `!chess pvp` or `!chess test`."
        )

    if game.mode == "pvp":
        cp = game.current_player()
        if msg.sender != cp:
            return await msg.reply(f"It's {cp}'s turn!")
        game.player_msgs[msg.sender] = msg

    move_str = args.strip()
    if not move_str:
        return await msg.reply(
            "Give a move! e.g. `!mv e4`, `!mv e2e4`, `!mv Nf3`, `!mv O-O`"
        )

    try:
        move = game.parse_move(move_str)
    except ValueError as e:
        return await msg.reply(str(e))

    san = game.board.san(move)
    move_num = game.board.fullmove_number
    was_white = game.board.turn == chess.WHITE
    game.board.push(move)
    game.draw_offer_by = None

    prefix = f"{move_num}." if was_white else f"{move_num}..."
    outcome = game.board.outcome(claim_draw=True)

    if outcome is not None:
        if outcome.winner is not None:
            win_color = "White" if outcome.winner == chess.WHITE else "Black"
            win_name = (
                (game.white if outcome.winner == chess.WHITE else game.black)
                if game.mode == "pvp"
                else win_color
            )
            game.last_note = f"{prefix} {san} — CHECKMATE! {win_name} wins!"
            await msg.send_media(
                game.render_png(), caption=f"🏆 {game.last_note}", filename="chess.png"
            )
            if game.mode == "pvp":
                await settle_pvp(msg, game, win_name, "checkmate")
        else:
            reason = outcome.termination.name.lower().replace("_", " ")
            game.last_note = f"{prefix} {san} — DRAW ({reason})!"
            await msg.send_media(
                game.render_png(), caption=f"🤝 {game.last_note}", filename="chess.png"
            )
            if game.mode == "pvp":
                await settle_pvp(msg, game, None, reason)
        return

    next_turn = "White" if game.board.turn == chess.WHITE else "Black"
    next_name = game.current_player() or next_turn
    check_txt = " — CHECK!" if game.board.is_check() else ""
    game.last_note = f"{prefix} {san}{check_txt}   |   {next_name}'s turn"

    await msg.send_media(
        game.render_png(),
        caption=f"♟️ {msg.sender}: `{san}`{check_txt} — {next_name} to move",
        filename="chess.png",
    )


@bot.command("mv")
async def cmd_mv(msg, args):
    await handle_move(msg, args)


@bot.command("move")
async def cmd_move(msg, args):
    await handle_move(msg, args)


@bot.command("resign")
async def cmd_resign(msg, args):
    game = get_game(msg.room, create=False)
    if not game or game.mode != "pvp":
        return await msg.reply("No active PvP chess match to resign.")
    if msg.sender not in (game.white, game.black):
        return await msg.reply("You're not playing in this match.")

    winner = game.black if msg.sender == game.white else game.white
    game.last_note = f"{msg.sender} resigned — {winner} wins!"
    await msg.send_media(
        game.render_png(), caption=f"🏳️ {game.last_note}", filename="chess.png"
    )
    await settle_pvp(msg, game, winner, "resignation")


@bot.command("draw")
async def cmd_draw(msg, args):
    game = get_game(msg.room, create=False)
    if not game or game.mode != "pvp":
        return await msg.reply("No active PvP chess match.")
    if msg.sender not in (game.white, game.black):
        return await msg.reply("You're not playing in this match.")

    if game.draw_offer_by is None:
        game.draw_offer_by = msg.sender
        other = game.black if msg.sender == game.white else game.white
        return await msg.say(
            f"🤝 {msg.sender} offers a draw! {other}, type `!draw` to accept."
        )
    if game.draw_offer_by == msg.sender:
        return await msg.reply("You already offered a draw—waiting for your opponent.")

    game.last_note = "Match ended in an agreed DRAW!"
    await msg.send_media(
        game.render_png(), caption=f"🤝 {game.last_note}", filename="chess.png"
    )
    await settle_pvp(msg, game, None, "agreement")


@bot.command("cundo")
async def cmd_cundo(msg, args):
    game = get_game(msg.room, create=False)
    if not game:
        return await msg.reply("No Chess game running here.")
    if game.mode != "sandbox":
        return await msg.reply("Undo is only allowed in sandbox mode (`!chess test`).")
    if not game.board.move_stack:
        return await msg.reply("No moves to undo.")
    game.board.pop()
    game.last_note = f"{msg.sender} undid last move."
    await msg.send_media(
        game.render_png(), caption=f"⏪ {game.last_note}", filename="chess.png"
    )


@bot.command("chelp")
async def cmd_chelp(msg, args):
    await msg.reply(
        "♟️ **Chess Controls**\n"
        "• `!chess pvp` / `!chess 25` — Open PvP match (optional coin bet)\n"
        "• `!chess join` — Accept challenge (random colors)\n"
        "• `!chess test` — Sandbox board (anyone can play both sides)\n"
        "• `!mv <move>` — Play move (`!mv e4`, `!mv e2e4`, `!mv Nf3`, `!mv O-O`)\n"
        "• `!resign` / `!draw` — Resign or offer/accept draw\n"
        "• `!cundo` — Undo move (sandbox mode)"
    )


if __name__ == "__main__":
    print(f"Starting ChessBot in rooms: {', '.join(cli_args.rooms)}")
    bot.run()
