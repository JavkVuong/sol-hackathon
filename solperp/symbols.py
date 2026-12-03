"""Map every venue's symbol onto one canonical key so the same asset can be compared across venues."""
from __future__ import annotations

import re

from legacy.symbols import STABLE, classify

_NUM_PREFIX = re.compile(r"^(1000000|100000|10000|1000|1M)(?=[A-Z])")
_SCALE = {"1000000": 1_000_000, "100000": 100_000, "10000": 10_000, "1000": 1000, "1M": 1_000_000}

# Phoenix (and Hyperliquid) name some markets differently from CEXs. Value = the key CEX tickers use.
ALIASES = {
    "GOLD": "XAU",
    "SILVER": "XAG",
    "WTIOIL": "WTI",
    "USOIL": "WTI",
    "CL": "WTI",
    "SKHY": "SKHYNIX",
}


def split_scale(raw: str) -> tuple[str, int]:
    """'kBONK' -> ('BONK', 1000); '1000PEPE' -> ('PEPE', 1000); 'SOL' -> ('SOL', 1).

    Phoenix and Hyperliquid write 1000x contracts with a lowercase 'k'; CEXs use a numeric prefix.
    The price of such a contract is the price of 1000 units, so callers divide prices by the scale."""
    s = str(raw or "").strip()
    if len(s) > 1 and s[0] == "k" and s[1:].isupper():
        return s[1:].upper(), 1000
    up = s.upper()
    m = _NUM_PREFIX.match(up)
    if m:
        return up[m.end():], _SCALE[m.group(1)]
    return up, 1


def canonical(raw: str) -> tuple[str, int]:
    base, scale = split_scale(raw)
    return ALIASES.get(base, base), scale


def cex_key(raw_base: str, market: dict | None = None) -> tuple[str, str, int]:
    """CEX base -> (key, kind, scale). Stock/ETF/commodity perps are recognised with the pre-hackathon classifier
    (NVDASTOCK, TSLAX, MEXC 'NVIDIA' -> NVDA ...)."""
    base, scale = split_scale(raw_base)
    kind, tick, _sector = classify(base, market)
    if kind == "stock":
        key = ALIASES.get(tick, tick)
        if key in {"XAU", "XAG", "WTI", "COPPER", "BRENT", "NATGAS", "XPT", "XPD"}:
            return key, "commodities", scale
        return key, "equities", scale
    return ALIASES.get(base, base), "crypto", scale


def is_stable(key: str) -> bool:
    return key in STABLE
