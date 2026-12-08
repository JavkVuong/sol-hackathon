"""Perp Odds and Liquidation Cover — Phoenix perps meet Kalshi prediction markets.

Kalshi lists one-touch contracts on crypto prices, e.g. "How low will SOL get in December?". A "Below $60" contract
pays $1 if SOL trades below $60 at ANY time before the deadline, and $0 otherwise. Its price is the market's
probability of that touch.

That is the same event that liquidates a leveraged long (or, for "How high…", a short). So the same contracts can be
read two ways:

1. Perp Odds: what does Phoenix's own volatility say the touch probability should be, and how far is Kalshi from it?
   Inverting Kalshi's price also gives the volatility the prediction market is pricing ("Kalshi vol").
2. Liquidation cover: pick the contract that must pay before a position can be liquidated, size it to the margin at
   risk, and show what that cover costs.

Model: the perp price follows a driftless geometric Brownian motion (no view on direction). For a barrier B below
the spot S, with x = ln(B/S), volatility s and time T in years:
    P(min <= B) = N((x + s²T/2) / (s√T)) + (S/B) · N((x - s²T/2) / (s√T))
and the mirror formula for a barrier above. Checked against a 20,000-path simulation (tests/test_odds.py).

Kalshi settlement detail that matters for cover (from the contract's own rules, 3 Dec 2026): each minute Kalshi takes
a trimmed mean of CF Benchmarks' SOLUSD_RTI (top and bottom 20% removed), and the contract resolves Yes if any minute's
value is beyond the strike. A short wick on Phoenix can therefore liquidate a position without triggering the
contract. The cover picker keeps a buffer between the liquidation price and the strike for that reason.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from datetime import datetime

HOURS_PER_YEAR = 24 * 365
KALSHI_FEE_RATE = 0.07           # Kalshi general trading fee: roundup(0.07 x C x P x (1-P)), schedule of 7 Jul 2026

# One-touch series per asset (Kalshi tickers checked against /trade-api/v2/series on 3 Dec 2026).
# "down" = "How low will X get" (strike_type "less"); "up" = "How high will X get" (strike_type "greater").
KALSHI_TOUCH_SERIES: dict[str, dict[str, list[str]]] = {
    "BTC": {"down": ["KXBTCMINMON", "KXBTXMINW"], "up": ["KXBTCMAXMON", "KXBTCMAXW"]},
    "ETH": {"down": ["KXETHMINMON"], "up": ["KXETHMAXMON"]},
    "SOL": {"down": ["KXSOLMINMON"], "up": ["KXSOLMAXMON"]},
    "XRP": {"down": ["KXXRPMINMON"], "up": ["KXXRPMAXMON"]},
    "DOGE": {"down": ["KXDOGEMINMON"], "up": ["KXDOGEMAXMON"]},
    "BNB": {"down": ["KXBNBMINMON"], "up": ["KXBNBMAXMON"]},
    "HYPE": {"down": ["KXHYPEMINMON"], "up": ["KXHYPEMAXMON"]},
    "ZEC": {"down": ["KXZECMINMON"], "up": ["KXZECMAXMON"]},
    "NEAR": {"down": ["KXNEARMINMON"], "up": ["KXNEARMAXMON"]},
    "TON": {"down": ["KXTONMINMON"], "up": ["KXTONMAXMON"]},
}


# ---------------------------------------------------------------- math

def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def p_touch(spot: float, barrier: float, vol: float, years: float) -> float:
    """Probability that a driftless GBM starting at `spot` touches `barrier` within `years`."""
    if spot <= 0 or barrier <= 0:
        raise ValueError("prices must be positive")
    if barrier == spot:
        return 1.0
    if years <= 0 or vol <= 0:
        return 0.0
    v = vol * math.sqrt(years)
    half = vol * vol * years / 2
    x = math.log(barrier / spot)
    if barrier < spot:                                   # down-touch
        p = norm_cdf((x + half) / v) + (spot / barrier) * norm_cdf((x - half) / v)
    else:                                                # up-touch
        p = norm_cdf((-x - half) / v) + (spot / barrier) * norm_cdf((-x + half) / v)
    return min(1.0, max(0.0, p))


def implied_vol(prob: float, spot: float, barrier: float, years: float,
                lo: float = 0.01, hi: float = 10.0, iters: int = 80) -> float | None:
    """Volatility at which the touch probability equals `prob` (bisection; touch prob rises with vol)."""
    if prob is None or not 0.0 < prob < 1.0 or years <= 0 or barrier == spot:
        return None
    if p_touch(spot, barrier, lo, years) > prob or p_touch(spot, barrier, hi, years) < prob:
        return None
    for _ in range(iters):
        mid = (lo + hi) / 2
        if p_touch(spot, barrier, mid, years) < prob:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def kalshi_fee(contracts: int, price: float) -> float:
    """Kalshi taker fee in dollars for `contracts` at `price` (0..1), rounded up to the cent."""
    raw = KALSHI_FEE_RATE * contracts * price * (1 - price)
    return math.ceil(round(raw * 100, 6)) / 100


# ---------------------------------------------------------------- Phoenix candles

@dataclass
class Candle:
    t: float          # unix seconds (start of the bar)
    high: float
    low: float
    close: float


def parse_candles(rows) -> list[Candle]:
    """Phoenix /v1/candles/{symbol} rows (dicts with ms `time` and mark OHLC) or compact [t, high, low, close]."""
    out = []
    for r in rows or []:
        try:
            if isinstance(r, dict):
                t = float(r["time"]) / 1000.0
                h = float(r.get("markHigh", r.get("high")))
                lo = float(r.get("markLow", r.get("low")))
                c = float(r.get("markClose", r.get("close")))
            else:
                t, h, lo, c = (float(v) for v in r[:4])
        except (KeyError, TypeError, ValueError):
            continue
        if h > 0 and lo > 0 and c > 0:
            out.append(Candle(t, h, lo, c))
    out.sort(key=lambda c: c.t)
    return out


def realized_vol(candles: list[Candle], bar_hours: float = 1.0, last_n: int = 168) -> float | None:
    """Annualized close-to-close volatility of the last `last_n` bars."""
    closes = [c.close for c in candles[-(last_n + 1):]]
    if len(closes) < 24:
        return None
    rets = [math.log(b / a) for a, b in zip(closes, closes[1:])]
    m = sum(rets) / len(rets)
    var = sum((r - m) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(var) * math.sqrt(HOURS_PER_YEAR / bar_hours)


def extremes_since(candles: list[Candle], since_ts: float) -> tuple[float | None, float | None]:
    """Lowest low and highest high on Phoenix since `since_ts` (bars that started at or after it)."""
    sel = [c for c in candles if c.t >= since_ts - 3600]
    if not sel:
        return None, None
    return min(c.low for c in sel), max(c.high for c in sel)


# ---------------------------------------------------------------- Kalshi contracts

def _iso(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _num(x) -> float | None:
    """Float from a number, a numeric string, or Phoenix's {"decimals", "ui", "value"} object."""
    if isinstance(x, dict):
        if x.get("ui") is not None:
            x = x["ui"]
        elif x.get("value") is not None and x.get("decimals") is not None:
            try:
                return float(x["value"]) / 10 ** int(x["decimals"])
            except (TypeError, ValueError):
                return None
        else:
            return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v == v else None


@dataclass
class Contract:
    ticker: str
    event_ticker: str
    title: str
    asset: str
    direction: str               # "down" (pays if price ever below strike) | "up" (ever above)
    strike: float
    bid: float | None            # dollars per $1 contract
    ask: float | None
    ask_size: float | None       # contracts offered at the ask
    open_interest: float | None
    open_ts: float | None
    close_ts: float | None

    @property
    def mid(self) -> float | None:
        if self.bid is not None and self.ask is not None and self.ask > 0:
            return (self.bid + self.ask) / 2
        return self.ask if self.ask else self.bid

    @property
    def url(self) -> str:
        return f"https://kalshi.com/markets/{self.event_ticker.split('-')[0].lower()}"


def parse_kalshi_events(payload, asset: str, direction: str) -> list[Contract]:
    """Kalshi /trade-api/v2/events?with_nested_markets=true -> one-touch contracts for `asset`."""
    want = "less" if direction == "down" else "greater"
    out = []
    for e in (payload or {}).get("events") or []:
        for m in e.get("markets") or []:
            if m.get("strike_type") != want or m.get("status") not in (None, "active", "open"):
                continue
            strike = _num(m.get("cap_strike") if want == "less" else m.get("floor_strike"))
            if not strike or strike <= 0:
                continue
            out.append(Contract(
                ticker=m.get("ticker", ""), event_ticker=e.get("event_ticker", ""), title=e.get("title", ""),
                asset=asset, direction=direction, strike=strike,
                bid=_num(m.get("yes_bid_dollars")), ask=_num(m.get("yes_ask_dollars")),
                ask_size=_num(m.get("yes_ask_size_fp")), open_interest=_num(m.get("open_interest_fp")),
                open_ts=_iso(m.get("open_time")), close_ts=_iso(m.get("close_time")),
            ))
    return out


# ---------------------------------------------------------------- Perp Odds

@dataclass
class OddsRow:
    c: Contract
    years: float
    model_p: float | None        # touch probability implied by Phoenix price + Phoenix realized vol
    kalshi_vol: float | None     # volatility Kalshi's mid price implies
    touched: bool                # Phoenix already traded through the strike since the contract opened

    @property
    def gap(self) -> float | None:
        """Kalshi mid minus perp-model probability, in probability points (0.10 = 10 points)."""
        if self.touched or self.model_p is None or self.c.mid is None:
            return None
        return self.c.mid - self.model_p


@dataclass
class OddsBoard:
    asset: str
    spot: float
    vol: float | None
    rows: list[OddsRow] = field(default_factory=list)
    ts: float = field(default_factory=time.time)

    def side(self, direction: str) -> list[OddsRow]:
        rows = [r for r in self.rows if r.c.direction == direction]
        return sorted(rows, key=lambda r: r.c.strike, reverse=(direction == "down"))

    def fear(self) -> float | None:
        """Median Kalshi vol / Phoenix realized vol over untouched strikes (>1 = prediction market prices more risk)."""
        ks = sorted(r.kalshi_vol for r in self.rows if r.kalshi_vol and not r.touched)
        if not ks or not self.vol:
            return None
        return ks[len(ks) // 2] / self.vol


def build_board(asset: str, spot: float, candles: list[Candle], contracts: list[Contract],
                now: float | None = None, vol: float | None = None) -> OddsBoard:
    now = time.time() if now is None else now
    vol = vol if vol is not None else realized_vol(candles)
    board = OddsBoard(asset=asset, spot=spot, vol=vol, ts=now)
    for c in contracts:
        if not c.close_ts or c.close_ts <= now:
            continue
        years = (c.close_ts - now) / (HOURS_PER_YEAR * 3600)
        lo, hi = extremes_since(candles, c.open_ts or now)
        touched = (c.direction == "down" and (spot <= c.strike or (lo is not None and lo <= c.strike))) or \
                  (c.direction == "up" and (spot >= c.strike or (hi is not None and hi >= c.strike)))
        model = None if touched or not vol else p_touch(spot, c.strike, vol, years)
        kv = None if touched else implied_vol(c.mid, spot, c.strike, years)
        board.rows.append(OddsRow(c=c, years=years, model_p=model, kalshi_vol=kv, touched=touched))
    return board


# ---------------------------------------------------------------- Liquidation cover

@dataclass
class Position:
    asset: str
    side: str                    # "long" | "short"
    entry: float
    notional_usd: float
    margin_usd: float            # what is lost if the position is liquidated
    liq_price: float
    liq_is_estimate: bool = True
    source: str = "manual"       # "manual" or "wallet <pubkey>"
    cross: bool = False          # cross margin: the liquidation price depends on the whole account


def estimate_liq(entry: float, side: str, leverage: float, maint: float = 0.005) -> float:
    """Isolated-margin liquidation estimate: loss reaches initial margin minus maintenance margin."""
    if leverage <= 1:
        return 0.0 if side == "long" else float("inf")
    move = 1 / leverage - maint
    return entry * (1 - move) if side == "long" else entry * (1 + move)


def manual_position(asset: str, side: str, entry: float, leverage: float, margin_usd: float,
                    maint: float = 0.005) -> Position:
    side = side.lower()
    if side not in ("long", "short"):
        raise ValueError("side must be long or short")
    if entry <= 0 or leverage <= 0 or margin_usd <= 0:
        raise ValueError("entry, leverage and margin must be positive")
    return Position(asset=asset.upper(), side=side, entry=entry, notional_usd=margin_usd * leverage,
                    margin_usd=margin_usd, liq_price=estimate_liq(entry, side, leverage, maint))


@dataclass
class Cover:
    pos: Position
    row: OddsRow
    contracts: int
    cost: float                  # contracts x ask
    fee: float
    payout: float                # $1 per contract if the strike is touched
    fair_cost: float | None      # what the perp model says the same cover is worth
    thin: bool                   # fewer contracts offered at the ask than needed
    liq_p: float | None = None   # Phoenix-vol model: probability of touching the exact liquidation price in the window

    @property
    def total(self) -> float:
        return self.cost + self.fee


def max_leverage_for(strike: float, entry: float, side: str, buffer: float = 0.01, maint: float = 0.005) -> float:
    """Highest isolated leverage whose estimated liquidation stays `buffer` beyond `strike` (so the cover still pays
    first). Inverse of estimate_liq."""
    if side == "long":
        move = 1 - strike / ((1 + buffer) * entry)
    else:
        move = strike / ((1 - buffer) * entry) - 1
    return 1 / (move + maint) if move + maint > 0 else float("inf")


def _too_close_reason(pos: Position, board: OddsBoard, rows: list[OddsRow], buffer: float) -> str:
    from .fmt import price                               # local import: fmt imports nothing from here at load time
    head = ("No cover fits: every Kalshi strike between today's price and your liquidation price has already been "
            "crossed, or none exists.")
    if pos.side == "long":
        open_ = [r.c.strike for r in rows if r.c.strike < board.spot]
        k = max(open_) if open_ else None
        limit = k / (1 + buffer) if k else None
        word = "below"
    else:
        open_ = [r.c.strike for r in rows if r.c.strike > board.spot]
        k = min(open_) if open_ else None
        limit = k / (1 - buffer) if k else None
        word = "above"
    if k is None:
        return head
    if pos.liq_is_estimate:
        lev = max_leverage_for(k, pos.entry, pos.side, buffer)
        if lev > 1:
            return (f"{head} The nearest open contract is Kalshi {word} {price(k)}. At up to {lev:.1f}× from the same "
                    f"entry, your liquidation would sit beyond it and the cover would work.")
    return (f"{head} The nearest open contract is Kalshi {word} {price(k)}. Add margin until your liquidation price is "
            f"{word} {price(limit)} and the cover will work.")


def pick_cover(pos: Position, board: OddsBoard, buffer: float = 0.01) -> tuple[Cover | None, str]:
    """Contract that pays no later than the liquidation: for a long, the lowest 'below' strike that is still at least
    `buffer` above the liquidation price (Kalshi's smoothed index needs some room); mirror for a short.
    Returns (cover, reason-if-none)."""
    direction = "down" if pos.side == "long" else "up"
    rows = [r for r in board.rows if r.c.direction == direction and not r.touched and r.c.ask]
    if not rows:
        return None, f"No open Kalshi one-touch contracts on {pos.asset} in that direction."
    if pos.side == "long":
        ok = [r for r in rows if r.c.strike >= pos.liq_price * (1 + buffer) and r.c.strike < board.spot]
        ok.sort(key=lambda r: r.c.strike)                     # lowest qualifying strike = cheapest
    else:
        ok = [r for r in rows if r.c.strike <= pos.liq_price * (1 - buffer) and r.c.strike > board.spot]
        ok.sort(key=lambda r: -r.c.strike)
    if not ok:
        return None, _too_close_reason(pos, board, rows, buffer)
    r = ok[0]
    n = max(1, math.ceil(pos.margin_usd))                    # $1 payout per contract -> cover the margin at risk
    ask = r.c.ask or 0.0
    liq_p = p_touch(board.spot, pos.liq_price, board.vol, r.years) if board.vol and pos.liq_price > 0 else None
    return Cover(pos=pos, row=r, contracts=n, cost=n * ask, fee=kalshi_fee(n, ask), payout=float(n),
                 fair_cost=(n * r.model_p) if r.model_p is not None else None,
                 thin=(r.c.ask_size is not None and r.c.ask_size < n), liq_p=liq_p), ""


# ---------------------------------------------------------------- Phoenix trader state (wallet mode)

def parse_trader_state(payload, asset: str | None = None) -> list[Position]:
    """Phoenix GET /v1/trader/state/{authority} -> open positions with Phoenix's own liquidation price.

    Checked against a live wallet on 3 Dec 2026: margin numbers arrive as {"decimals", "ui", "value"} objects (the
    published schema says strings; both are accepted), and liquidationPrice is -1 when Phoenix cannot compute one.
    Loss if liquidated = position size x |liquidation price - entry|. On the cross account (index 0) that can be far
    more than the position's own initial margin, because the whole account backs it."""
    out: list[Position] = []
    snap = (payload or {}).get("snapshot") or {}
    authority = (payload or {}).get("authority") or ""
    for sub in snap.get("subaccounts") or []:
        margin = sub.get("margin") or {}
        mpos = margin.get("positions") or {}
        for p in sub.get("positions") or []:
            sym = p.get("symbol")
            lots = _num(p.get("basePositionLots"))
            entry = _num(p.get("entryPriceUsd"))
            if not sym or not lots or not entry:
                continue
            if asset and sym.upper() != asset.upper():
                continue
            m = mpos.get(sym) or {}
            liq = _num(m.get("liquidationPrice"))
            value = abs(_num(m.get("positionValue")) or 0.0)
            if not liq or liq <= 0 or not value:
                continue                                      # Phoenix could not compute a boundary (-1)
            size = value / entry                              # base units (positionValue is at mark; entry is close)
            loss = size * abs(liq - entry)
            if loss <= 0:
                continue
            out.append(Position(asset=sym.upper(), side="long" if lots > 0 else "short", entry=entry,
                                notional_usd=value, margin_usd=loss, liq_price=liq, liq_is_estimate=False,
                                source=f"wallet {authority[:4]}…{authority[-4:]}",
                                cross=(sub.get("subaccountIndex") or 0) == 0))
    return out
