"""Hyperliquid — the largest on-chain perp venue, used as a second on-chain reference next to CEXs.

POST https://api.hyperliquid.xyz/info {"type": "metaAndAssetCtxs"} -> [meta, assetCtxs] (one call, every market).
Units (live check 3 Dec 2026): `funding` is a FRACTION per hour (BTC 0.0000125 = 0.00125 %/h), `openInterest` is in
base units, `dayNtlVlm` is USD. 1000x markets use a 'k' prefix (kBONK), like Phoenix.
"""
from __future__ import annotations

import asyncio
import json
from urllib.request import Request, urlopen

from .model import Quote
from .symbols import canonical

URL = "https://api.hyperliquid.xyz/info"


def _post(payload, timeout: float = 15):
    req = Request(URL, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json",
                                                                   "User-Agent": "solana-perps-radar/0.1"})
    with urlopen(req, timeout=timeout) as r:
        return json.loads(r.read(8_000_000).decode())


def _f(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v == v and abs(v) != float("inf") else None


HL_TAKER_FEE = 0.00045      # base tier taker fee (4.5 bps); used only for the fee-aware break-even estimate


def to_quotes(payload) -> list[Quote]:
    try:
        meta, ctxs = payload[0], payload[1]
        universe = meta.get("universe") or []
    except (TypeError, IndexError, AttributeError):
        return []
    out = []
    for a, c in zip(universe, ctxs):
        if not isinstance(a, dict) or not isinstance(c, dict) or a.get("isDelisted"):
            continue
        name = a.get("name") or ""
        key, scale = canonical(name)
        mark = _f(c.get("markPx"))
        if not mark or mark <= 0:
            continue
        fund, oi, prev, oracle = _f(c.get("funding")), _f(c.get("openInterest")), _f(c.get("prevDayPx")), _f(c.get("oraclePx"))
        out.append(Quote(
            venue="hyperliquid", key=key, symbol=name, kind="crypto",
            price=mark / scale, oracle=(oracle / scale) if oracle else None,
            funding_8h=fund * 8 if fund is not None else None,
            oi_usd=oi * mark if oi is not None else None, vol_usd=_f(c.get("dayNtlVlm")),
            change_24h=(mark / prev - 1) if prev else None, taker_fee=HL_TAKER_FEE,
        ))
    return out


class HyperliquidFeed:
    venue = "hyperliquid"

    async def snapshot(self, wanted=None) -> list[Quote]:
        return to_quotes(await asyncio.to_thread(_post, {"type": "metaAndAssetCtxs"}))

    async def close(self):
        pass
