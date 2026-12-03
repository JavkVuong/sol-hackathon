"""Settings from environment variables (.env). Only TELEGRAM_BOT_TOKEN is required."""
from __future__ import annotations

import os
from dataclasses import dataclass, field

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:          # dotenv is optional for tests
    pass


def _f(name, default):
    v = os.getenv(name)
    try:
        return float(v) if v not in (None, "") else default
    except ValueError:
        return default


def _list(name, default):
    v = os.getenv(name)
    return [x.strip() for x in (v if v not in (None, "") else default).split(",") if x.strip()]


@dataclass
class Settings:
    telegram_token: str = field(default_factory=lambda: os.getenv("TELEGRAM_BOT_TOKEN", ""))
    owner_chat_id: str = field(default_factory=lambda: os.getenv("OWNER_CHAT_ID", ""))
    alert_chat_id: str = field(default_factory=lambda: os.getenv("ALERT_CHAT_ID", ""))   # optional public channel
    cex_exchanges: list = field(default_factory=lambda: _list("CEX_EXCHANGES", "binanceusdm,bybit,okx,bitget"))
    hyperliquid: bool = field(default_factory=lambda: os.getenv("HYPERLIQUID_ENABLED", "true").lower() != "false")
    refresh_s: float = field(default_factory=lambda: _f("REFRESH_S", 90))
    venue_timeout_s: float = field(default_factory=lambda: _f("VENUE_TIMEOUT_S", 45))
    cex_min_vol_usd: float = field(default_factory=lambda: _f("CEX_MIN_VOL_USD", 200_000))
    min_oi_usd: float = field(default_factory=lambda: _f("MIN_OI_USD", 25_000))
    min_vol_usd: float = field(default_factory=lambda: _f("MIN_VOL_USD", 25_000))
    alert_spread_8h: float = field(default_factory=lambda: _f("ALERT_SPREAD_8H", 0.0003))   # 0.03 %/8h ≈ 33% APR
    alert_basis: float = field(default_factory=lambda: _f("ALERT_BASIS", 0.004))           # 0.4 %
    alert_max_per_cycle: int = field(default_factory=lambda: int(_f("ALERT_MAX_PER_CYCLE", 3)))
    alert_cooldown_h: float = field(default_factory=lambda: _f("ALERT_COOLDOWN_H", 6))
    rate_per_min: int = field(default_factory=lambda: int(_f("RATE_PER_MIN", 8)))
    db_path: str = field(default_factory=lambda: os.getenv("DB_PATH", "solperp.db"))
    # paper-trading agent (solperp/agent): records gaps, paper-trades them, learns from its losing trades
    agent_enabled: bool = field(default_factory=lambda: os.getenv("AGENT_ENABLED", "true").lower() != "false")
    paper_notional_usd: float = field(default_factory=lambda: _f("PAPER_NOTIONAL_USD", 1000))
    paper_slippage_bps: float = field(default_factory=lambda: _f("PAPER_SLIPPAGE_BPS", 3))
    agent_sample_s: float = field(default_factory=lambda: _f("AGENT_SAMPLE_S", 300))
    agent_review_h: float = field(default_factory=lambda: _f("AGENT_REVIEW_H", 12))
    agent_max_open: int = field(default_factory=lambda: int(_f("AGENT_MAX_OPEN", 10)))
    history_keep_days: float = field(default_factory=lambda: _f("HISTORY_KEEP_DAYS", 14))
