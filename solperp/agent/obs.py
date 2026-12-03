"""Compact per-asset observation the agent works on. Built from a live `Gap`, stored as one SQLite row, and rebuilt
from that row for replays, so live trading and replays run the exact same code on the exact same numbers."""
from __future__ import annotations

import json
from dataclasses import dataclass

DEFAULT_FEE = 0.0005                 # taker fee assumed when a venue does not report one (5 bps)
MAX_REFS = 4                         # reference venues kept per asset (highest volume first)


@dataclass(frozen=True)
class Leg:
    venue: str
    price: float | None
    funding_8h: float | None
    fee: float | None = None
    assumed: bool = False            # funding interval was not reported by the venue, 8h assumed

    @property
    def fee_or_default(self) -> float:
        return DEFAULT_FEE if self.fee is None else self.fee


@dataclass(frozen=True)
class Obs:
    key: str
    symbol: str
    kind: str
    status: str | None
    liquid: bool
    oi_usd: float
    vol_usd: float
    gap_8h: float | None             # Phoenix funding minus CEX median, per 8h (the number the alerts use)
    phx: Leg
    refs: tuple[Leg, ...] = ()

    @property
    def market_open(self) -> bool:
        return self.kind == "crypto" or (self.status or "active") == "active"

    def ref(self, venue: str) -> Leg | None:
        return next((r for r in self.refs if r.venue == venue), None)

    @classmethod
    def from_gap(cls, g) -> "Obs":
        q = g.phx
        refs = tuple(Leg(r.venue, r.price, r.funding_8h, r.taker_fee, bool(r.funding_assumed)) for r in g.refs[:MAX_REFS])
        return cls(key=g.key, symbol=q.symbol, kind=q.kind, status=q.status, liquid=bool(g.liquid),
                   oi_usd=float(q.oi_usd or 0), vol_usd=float(q.vol_usd or 0), gap_8h=g.spread_8h,
                   phx=Leg("phoenix", q.price, q.funding_8h, q.taker_fee), refs=refs)

    def to_json(self) -> str:
        return json.dumps({"s": self.symbol, "k": self.kind, "st": self.status, "l": int(self.liquid), "oi": self.oi_usd,
                           "v": self.vol_usd, "g": self.gap_8h, "p": _leg_row(self.phx),
                           "r": [_leg_row(r) for r in self.refs]}, separators=(",", ":"))

    @classmethod
    def from_json(cls, key: str, text: str) -> "Obs":
        d = json.loads(text)
        return cls(key=key, symbol=d["s"], kind=d["k"], status=d["st"], liquid=bool(d["l"]), oi_usd=d["oi"],
                   vol_usd=d["v"], gap_8h=d["g"], phx=_leg_from(d["p"]), refs=tuple(_leg_from(r) for r in d["r"]))


def _leg_row(x: Leg) -> list:
    return [x.venue, x.price, x.funding_8h, x.fee, int(x.assumed)]


def _leg_from(r: list) -> Leg:
    return Leg(r[0], r[1], r[2], r[3], bool(r[4]))


def worth_recording(g) -> bool:
    """Liquid Phoenix markets with a measurable funding gap. Thin or unmatched markets are never traded."""
    return bool(g.liquid and g.refs and g.spread_8h is not None and g.phx.funding_8h is not None and g.phx.price)
