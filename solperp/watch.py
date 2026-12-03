"""The notification agent: re-checks watched positions and speaks up only when the risk level goes UP.

Risk level of a position, from Phoenix's own volatility (probability of touching the liquidation price before the
Kalshi window ends) and the distance to liquidation:
    0 calm      < 10 %
    1 watch     10–25 %
    2 danger    25–50 %
    3 critical  >= 50 %, or price within 5 % of liquidation
An alert goes out when the level rises above the last level seen for that position. Falling levels are recorded
silently, so a position that calms down and heats up again is reported again.
"""
from __future__ import annotations

import logging

from . import fmt
from .desk import OddsDesk, parse_guard_args
from .odds import OddsBoard, Position, manual_position, p_touch, pick_cover

log = logging.getLogger("watch")

LEVELS = ["calm", "watch", "danger", "critical"]
MAX_WATCHES_PER_CHAT = 3


def risk_level(pos: Position, board: OddsBoard) -> tuple[int, float | None, float]:
    """(level, Phoenix-vol liquidation probability within the nearest Kalshi window, distance to liquidation)."""
    dist = abs(pos.liq_price / board.spot - 1)
    years = min((r.years for r in board.rows), default=None)
    p = p_touch(board.spot, pos.liq_price, board.vol, years) if (board.vol and years) else None
    level = 0
    if p is not None:
        level = 3 if p >= 0.5 else 2 if p >= 0.25 else 1 if p >= 0.10 else 0
    if dist < 0.05:
        level = 3
    return level, p, dist


def normalize_spec(args: list[str], spot: float | None = None) -> str:
    """Freeze a manual /watch at today's price so later checks compare against the same entry."""
    req = parse_guard_args(args)
    if "wallet" in req:
        return req["wallet"]
    entry = req["entry"] or spot
    return f"{req['asset']} {req['side']} {req['leverage']:g}x {req['margin']:g} {entry:g}"


def alert_text(pos: Position, board: OddsBoard, level: int, p: float | None, dist: float) -> str:
    cv, _ = pick_cover(pos, board)
    a = fmt.esc(pos.asset)
    lines = [f"{'🚨' if level >= 3 else '⚠️'} <b>{a} {pos.side}: risk now {LEVELS[level]}</b>",
             f"Price {fmt.price(board.spot)} · liquidation {fmt.price(pos.liq_price)} ({fmt.pct(dist, 1, sign=False)} away)"]
    if p is not None:
        lines.append(f"Chance of reaching it before the Kalshi window ends: {p * 100:.0f}% (Phoenix volatility)")
    if cv is not None:
        c = cv.row.c
        word = "below" if c.direction == "down" else "above"
        lines.append(f"Cover now: Kalshi {word} {fmt.price(c.strike)} at {c.ask * 100:.0f}¢ — "
                     f"{fmt.usd(cv.total)} protects {fmt.usd(cv.payout)}.")
    lines.append("Details: /guard " + (pos.source.split()[-1] if pos.source.startswith("wallet") else
                                       f"{a} {pos.side} …"))
    lines.append(fmt.DISCLAIMER_ODDS)
    return "\n".join(lines)


async def positions_for(desk: OddsDesk, spec: str) -> list[Position]:
    req = parse_guard_args(spec.split())
    if "wallet" in req:
        return [p for p in await desk.wallet_positions(req["wallet"]) if p.asset in desk.supported()]
    return [manual_position(req["asset"], req["side"], req["entry"], req["leverage"], req["margin"])]


async def check_all(desk: OddsDesk, store, send) -> int:
    """One pass over every watch. `send(chat_id, html)` delivers. Returns alerts sent."""
    sent = 0
    boards: dict[str, OddsBoard] = {}
    for wid, chat_id, spec in store.watches():
        try:
            positions = await positions_for(desk, spec)
        except Exception as e:
            log.warning("watch %s (%s) failed: %s", wid, spec, e)
            continue
        for pos in positions:
            try:
                board = boards.get(pos.asset) or await desk.board(pos.asset)
            except Exception as e:
                log.warning("board %s failed: %s", pos.asset, e)
                continue
            boards[pos.asset] = board
            level, p, dist = risk_level(pos, board)
            key = f"{pos.asset}:{pos.side}"
            prev = store.watch_level(wid, key)
            store.set_watch_level(wid, key, level)
            if level > (prev if prev is not None else 0):
                await send(chat_id, alert_text(pos, board, level, p, dist))
                sent += 1
    return sent
