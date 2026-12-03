"""Shared data model: one Quote = one perpetual market on one venue, already in common units.

Units used everywhere in this package (convert at the edge, in the venue adapters):
- price        USD per ONE unit of the asset (a "1000x" contract such as kBONK / 1000BONK is divided by 1000)
- funding_8h   fraction of notional paid per 8 hours (0.0001 = 0.01%/8h). Positive = longs pay shorts.
- oi_usd       open interest in USD notional
- vol_usd      24h traded volume in USD
- taker_fee    fraction of notional per fill (0.00035 = 3.5 bps)
"""
from __future__ import annotations

from dataclasses import dataclass, field

SOLANA_VENUES = {"phoenix"}
VENUE_LABEL = {
    "phoenix": "Phoenix (Solana)",
    "hyperliquid": "Hyperliquid",
    "binanceusdm": "Binance",
    "bybit": "Bybit",
    "okx": "OKX",
    "bitget": "Bitget",
    "gate": "Gate",
    "mexc": "MEXC",
}


def venue_label(v: str) -> str:
    return VENUE_LABEL.get(v, v)


@dataclass
class Quote:
    venue: str
    key: str                       # canonical asset key shared across venues: SOL, BONK, NVDA, XAU, EURUSD
    symbol: str                    # the venue's own symbol (kBONK, 1000BONK/USDT:USDT ...)
    kind: str = "crypto"           # crypto | equities | commodities | fx
    price: float | None = None
    oracle: float | None = None
    funding_8h: float | None = None
    funding_assumed: bool = False  # True when the venue did not say how often it charges funding and 8h was assumed
    oi_usd: float | None = None
    vol_usd: float | None = None
    change_24h: float | None = None
    taker_fee: float | None = None
    status: str | None = None      # active / afterHours / paused ...
    name: str | None = None
    tags: list = field(default_factory=list)

    @property
    def solana(self) -> bool:
        return self.venue in SOLANA_VENUES

    @property
    def apr(self) -> float | None:
        """Funding as a simple annual rate (8h fraction x 3 x 365). Not compounded."""
        return None if self.funding_8h is None else self.funding_8h * 3 * 365

    @property
    def premium(self) -> float | None:
        """Mark (or last) price vs the venue's own oracle/index price."""
        if not self.price or not self.oracle:
            return None
        return self.price / self.oracle - 1
