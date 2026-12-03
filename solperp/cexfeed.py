"""CEX reference prices and funding, read-only through ccxt (reuses the pre-hackathon `legacy.cex` provider).

Two calls per exchange per refresh: fetch_tickers (price, 24h volume) and fetch_funding_rates (all funding rates).
Exchanges that cannot return all funding rates in one call fall back to per-symbol calls, but only for the assets that
are listed on Phoenix (the radar never needs the rest).

Funding is normalised to 8 hours: many CEX perps charge every 4h or 1h (0.03 %/4h = 0.06 %/8h). When an exchange does
not say how often it charges, 8h is assumed and the quote is marked `funding_assumed` (shown as "≈" in messages).
"""
from __future__ import annotations

import asyncio
import logging
import time

from legacy.cex import ExchangeProvider, interval_hours, swap_quote_volume

from .model import Quote
from .symbols import cex_key, is_stable

log = logging.getLogger("cex")

DEFAULT_INTERVAL_H = {"binanceusdm": 8.0}      # Binance lists only symbols with a NON-default interval in fundingInfo


def _f(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v == v and abs(v) != float("inf") else None


def _interval_value_hours(v) -> float | None:
    v = _f(v)
    if v is None or v <= 0:
        return None
    if v >= 3600:            # seconds (Gate: funding_interval = 28800)
        h = v / 3600
    elif v >= 60:            # minutes (Bybit: fundingInterval = 480)
        h = v / 60
    else:                    # hours (MEXC collectCycle = 8, Bybit fundingIntervalHour = 4)
        h = v
    return h if 0.25 <= h <= 24 else None


def interval_from_row(row: dict) -> float | None:
    """Hours between funding payments, from whatever the exchange returned. None = unknown."""
    h = interval_hours(row.get("interval"))
    if h:
        return h
    info = row.get("info") if isinstance(row.get("info"), dict) else {}
    for k, v in info.items():
        kl = str(k).lower()
        if ("interval" in kl and "fund" in kl) or kl in ("collectcycle", "fundinginterval", "funding_interval"):
            h = _interval_value_hours(v)
            if h:
                return h
    a, b = _f(row.get("fundingTimestamp")), _f(row.get("nextFundingTimestamp"))
    if a is not None and b is not None and b > a:
        h = (b - a) / 3_600_000
        if h in (1, 2, 4, 8):
            return h
    return None


def funding_8h(rate, hours) -> float | None:
    r = _f(rate)
    if r is None or not hours:
        return None
    return r * 8.0 / hours


class CexFeed:
    def __init__(self, exchange_id: str, min_vol_usd: float = 200_000, intervals_ttl_s: float = 3600):
        self.venue = exchange_id
        self.p = ExchangeProvider(exchange_id)
        self.min_vol_usd = min_vol_usd
        self.loaded = False
        self.intervals: dict[str, float] = {}
        self._intervals_ts = 0.0
        self.intervals_ttl_s = intervals_ttl_s
        self.per_symbol_cache: dict[str, tuple[float, float | None, bool]] = {}

    async def _ensure(self):
        if not self.loaded:
            await self.p.load()
            self.loaded = True

    async def _load_intervals(self):
        ex = self.p.ex
        if not ex.has.get("fetchFundingIntervals") or time.time() - self._intervals_ts < self.intervals_ttl_s:
            return
        try:
            rows = await ex.fetch_funding_intervals()
            self.intervals = {s: h for s, r in (rows or {}).items() if (h := interval_hours((r or {}).get("interval")))}
            self._intervals_ts = time.time()
        except Exception as e:
            log.info("%s fetch_funding_intervals failed: %s", self.venue, e)

    async def _funding_bulk(self) -> dict[str, tuple[float | None, bool, float | None]]:
        """{symbol: (funding_8h, assumed, mark_price)}"""
        ex = self.p.ex
        if not ex.has.get("fetchFundingRates"):
            return {}
        await self._load_intervals()
        rows = await ex.fetch_funding_rates()
        out = {}
        for sym, r in (rows or {}).items():
            if sym not in self.p._symbols or not isinstance(r, dict):
                continue
            h = interval_from_row(r) or self.intervals.get(sym)
            assumed = False
            if not h:
                h = DEFAULT_INTERVAL_H.get(self.venue) if self._intervals_ts else None
                if not h:
                    h, assumed = 8.0, True
            out[sym] = (funding_8h(r.get("fundingRate"), h), assumed, _f(r.get("markPrice")))
        return out

    async def _funding_per_symbol(self, symbols: list[str]) -> dict[str, tuple[float | None, bool, float | None]]:
        sem = asyncio.Semaphore(4)
        now = time.time()
        out = {}

        async def one(sym):
            hit = self.per_symbol_cache.get(sym)
            if hit and now - hit[0] < 600:
                out[sym] = (hit[1], hit[2], None)
                return
            async with sem:
                try:
                    r = await self.p.ex.fetch_funding_rate(sym)
                except Exception:
                    return
            h = interval_from_row(r or {})
            assumed = h is None
            f8 = funding_8h((r or {}).get("fundingRate"), h or 8.0)
            self.per_symbol_cache[sym] = (now, f8, assumed)
            out[sym] = (f8, assumed, _f((r or {}).get("markPrice")))

        await asyncio.gather(*(one(s) for s in symbols))
        return out

    async def snapshot(self, wanted: set[str] | None = None) -> list[Quote]:
        await self._ensure()
        ex = self.p.ex
        tickers = await ex.fetch_tickers()
        base_rows = []
        for sym, t in (tickers or {}).items():
            if sym not in self.p._symbols:
                continue
            m = ex.markets.get(sym) or {}
            key, kind, scale = cex_key(str(m.get("base") or ""), m)
            if is_stable(key) or (wanted is not None and key not in wanted):
                continue
            vol = swap_quote_volume(self.venue, t, m)
            last = _f(t.get("last"))
            if not last or last <= 0 or not vol or vol < self.min_vol_usd:
                continue
            pct = _f(t.get("percentage"))
            base_rows.append((sym, key, kind, scale, last, vol, pct / 100 if pct is not None else None, _f(m.get("taker"))))

        try:
            funding = await self._funding_bulk()
        except Exception as e:
            log.info("%s bulk funding failed (%s); per-symbol fallback", self.venue, e)
            funding = {}
        missing = [r[0] for r in base_rows if r[0] not in funding]
        if missing and len(missing) <= 150:
            funding.update(await self._funding_per_symbol(missing))

        quotes = []
        for sym, key, kind, scale, last, vol, chg, taker in base_rows:
            f8, assumed, mark = funding.get(sym, (None, False, None))
            price = (mark or last) / scale
            quotes.append(Quote(venue=self.venue, key=key, symbol=sym, kind=kind, price=price, funding_8h=f8,
                                funding_assumed=assumed, vol_usd=vol, change_24h=chg, taker_fee=taker))
        return quotes

    async def close(self):
        try:
            await self.p.close()
        except Exception:
            pass
