"""Odds desk: glue between Phoenix (price, volatility, wallet positions) and Kalshi (one-touch contracts)."""
from __future__ import annotations

import logging
import re
import time

from . import phoenix
from .kalshi import KalshiFeed
from .odds import (OddsBoard, Position, build_board, manual_position, parse_candles, parse_trader_state,
                   pick_cover)

log = logging.getLogger("desk")

WALLET_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
GUARD_USAGE = ("Usage:\n/guard SOL long 5x 200 — asset, side, leverage, margin in $ (entry = current price)\n"
               "/guard SOL long 5x 200 71.5 — same with your entry price\n"
               "/guard <Solana wallet> — every open Phoenix position of that wallet")


def parse_guard_args(args: list[str]) -> dict:
    """'/guard' arguments -> {"wallet": str} or {"asset","side","leverage","margin","entry"}; raises ValueError."""
    if len(args) == 1 and WALLET_RE.match(args[0]):
        return {"wallet": args[0]}
    if len(args) not in (4, 5):
        raise ValueError(GUARD_USAGE)
    asset, side = args[0].upper(), args[1].lower()
    if side not in ("long", "short"):
        raise ValueError("Side must be long or short.\n" + GUARD_USAGE)
    try:
        lev = float(args[2].lower().rstrip("x"))
        margin = float(args[3].replace("$", "").replace(",", ""))
        entry = float(args[4].replace("$", "").replace(",", "")) if len(args) == 5 else None
    except ValueError:
        raise ValueError(GUARD_USAGE) from None
    if not 1 < lev <= 100 or not 0 < margin <= 10_000_000 or (entry is not None and entry <= 0):
        raise ValueError("Leverage must be above 1x (max 100x) and margin above $0.\n" + GUARD_USAGE)
    return {"asset": asset, "side": side, "leverage": lev, "margin": margin, "entry": entry}


class OddsDesk:
    def __init__(self, kalshi: KalshiFeed | None = None, radar=None, candle_ttl_s: float = 300):
        self.kalshi = kalshi or KalshiFeed()
        self.radar = radar                       # optional: reuse the radar's live Phoenix mark
        self.candle_ttl_s = candle_ttl_s
        self._candles: dict[str, tuple[float, list]] = {}

    def supported(self) -> list[str]:
        return self.kalshi.assets()

    async def candles(self, asset: str):
        hit = self._candles.get(asset)
        if hit and time.time() - hit[0] < self.candle_ttl_s:
            return hit[1]
        rows = parse_candles(await phoenix.fetch_candles(asset, "1h", 336))
        self._candles[asset] = (time.time(), rows)
        return rows

    def _radar_mark(self, asset: str) -> float | None:
        snap = getattr(self.radar, "snapshot", None)
        if not snap:
            return None
        for q in snap.quotes:
            if q.venue == "phoenix" and q.key == asset:
                return q.price
        return None

    async def board(self, asset: str) -> OddsBoard:
        asset = asset.upper()
        if asset not in self.supported():
            raise KeyError(asset)
        candles = await self.candles(asset)
        if not candles:
            raise RuntimeError(f"Phoenix returned no candles for {asset}")
        spot = self._radar_mark(asset)
        if spot is None:
            try:
                spot = (await phoenix.fetch_marks()).get(asset)
            except Exception as e:                        # candles are at most an hour old: usable fallback
                log.warning("phoenix marks failed: %s", e)
        spot = spot or candles[-1].close
        contracts = await self.kalshi.contracts(asset)
        return build_board(asset, spot, candles, contracts)

    async def wallet_positions(self, authority: str, asset: str | None = None) -> list[Position]:
        return parse_trader_state(await phoenix.fetch_trader_state(authority), asset)

    async def odds_text(self, asset: str) -> str:
        from . import fmt
        asset = asset.upper()
        if asset not in self.supported():
            return (f"No Kalshi one-touch markets mapped for {fmt.esc(asset)}. Try: " +
                    ", ".join(self.supported()))
        return fmt.odds(await self.board(asset))

    async def guard_texts(self, args: list[str], max_positions: int = 3) -> list[str]:
        """Everything /guard answers, as ready-to-send messages."""
        from . import fmt
        try:
            req = parse_guard_args(args)
        except ValueError as e:
            return [fmt.esc(str(e))]
        if "wallet" in req:
            positions = await self.wallet_positions(req["wallet"])
            if not positions:
                return ["No open Phoenix positions with a liquidation price for that wallet (trader account 0)."]
            out = []
            for p in positions[:max_positions]:
                if p.asset not in self.supported():
                    out.append(f"{fmt.esc(p.asset)} {p.side}: Kalshi has no one-touch markets for this asset.")
                    continue
                board = await self.board(p.asset)
                cv, why = pick_cover(p, board)
                out.append(fmt.cover(cv, why, p, board))
            return out
        if req["asset"] not in self.supported():
            return [f"No Kalshi one-touch markets mapped for {fmt.esc(req['asset'])}. Try: " +
                    ", ".join(self.supported())]
        board = await self.board(req["asset"])
        pos = manual_position(req["asset"], req["side"], req["entry"] or board.spot, req["leverage"], req["margin"])
        cv, why = pick_cover(pos, board)
        return [fmt.cover(cv, why, pos, board)]
