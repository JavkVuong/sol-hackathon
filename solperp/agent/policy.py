"""The agent's trading rules. Every number the learner may change lives in `Policy`, and `BOUNDS` keeps the learner
inside a sane range whatever the data says."""
from __future__ import annotations

from dataclasses import asdict, dataclass, fields, replace

from ..fmt import f8, hours, usd
from .obs import Leg, Obs


@dataclass(frozen=True)
class Policy:
    # entry
    entry_spread_8h: float = 0.0003     # |Phoenix − CEX median| funding gap per 8h; starts equal to the alert level
    max_breakeven_h: float = 240        # skip gaps whose round-trip costs take longer to earn back at today's rate
    min_oi_usd: float = 25_000          # Phoenix open interest floor
    confirm_n: int = 1                  # the gap must qualify on N consecutive checks (1 = enter on the first)
    skip_after_hours: bool = False      # skip stock/commodity perps while their real market is closed
    # exit
    exit_spread_8h: float = 0.00005     # close when the funding we collect falls below this per 8h (or flips sign)
    max_hold_h: float = 72
    stop_loss: float = 0.01             # close when net P&L after exit costs falls below −1% of notional
    # fixed (never learned)
    notional_usd: float = 1000
    slippage_bps: float = 3             # per fill, per leg, on top of the venues' taker fees
    max_open: int = 10
    reentry_h: float = 1.0              # wait after closing before trading the same asset again

    @classmethod
    def from_settings(cls, s) -> "Policy":
        return cls(entry_spread_8h=s.alert_spread_8h, min_oi_usd=s.min_oi_usd, notional_usd=s.paper_notional_usd,
                   slippage_bps=s.paper_slippage_bps, max_open=s.agent_max_open)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict, base: "Policy | None" = None) -> "Policy":
        known = {f.name for f in fields(cls)}
        return replace(base or cls(), **{k: v for k, v in d.items() if k in known})

    def learned(self) -> dict:
        return {k: getattr(self, k) for k in BOUNDS}

    def with_fixed_from(self, other: "Policy") -> "Policy":
        """Keep this policy's learned values, take the fixed ones (size, slippage, limits) from `other`."""
        return replace(other, **self.learned())


BOUNDS: dict[str, tuple] = {
    "entry_spread_8h": (0.0001, 0.003),
    "max_breakeven_h": (6, 240),
    "min_oi_usd": (25_000, 5_000_000),
    "confirm_n": (1, 6),
    "skip_after_hours": (False, True),
    "exit_spread_8h": (0.0, 0.0005),
    "max_hold_h": (6, 168),
    "stop_loss": (0.003, 0.03),
}


STEP = {"entry_spread_8h": 1e-6, "max_breakeven_h": 0.5, "min_oi_usd": 1000, "confirm_n": 1, "exit_spread_8h": 1e-6,
        "max_hold_h": 0.5, "stop_loss": 1e-4}


def with_value(p: Policy, name: str, value) -> Policy:
    """Set one learned rule, clamped to its bounds and rounded to a readable step."""
    lo, hi = BOUNDS[name]
    if isinstance(lo, bool):
        return replace(p, **{name: bool(value)})
    step = STEP[name]
    v = min(max(round(value / step) * step, lo), hi)
    v = int(v) if name in ("confirm_n", "min_oi_usd") else round(v, 6)
    return replace(p, **{name: v})


def round_trip_cost(phx: Leg, ref: Leg, slippage_bps: float) -> float:
    """Open and close both legs with taker orders: fees on 4 fills plus slippage on 4 fills, as a fraction of notional."""
    return 2 * (phx.fee_or_default + ref.fee_or_default) + 4 * slippage_bps / 1e4


@dataclass
class Signal:
    ok: bool
    why: tuple = ()                 # refusal code and its numbers; turned into words only when someone reads it
    ref: Leg | None = None
    direction: int = 0              # +1 = short Phoenix / long ref, −1 = long Phoenix / short ref
    pair_8h: float | None = None    # Phoenix minus ref funding per 8h
    breakeven_h: float | None = None

    @property
    def reason(self) -> str:
        if self.ok or not self.why:
            return ""
        code, *a = self.why
        return {
            "illiquid": lambda: "market is below the radar's liquidity filter",
            "no_gap": lambda: "no funding gap to collect",
            "small": lambda: f"gap {f8(a[0])} is under its entry level {f8(a[1])}",
            "thin": lambda: f"Phoenix open interest {usd(a[0])} is under its floor {usd(a[1])}",
            "closed": lambda: "the stock/commodity market is closed and it learned to skip those hours",
            "no_ref": lambda: "no other venue pays the opposite side",
            "slow": lambda: f"fees and slippage would take {hours(a[0])} to earn back, its limit is {hours(a[1])}",
        }[code]()


def pick_ref(o: Obs) -> tuple[Leg, int] | None:
    """The hedge leg: the reference venue paying the most to the side opposite Phoenix, in the direction of the gap
    vs the CEX median. Venues with a reported funding interval are preferred over ones where 8h was assumed."""
    if not o.gap_8h or o.phx.funding_8h is None or not o.phx.price:
        return None
    d = 1 if o.gap_8h > 0 else -1
    cands = [r for r in o.refs if r.funding_8h is not None and r.price and d * (o.phx.funding_8h - r.funding_8h) > 0]
    cands = [r for r in cands if not r.assumed] or cands
    if not cands:
        return None
    return max(cands, key=lambda r: d * (o.phx.funding_8h - r.funding_8h)), d


def signal(o: Obs, p: Policy) -> Signal:
    """Does this observation pass the entry rules? `Signal.reason` explains a refusal in plain words (for alerts)."""
    if not o.liquid:
        return Signal(False, ("illiquid",))
    if o.gap_8h is None or o.phx.funding_8h is None:
        return Signal(False, ("no_gap",))
    if abs(o.gap_8h) < p.entry_spread_8h:
        return Signal(False, ("small", abs(o.gap_8h), p.entry_spread_8h))
    if o.oi_usd < p.min_oi_usd:
        return Signal(False, ("thin", o.oi_usd, p.min_oi_usd))
    if p.skip_after_hours and not o.market_open:
        return Signal(False, ("closed",))
    pick = pick_ref(o)
    if pick is None:
        return Signal(False, ("no_ref",))
    ref, d = pick
    pair = o.phx.funding_8h - ref.funding_8h
    be = round_trip_cost(o.phx, ref, p.slippage_bps) / (abs(pair) / 8)
    if be > p.max_breakeven_h:
        return Signal(False, ("slow", be, p.max_breakeven_h), ref, d, pair, be)
    return Signal(True, (), ref, d, pair, be)
