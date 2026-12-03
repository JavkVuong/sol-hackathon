"""Cross-venue comparison: for every Phoenix (Solana) market, how do its funding and price differ from the same asset
on CEXs and Hyperliquid — and is the gap big enough to matter after fees? Pure functions, no I/O."""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field

from .model import Quote, venue_label

PRICE_TOL = 0.05            # a venue whose price is >5% away from Phoenix is a different instrument (same ticker, other coin)


@dataclass
class Gap:
    key: str
    phx: Quote
    refs: list[Quote] = field(default_factory=list)          # other venues, same asset, price-checked
    ref_funding_8h: float | None = None                      # median funding of the CEX references
    spread_8h: float | None = None                           # Phoenix minus reference median (fraction per 8h)
    basis: float | None = None                               # Phoenix price vs median reference price
    best_ref: Quote | None = None                            # reference venue that makes the widest funding gap
    best_spread_8h: float | None = None
    breakeven_h: float | None = None                         # hours of funding needed to pay round-trip taker fees
    liquid: bool = False
    flags: list[str] = field(default_factory=list)

    @property
    def spread_apr(self):
        return None if self.spread_8h is None else self.spread_8h * 3 * 365

    @property
    def best_apr(self):
        return None if self.best_spread_8h is None else self.best_spread_8h * 3 * 365

    @property
    def carry_side(self) -> str | None:
        """Which side collects the best funding gap. Positive spread = Phoenix longs pay more than on the reference."""
        if self.best_spread_8h is None or self.best_ref is None or self.best_spread_8h == 0:
            return None
        other = venue_label(self.best_ref.venue)
        return f"short Phoenix / long {other}" if self.best_spread_8h > 0 else f"long Phoenix / short {other}"


def price_matches(a: float | None, b: float | None, tol: float = PRICE_TOL) -> bool:
    return bool(a and b and a > 0 and b > 0 and abs(a / b - 1) <= tol)


def breakeven_hours(spread_8h: float | None, fee_a: float | None, fee_b: float | None) -> float | None:
    """Open + close a hedged pair with taker orders on both venues = 2 x (fee_a + fee_b) of notional.
    Hours of the CURRENT funding gap needed to earn that back. None when there is no gap or a fee is unknown."""
    if spread_8h is None or fee_a is None or fee_b is None:
        return None
    per_hour = abs(spread_8h) / 8
    if per_hour <= 0:
        return None
    return 2 * (fee_a + fee_b) / per_hour


def build_gaps(quotes: list[Quote], min_oi_usd: float = 25_000, min_vol_usd: float = 25_000,
               alert_spread_8h: float = 0.0003, alert_basis: float = 0.004) -> list[Gap]:
    by_key: dict[str, list[Quote]] = {}
    for q in quotes:
        by_key.setdefault(q.key, []).append(q)
    gaps = []
    for key, qs in by_key.items():
        phx = next((q for q in qs if q.venue == "phoenix"), None)
        if phx is None:
            continue
        refs = [q for q in qs if q.venue != "phoenix" and _same_kind(q, phx) and price_matches(q.price, phx.price)]
        refs.sort(key=lambda q: -(q.vol_usd or 0))
        g = Gap(key=key, phx=phx, refs=refs)
        g.liquid = (phx.oi_usd or 0) >= min_oi_usd and (phx.vol_usd or 0) >= min_vol_usd
        cex_f = [q.funding_8h for q in refs if q.venue != "hyperliquid" and q.funding_8h is not None]
        all_f = [q.funding_8h for q in refs if q.funding_8h is not None]
        pool = cex_f or all_f
        if pool and phx.funding_8h is not None:
            g.ref_funding_8h = statistics.median(pool)
            g.spread_8h = phx.funding_8h - g.ref_funding_8h
            cands = [q for q in refs if q.funding_8h is not None]
            g.best_ref = max(cands, key=lambda q: abs(phx.funding_8h - q.funding_8h))
            g.best_spread_8h = phx.funding_8h - g.best_ref.funding_8h
            g.breakeven_h = breakeven_hours(g.best_spread_8h, phx.taker_fee, g.best_ref.taker_fee)
        prices = [q.price for q in refs if q.price]
        if prices and phx.price:
            g.basis = phx.price / statistics.median(prices) - 1
        if g.liquid and g.spread_8h is not None and abs(g.spread_8h) >= alert_spread_8h:
            g.flags.append("FUNDING")
        if g.liquid and g.basis is not None and abs(g.basis) >= alert_basis and _market_open(phx):
            g.flags.append("BASIS")
        gaps.append(g)
    return gaps


def _same_kind(q: Quote, phx: Quote) -> bool:
    if phx.kind in ("equities", "commodities", "fx"):
        return q.kind == phx.kind or (q.kind != "crypto" and phx.kind != "crypto")
    return q.kind == "crypto"


def _market_open(q: Quote) -> bool:
    """Equity/commodity perps keep trading when the stock market is closed; prices then drift from the reference
    on purpose, so basis gaps are only meaningful while the underlying market is open."""
    return q.kind == "crypto" or (q.status or "active") == "active"


def top_funding(gaps: list[Gap], n: int = 5, liquid_only: bool = True) -> list[Gap]:
    xs = [g for g in gaps if g.spread_8h is not None and (g.liquid or not liquid_only)]
    return sorted(xs, key=lambda g: -abs(g.spread_8h))[:n]


def top_basis(gaps: list[Gap], n: int = 3, liquid_only: bool = True) -> list[Gap]:
    xs = [g for g in gaps if g.basis is not None and (g.liquid or not liquid_only) and _market_open(g.phx)]
    return sorted(xs, key=lambda g: -abs(g.basis))[:n]


def phoenix_totals(quotes: list[Quote]) -> dict:
    phx = [q for q in quotes if q.venue == "phoenix"]
    by_kind: dict[str, int] = {}
    for q in phx:
        by_kind[q.kind] = by_kind.get(q.kind, 0) + 1
    return {
        "markets": len(phx),
        "oi_usd": sum(q.oi_usd or 0 for q in phx),
        "vol_usd": sum(q.vol_usd or 0 for q in phx),
        "by_kind": by_kind,
    }
