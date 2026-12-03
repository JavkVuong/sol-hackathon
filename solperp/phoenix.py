"""Phoenix — Solana-native perpetual futures (https://phoenix.trade), read-only public API.

Endpoints (no key needed):
  GET https://perp-api.phoenix.trade/v1/markets/stats/latest   live stats for every market
  GET https://perp-api.phoenix.trade/v1/view/exchange/markets  market config + metadata (asset class, fees, status)

Units, checked against live data on 3 Dec 2026 (the docs do not state them):
- current_funding_rate is PERCENT per hour. Proof: annualized_funding_rate == current * 24 * 365 (BTC: 0.0012549 * 8760
  = 10.99) and eight_hour_funding_rate == current * 8; BTC's 0.01 %/8h matches the usual CEX baseline and Hyperliquid's
  0.0000125 /h fraction (= 0.00125 %/h) for the same hour.
- open_interest is in BASE units of the market symbol (BTC OI 51.02 x $59,370 = $3.0M; protocol total ~$15M).
- takerFee / makerFee in the market config are FRACTIONS (0.00035 = 3.5 bps), not percent.
- funding settles hourly (fundingIntervalSeconds = 3600). Positive funding = longs pay shorts.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from urllib.request import Request, urlopen

from .model import Quote
from .symbols import canonical

log = logging.getLogger("phoenix")

API = "https://perp-api.phoenix.trade"
STATS_URL = API + "/v1/markets/stats/latest"
MARKETS_URL = API + "/v1/view/exchange/markets"
MAX_BYTES = 8_000_000


def _get_json(url: str, timeout: float = 15):
    req = Request(url, headers={"User-Agent": "solana-perps-radar/0.1", "Accept": "application/json"})
    with urlopen(req, timeout=timeout) as r:
        return json.loads(r.read(MAX_BYTES).decode())


def _f(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v == v and abs(v) != float("inf") else None


def parse_markets(rows) -> dict[str, dict]:
    """Market config list -> {symbol: meta}. Only fields the radar needs."""
    out = {}
    for m in rows if isinstance(rows, list) else []:
        sym = m.get("symbol")
        if not sym:
            continue
        md = m.get("metadata") or {}
        cm = m.get("commodityMetadata") or {}
        tags = [str(t) for t in (md.get("classifications") or [])]
        kind = md.get("assetClass") or ("fx" if "fx" in tags else None) or "other"
        tiers = m.get("leverageTiers") or []
        out[sym] = {
            "kind": kind,
            "status": cm.get("status") or m.get("marketStatus"),
            "market_status": m.get("marketStatus"),
            "taker_fee": _f(m.get("takerFee")),
            "maker_fee": _f(m.get("makerFee")),
            "max_leverage": _f(tiers[0].get("maxLeverage")) if tiers and isinstance(tiers[0], dict) else None,
            "name": md.get("name") or m.get("displayName"),
            "coingecko_id": md.get("coinGeckoId"),
            "tags": tags,
        }
    return out


def parse_stats(payload) -> list[dict]:
    rows = payload.get("markets") if isinstance(payload, dict) else payload
    return [r for r in rows or [] if isinstance(r, dict) and r.get("symbol")]


def to_quotes(stats: list[dict], meta: dict[str, dict]) -> list[Quote]:
    quotes = []
    for r in stats:
        sym = r["symbol"]
        key, scale = canonical(sym)
        md = meta.get(sym, {})
        mark, oracle, prev = _f(r.get("mark_price")), _f(r.get("oracle_price")), _f(r.get("prev_day_mark_price"))
        if not mark or mark <= 0:
            continue
        f8 = _f(r.get("eight_hour_funding_rate"))
        if f8 is None:
            cur = _f(r.get("current_funding_rate"))
            f8 = cur * 8 if cur is not None else None
        oi = _f(r.get("open_interest"))
        if md.get("market_status") not in (None, "active", "postOnly"):
            continue
        quotes.append(Quote(
            venue="phoenix", key=key, symbol=sym, kind=md.get("kind") or "crypto",
            price=mark / scale, oracle=(oracle / scale) if oracle else None,
            funding_8h=f8 / 100 if f8 is not None else None,          # percent -> fraction
            oi_usd=oi * mark if oi is not None else None,
            vol_usd=_f(r.get("day_volume_usd")),
            change_24h=(mark / prev - 1) if prev else None,
            taker_fee=md.get("taker_fee"), status=md.get("status"), name=md.get("name"), tags=md.get("tags") or [],
        ))
    return quotes


def candles_url(symbol: str, timeframe: str = "1h", limit: int = 336) -> str:
    return f"{API}/v1/candles/{symbol}?timeframe={timeframe}&limit={int(limit)}"


def trader_state_url(authority: str, pda_index: int = 0) -> str:
    return f"{API}/v1/trader/state/{authority}?traderPdaIndex={int(pda_index)}"


async def fetch_candles(symbol: str, timeframe: str = "1h", limit: int = 336):
    """Raw Phoenix candles (list of dicts, mark OHLC, ms timestamps). Public, no key."""
    return await asyncio.to_thread(_get_json, candles_url(symbol, timeframe, limit))


async def fetch_marks() -> dict[str, float]:
    """Live mark price per Phoenix symbol, from the stats endpoint."""
    out = {}
    for r in parse_stats(await asyncio.to_thread(_get_json, STATS_URL)):
        m = _f(r.get("mark_price"))
        if m and m > 0:
            out[r["symbol"]] = m
    return out


async def fetch_trader_state(authority: str, pda_index: int = 0):
    """Raw Phoenix trader state for a wallet (positions + margin incl. liquidationPrice). Public, no key."""
    return await asyncio.to_thread(_get_json, trader_state_url(authority, pda_index))


class PhoenixFeed:
    venue = "phoenix"

    def __init__(self, meta_ttl_s: float = 3600):
        self.meta: dict[str, dict] = {}
        self._meta_ts = 0.0
        self.meta_ttl_s = meta_ttl_s

    async def snapshot(self, wanted=None) -> list[Quote]:
        if not self.meta or time.time() - self._meta_ts > self.meta_ttl_s:
            try:
                self.meta = parse_markets(await asyncio.to_thread(_get_json, MARKETS_URL))
                self._meta_ts = time.time()
            except Exception as e:                       # stats still work without metadata; fees/asset class missing
                log.warning("phoenix markets config failed: %s", e)
        stats = parse_stats(await asyncio.to_thread(_get_json, STATS_URL))
        return to_quotes(stats, self.meta)

    async def close(self):
        pass
