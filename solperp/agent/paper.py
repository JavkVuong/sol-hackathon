"""Paper trades: hedged funding carry between Phoenix and one reference venue.

A trade shorts the leg that pays more funding and longs the leg that pays less, with the same USD notional on both,
so price moves mostly cancel and the position collects the funding difference. Costs are charged as taker fees on
every fill plus a fixed slippage per fill. Funding is accrued between checks from the published rates (trapezoid
rule): an estimate, since Phoenix settles hourly and most CEXs every 8h. Price P&L uses quantities fixed at entry,
so a basis that moves against the pair costs real money in the journal.
"""
from __future__ import annotations

import statistics
from collections import deque
from dataclasses import asdict, dataclass, field

from ..model import venue_label
from .critic import diagnose
from .obs import Leg, Obs
from .policy import Policy, Signal, round_trip_cost, signal

MISSING_CLOSE_S = 1800      # a leg missing from the data for 30 min: close at the last known prices
TRAIL_N = 12                # checks kept per asset for the spike test (1h at the default 5-min check)
TRAIL_MIN = 6               # need at least 30 min of history before calling an entry a spike
HOLE_S = 1800               # checks further apart than this (restart, outage): streaks and spike history start over


@dataclass
class Trade:
    id: int
    key: str
    symbol: str
    kind: str
    ref_venue: str
    direction: int                      # +1 short Phoenix / long ref, −1 long Phoenix / short ref
    notional: float
    opened_ts: float
    entry_gap_8h: float                 # Phoenix vs CEX median at entry (signed): the alert number
    entry_pair_8h: float                # Phoenix vs the chosen ref at entry (signed)
    entry_breakeven_h: float | None
    entry_oi_usd: float
    entry_status: str | None
    entry_trail_med: float | None       # median |gap| over the previous hour, None if not enough history
    p_phx0: float
    p_ref0: float
    fee_phx: float
    fee_ref: float
    slippage_bps: float
    policy_version: int = 0
    last_ts: float = 0.0
    last_pair_8h: float = 0.0
    last_p_phx: float = 0.0
    last_p_ref: float = 0.0
    funding_pnl: float = 0.0
    price_pnl: float = 0.0
    peak_net: float | None = None
    worst_net: float | None = None
    checks: int = 0
    against_checks: int = 0             # checks on which the funding gap ran against the position
    missing_since: float | None = None
    closed_ts: float | None = None
    exit_reason: str | None = None
    tags: list = field(default_factory=list)

    # ---------------------------------------------------------------- derived numbers (USD unless stated)
    @property
    def costs(self) -> float:
        """Round-trip fees and slippage on both legs."""
        return self.notional * round_trip_cost(Leg("p", None, None, self.fee_phx), Leg("r", None, None, self.fee_ref),
                                               self.slippage_bps)

    @property
    def net(self) -> float:
        """Funding + price P&L minus round-trip costs: what closing now would leave."""
        return self.funding_pnl + self.price_pnl - self.costs

    @property
    def end_ts(self) -> float:
        return self.closed_ts if self.closed_ts is not None else self.last_ts

    @property
    def hold_h(self) -> float:
        return max(0.0, self.end_ts - self.opened_ts) / 3600

    @property
    def side(self) -> str:
        other = venue_label(self.ref_venue)
        return f"short Phoenix / long {other}" if self.direction > 0 else f"long Phoenix / short {other}"

    @property
    def collecting_8h(self) -> float:
        """Funding gap the position currently collects per 8h (negative = it is paying)."""
        return self.direction * self.last_pair_8h

    # ---------------------------------------------------------------- updates
    def mark(self, ts: float, phx: Leg, ref: Leg) -> None:
        known = phx.funding_8h is not None and ref.funding_8h is not None
        pair = phx.funding_8h - ref.funding_8h if known else self.last_pair_8h
        dt_h = max(0.0, ts - self.last_ts) / 3600
        self.funding_pnl += self.direction * (self.last_pair_8h + pair) / 2 / 8 * dt_h * self.notional
        p_phx = phx.price or self.last_p_phx
        p_ref = ref.price or self.last_p_ref
        self.price_pnl = self.direction * self.notional * (p_ref / self.p_ref0 - p_phx / self.p_phx0)
        self.last_ts, self.last_pair_8h, self.last_p_phx, self.last_p_ref = ts, pair, p_phx, p_ref
        self.checks += 1
        if self.direction * pair < 0:
            self.against_checks += 1
        n = self.net
        self.peak_net = n if self.peak_net is None else max(self.peak_net, n)
        self.worst_net = n if self.worst_net is None else min(self.worst_net, n)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Trade":
        return cls(**d)


def open_trade(tid: int, ts: float, o: Obs, sig: Signal, p: Policy, trail_med: float | None, version: int) -> Trade:
    ref = sig.ref
    t = Trade(id=tid, key=o.key, symbol=o.symbol, kind=o.kind, ref_venue=ref.venue, direction=sig.direction,
              notional=p.notional_usd, opened_ts=ts, entry_gap_8h=o.gap_8h, entry_pair_8h=sig.pair_8h,
              entry_breakeven_h=sig.breakeven_h, entry_oi_usd=o.oi_usd, entry_status=o.status,
              entry_trail_med=trail_med, p_phx0=o.phx.price, p_ref0=ref.price, fee_phx=o.phx.fee_or_default,
              fee_ref=ref.fee_or_default, slippage_bps=p.slippage_bps, policy_version=version, last_ts=ts,
              last_pair_8h=sig.pair_8h, last_p_phx=o.phx.price, last_p_ref=ref.price)
    t.peak_net = t.worst_net = t.net
    return t


class PaperBook:
    """Holds open paper trades and applies the policy to each new batch of observations. No I/O: the live agent
    persists what `step` returns, and replays just read `closed`."""

    def __init__(self, policy: Policy, version: int = 0, next_id: int = 1, open_trades=()):
        self.policy, self.version, self.next_id = policy, version, next_id
        self.open: dict[str, Trade] = {t.key: t for t in open_trades}
        self.closed: list[Trade] = []
        self.streak: dict[str, int] = {}
        self.trail: dict[str, deque] = {}
        self.last_close: dict[str, float] = {}
        self.last_ts: float | None = None

    def set_policy(self, policy: Policy, version: int) -> None:
        self.policy, self.version = policy, version

    def _reset_missing(self, obs: list[Obs]) -> None:
        seen = {o.key for o in obs}
        for k in self.streak:
            if k not in seen:                     # not recorded = not liquid any more: the streak is broken
                self.streak[k] = 0

    def _new_check(self, ts: float) -> None:
        if self.last_ts is not None and ts - self.last_ts > HOLE_S:
            self.streak.clear()                   # "N checks in a row" must not span a hole in the data
            self.trail.clear()
        self.last_ts = ts

    def observe(self, ts: float, obs: list[Obs]) -> None:
        """Update streaks and recent-gap history without trading (used to warm up after a restart)."""
        self._new_check(ts)
        self._reset_missing(obs)
        for o in obs:
            self.streak[o.key] = self.streak.get(o.key, 0) + 1 if signal(o, self.policy).ok else 0
            if o.gap_8h is not None:
                self.trail.setdefault(o.key, deque(maxlen=TRAIL_N)).append(abs(o.gap_8h))

    def step(self, ts: float, obs: list[Obs]) -> list[tuple[str, Trade]]:
        p = self.policy
        self._new_check(ts)
        events: list[tuple[str, Trade]] = []
        by_key = {o.key: o for o in obs}

        for key in list(self.open):
            t = self.open[key]
            o = by_key.get(key)
            ref = o.ref(t.ref_venue) if o else None
            if o is None or ref is None or not o.phx.price or not ref.price:
                t.missing_since = t.missing_since if t.missing_since is not None else ts
                if ts - t.missing_since >= MISSING_CLOSE_S:
                    events.append(("close", self._close(t, ts, "DATA_MISSING")))
                continue
            t.missing_since = None
            t.mark(ts, o.phx, ref)
            reason = self._exit_reason(t, p)
            if reason:
                events.append(("close", self._close(t, ts, reason)))

        cands = []
        self._reset_missing(obs)
        for o in obs:
            sig = signal(o, p)
            self.streak[o.key] = self.streak.get(o.key, 0) + 1 if sig.ok else 0
            trail = self.trail.setdefault(o.key, deque(maxlen=TRAIL_N))
            if (sig.ok and self.streak[o.key] >= p.confirm_n and o.key not in self.open
                    and ts - self.last_close.get(o.key, float("-inf")) >= p.reentry_h * 3600):
                med = statistics.median(trail) if len(trail) >= TRAIL_MIN else None
                cands.append((abs(o.gap_8h), o, sig, med))
            if o.gap_8h is not None:
                trail.append(abs(o.gap_8h))
        cands.sort(key=lambda c: -c[0])
        for _size, o, sig, med in cands:
            if len(self.open) >= p.max_open:
                break
            t = open_trade(self.next_id, ts, o, sig, p, med, self.version)
            self.next_id += 1
            self.open[o.key] = t
            events.append(("open", t))
        return events

    def close_all(self, ts: float, reason: str = "END") -> list[Trade]:
        return [self._close(t, ts, reason) for t in list(self.open.values())]

    @staticmethod
    def _exit_reason(t: Trade, p: Policy) -> str | None:
        if t.net <= -p.stop_loss * t.notional:
            return "STOP"
        if t.collecting_8h < p.exit_spread_8h:
            return "GAP_CLOSED"
        if t.hold_h >= p.max_hold_h:
            return "MAX_HOLD"
        return None

    def _close(self, t: Trade, ts: float, reason: str) -> Trade:
        t.closed_ts = max(ts, t.last_ts) if reason != "DATA_MISSING" else t.last_ts
        t.exit_reason = reason
        t.tags = diagnose(t)
        self.open.pop(t.key, None)
        self.closed.append(t)
        self.last_close[t.key] = ts
        return t
