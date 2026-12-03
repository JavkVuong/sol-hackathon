"""SYNTHETIC market for tests and the offline demo (`python main.py --agent-sim`). Not real data.

It produces quotes for Phoenix and three reference venues with funding gaps of three kinds: slow-decaying episodes
that can pay a carry trade, one-check spikes that cannot, and after-hours stock perps whose price drifts away from
the reference. The quotes go through the real `build_gaps`, so the agent sees exactly what it would see live.
The point is to show the mechanism (journal → post-mortem → tested fix), not to claim any real-world return.
"""
from __future__ import annotations

import math
import random
import statistics
import tempfile
import time

from ..compare import build_gaps
from ..model import Quote

START_TS = 1_764_547_200          # Mon 1 Dec 2025 00:00 UTC (only the weekday/hour pattern matters)

# key, kind, Phoenix OI (USD), price, spikes per day, gap episodes per day
ASSETS = [
    ("SOL", "crypto", 1.8e6, 140.0, 1.0, 0.5),
    ("BTC", "crypto", 3.0e6, 90_000.0, 0.5, 0.3),
    ("ETH", "crypto", 2.0e6, 3_000.0, 0.5, 0.3),
    ("JUP", "crypto", 400e3, 0.5, 3.0, 0.8),
    ("JTO", "crypto", 300e3, 2.0, 3.0, 0.8),
    ("WIF", "crypto", 150e3, 1.2, 5.0, 0.6),
    ("BONK", "crypto", 120e3, 0.00002, 5.0, 0.6),
    ("PYTH", "crypto", 200e3, 0.15, 4.0, 0.6),
    ("NVDA", "equities", 600e3, 180.0, 1.0, 0.4),
    ("TSLA", "equities", 400e3, 350.0, 1.0, 0.4),
    ("SPY", "equities", 800e3, 650.0, 0.5, 0.3),
    ("XAU", "commodities", 500e3, 4_000.0, 0.5, 0.3),
]
CRYPTO_REFS = [("binanceusdm", 0.0005), ("bybit", 0.00055), ("okx", 0.0005)]
TRADFI_REFS = [("bitget", 0.0006), ("bybit", 0.00055)]


def market_open(ts: float) -> bool:
    t = time.gmtime(ts)
    minutes = t.tm_hour * 60 + t.tm_min
    return t.tm_wday < 5 and 14 * 60 + 30 <= minutes < 21 * 60


def synthetic_gaps(days: float = 5, step_s: int = 300, seed: int = 7, start_ts: float = START_TS):
    """[(ts, gaps)] for `days` of checks every `step_s` seconds."""
    rng = random.Random(seed)
    steps_per_day = 86400 / step_s
    state = {}
    for key, kind, oi, px, spikes, episodes in ASSETS:
        state[key] = {"ref": px, "basis": 0.0, "ep": 0.0, "decay": 1.0, "base_f": 0.0001,
                      "p_spike": spikes / steps_per_day, "p_ep": episodes / steps_per_day}
    out = []
    for i in range(int(days * steps_per_day)):
        ts = start_ts + i * step_s
        quotes = []
        for key, kind, oi, px, _sp, _ep in ASSETS:
            s = state[key]
            tradfi = kind != "crypto"
            is_open = market_open(ts)
            # reference price: random walk
            s["ref"] *= math.exp(rng.gauss(0, 0.001 if tradfi else 0.003))
            # funding gap: slow episodes (more often when a stock market is closed) + one-check spikes + noise
            s["ep"] *= s["decay"]
            p_ep = s["p_ep"] * (3 if tradfi and not is_open else 1)
            if rng.random() < p_ep:
                s["ep"] = rng.choice((-1, 1)) * rng.uniform(0.0006, 0.003)
                s["decay"] = 0.5 ** (step_s / 3600 / rng.uniform(12, 60))
            spike = rng.choice((-1, 1)) * rng.uniform(0.0004, 0.0012) if rng.random() < s["p_spike"] else 0.0
            gap = s["ep"] + spike + rng.gauss(0, 0.00003)
            # basis: tight for crypto; for stocks it drifts with the funding pressure while the market is closed
            if tradfi and not is_open:
                s["basis"] += 0.00025 * (1 if s["ep"] > 0 else -1) * (abs(s["ep"]) > 0.0003) + rng.gauss(0, 0.0004)
            else:
                s["basis"] = s["basis"] * (0.3 if tradfi else 0.9) + rng.gauss(0, 0.0002)
            s["base_f"] = 0.0001 + 0.9 * (s["base_f"] - 0.0001) + rng.gauss(0, 0.00001)
            refs = TRADFI_REFS if tradfi else CRYPTO_REFS
            ref_f = [s["base_f"] + rng.gauss(0, 0.00002) for _ in refs]
            phx_f = statistics.median(ref_f) + gap
            status = "active" if (not tradfi or is_open) else "afterHours"
            quotes.append(Quote(venue="phoenix", key=key, symbol=key, kind=kind, price=s["ref"] * (1 + s["basis"]),
                                funding_8h=phx_f, oi_usd=oi, vol_usd=oi * 1.5, taker_fee=0.00035, status=status))
            for (venue, fee), f in zip(refs, ref_f):
                quotes.append(Quote(venue=venue, key=key, symbol=f"{key}/USDT:USDT", kind=kind,
                                    price=s["ref"] * (1 + rng.gauss(0, 0.0001)), funding_8h=f, vol_usd=5e7,
                                    taker_fee=fee))
        out.append((ts, build_gaps(quotes)))
    return out


class SimSettings:
    """Default settings without reading .env, so the demo always runs the same way."""
    alert_spread_8h = 0.0003
    min_oi_usd = 25_000
    paper_notional_usd = 1000.0
    paper_slippage_bps = 3.0
    agent_max_open = 10
    agent_sample_s = 300
    agent_review_h = 12
    history_keep_days = 14


def simulate(days: float = 5, seed: int = 7, db_path: str | None = None):
    """Run the live agent over the synthetic stream exactly as the bot would (checks, reviews every 12h).
    Returns (agent, static) where `static` is the starting rules replayed over the same stream, never learning."""
    from .db import AgentDB
    from .learner import replay
    from .runtime import Agent

    s = SimSettings()
    if db_path is None:
        with tempfile.NamedTemporaryFile(suffix=".db", prefix="agent-sim-", delete=False) as f:
            db_path = f.name
    stream = synthetic_gaps(days, s.agent_sample_s, seed)
    agent = Agent(s, AgentDB(db_path), now=stream[0][0])
    for ts, gaps in stream:
        agent.tick(ts, gaps)
        if agent.review_due(ts):
            agent.review_now(ts)
    end = stream[-1][0]
    for t in agent.book.close_all(end, "END"):
        agent.db.save_trade(t)
    static = replay(agent.db.samples(), agent.defaults)
    return agent, static
