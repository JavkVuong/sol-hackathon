"""Kalshi public market data (no key): one-touch crypto price contracts.

    GET https://api.elections.kalshi.com/trade-api/v2/events?series_ticker=KXSOLMINMON&status=open&with_nested_markets=true

Prices are dollars per $1 contract as strings (yes_bid_dollars / yes_ask_dollars); sizes and open interest are
contract counts as strings (*_fp). Read-only: this module never places orders.
"""
from __future__ import annotations

import asyncio
import logging
import time

from .odds import KALSHI_TOUCH_SERIES, Contract, parse_kalshi_events
from .phoenix import _get_json

log = logging.getLogger("kalshi")

API = "https://api.elections.kalshi.com/trade-api/v2"


def events_url(series: str) -> str:
    return f"{API}/events?series_ticker={series}&status=open&with_nested_markets=true"


class KalshiFeed:
    def __init__(self, ttl_s: float = 60):
        self.ttl_s = ttl_s
        self._cache: dict[str, tuple[float, list[Contract]]] = {}

    @staticmethod
    def assets() -> list[str]:
        return sorted(KALSHI_TOUCH_SERIES)

    async def contracts(self, asset: str) -> list[Contract]:
        asset = asset.upper()
        hit = self._cache.get(asset)
        if hit and time.time() - hit[0] < self.ttl_s:
            return hit[1]
        out: list[Contract] = []
        for direction, series_list in KALSHI_TOUCH_SERIES.get(asset, {}).items():
            for series in series_list:
                try:
                    payload = await asyncio.to_thread(_get_json, events_url(series))
                except Exception as e:                    # one missing series should not hide the others
                    log.warning("kalshi %s failed: %s", series, e)
                    continue
                out.extend(parse_kalshi_events(payload, asset, direction))
        self._cache[asset] = (time.time(), out)
        return out
