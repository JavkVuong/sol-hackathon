"""Offline tests for the hackathon code. Run: python -m pytest -q  (no network, no ccxt, no Telegram needed)."""
import json
import os
import sys
import time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from solperp import fmt                                     # noqa: E402
from solperp.cexfeed import funding_8h, interval_from_row   # noqa: E402
from solperp.compare import breakeven_hours, build_gaps, price_matches, top_funding  # noqa: E402
from solperp.hyperliquid import to_quotes as hl_quotes     # noqa: E402
from solperp.model import Quote                             # noqa: E402
from solperp.phoenix import parse_markets, parse_stats, to_quotes  # noqa: E402
from solperp.ratelimit import RateLimiter                   # noqa: E402
from solperp.service import Snapshot, pick_alerts           # noqa: E402
from solperp.store import Store                             # noqa: E402
from solperp.symbols import canonical, cex_key, split_scale  # noqa: E402


def load(name):
    with open(os.path.join(HERE, "fixtures", name)) as f:
        return json.load(f)


def phoenix_quotes():
    return to_quotes(parse_stats(load("phoenix_stats_latest.json")), parse_markets(load("phoenix_markets.json")))


def by(quotes, key, venue=None):
    return next(q for q in quotes if q.key == key and (venue is None or q.venue == venue))


# ---------------------------------------------------------------- units (pinned to live data)
def test_phoenix_funding_is_percent_per_hour():
    btc = by(phoenix_quotes(), "BTC")
    # live: current 0.0012549 %/h, eight_hour 0.01004 % -> fraction 0.0001004 per 8h
    assert btc.funding_8h == pytest.approx(0.000100395635656)
    assert btc.apr == pytest.approx(0.109933, rel=1e-3)       # matches the API's annualized_funding_rate (10.99 %)


def test_phoenix_open_interest_is_base_units():
    btc = by(phoenix_quotes(), "BTC")
    assert btc.oi_usd == pytest.approx(51.0214 * 59370)
    assert btc.taker_fee == 0.00035                             # fraction (3.5 bps), not percent


def test_phoenix_kinds_and_aliases():
    qs = phoenix_quotes()
    assert by(qs, "NVDA").kind == "equities"
    gold = by(qs, "XAU")                                         # GOLD -> XAU so it lines up with CEX gold perps
    assert gold.symbol == "GOLD" and gold.kind == "commodities"
    assert by(qs, "JUP").change_24h == pytest.approx(0.23127 / 0.23653 - 1)


def test_hyperliquid_funding_is_fraction_per_hour_and_k_prefix():
    qs = hl_quotes(load("hyperliquid_meta_ctxs.json"))
    btc = by(qs, "BTC")
    assert btc.funding_8h == pytest.approx(0.0000125 * 8)
    assert btc.funding_8h == pytest.approx(by(phoenix_quotes(), "BTC").funding_8h, rel=0.01)   # same hour, same baseline
    bonk = by(qs, "BONK")
    assert bonk.symbol == "kBONK" and bonk.price == pytest.approx(0.002125 / 1000)
    assert bonk.oi_usd == pytest.approx(1597071738.0 * 0.002125)


def test_symbol_scaling():
    assert split_scale("kBONK") == ("BONK", 1000)
    assert split_scale("1000PEPE") == ("PEPE", 1000)
    assert split_scale("1000000MOG") == ("MOG", 1_000_000)
    assert split_scale("SOL") == ("SOL", 1)
    assert canonical("WTIOIL") == ("WTI", 1)
    assert cex_key("NVDASTOCK") == ("NVDA", "equities", 1)
    assert cex_key("XAU") == ("XAU", "commodities", 1)
    assert cex_key("1000BONK") == ("BONK", "crypto", 1000)


def test_cex_funding_interval_normalisation():
    assert interval_from_row({"interval": "4h"}) == 4
    assert interval_from_row({"info": {"funding_interval": 28800}}) == 8        # Gate: seconds
    assert interval_from_row({"info": {"fundingInterval": 480}}) == 8           # minutes
    assert interval_from_row({"info": {"collectCycle": 8}}) == 8                # MEXC: hours
    assert interval_from_row({"fundingTimestamp": 0, "nextFundingTimestamp": 3_600_000}) == 1
    assert interval_from_row({}) is None
    assert funding_8h(0.0003, 4) == pytest.approx(0.0006)                        # 0.03 %/4h = 0.06 %/8h


# ---------------------------------------------------------------- comparison math
def cex(key, venue, price, f8, vol=5e7, kind="crypto", fee=0.0005):
    return Quote(venue=venue, key=key, symbol=key + "/USDT:USDT", kind=kind, price=price, funding_8h=f8, vol_usd=vol,
                 taker_fee=fee)


def test_gap_spread_breakeven_and_carry_side():
    qs = phoenix_quotes() + hl_quotes(load("hyperliquid_meta_ctxs.json")) + [
        cex("SOL", "binanceusdm", 71.04, 0.00005), cex("SOL", "bybit", 71.05, 0.00007), cex("SOL", "okx", 71.03, 0.0001)]
    g = next(x for x in build_gaps(qs) if x.key == "SOL")
    assert g.ref_funding_8h == pytest.approx(0.00007)                           # median of the 3 CEXs (HL excluded)
    assert g.spread_8h == pytest.approx(0.000101308569016 - 0.00007)
    assert g.best_ref.venue == "hyperliquid"                                     # Phoenix +0.0101 %/8h vs HL -0.0112 %/8h
    assert g.best_spread_8h == pytest.approx(0.000101308569016 + 0.0000139986 * 8)
    assert g.carry_side == "short Phoenix / long Hyperliquid"
    fees = 2 * (0.00035 + 0.00045)
    assert g.breakeven_h == pytest.approx(fees / (g.best_spread_8h / 8))
    assert g.liquid


def test_price_check_drops_same_ticker_different_coin():
    qs = phoenix_quotes() + [cex("JUP", "gate", 2.31, 0.0001), cex("JUP", "bybit", 0.2315, 0.00005)]
    g = next(x for x in build_gaps(qs) if x.key == "JUP")
    assert [r.venue for r in g.refs] == ["bybit"]                                # 10x price = another token
    assert price_matches(1.0, 1.04) and not price_matches(1.0, 1.06)


def test_stock_perps_only_match_stock_perps():
    qs = phoenix_quotes() + [cex("NVDA", "bitget", 152.3, 0.0001, kind="equities"),
                             cex("NVDA", "gate", 152.2, 0.0002, kind="crypto")]
    g = next(x for x in build_gaps(qs) if x.key == "NVDA")
    assert [r.venue for r in g.refs] == ["bitget"]


def test_flags_respect_liquidity_and_thresholds():
    qs = phoenix_quotes() + [cex("JUP", "bybit", 0.2315, 0.00005), cex("BTC", "binanceusdm", 59300, 0.0001)]
    gaps = {g.key: g for g in build_gaps(qs, min_oi_usd=25_000, min_vol_usd=25_000, alert_spread_8h=0.0003)}
    assert "FUNDING" in gaps["JUP"].flags                                         # -0.066 %/8h vs +0.005 %/8h
    assert gaps["BTC"].flags == []                                                # 0.01 vs 0.01
    thin = {g.key: g for g in build_gaps(qs, min_oi_usd=10_000_000)}
    assert thin["JUP"].flags == [] and not thin["JUP"].liquid


def test_breakeven_edge_cases():
    assert breakeven_hours(0, 0.0003, 0.0005) is None
    assert breakeven_hours(None, 0.0003, 0.0005) is None
    assert breakeven_hours(0.0008, None, 0.0005) is None
    assert breakeven_hours(-0.0008, 0.00035, 0.00045) == pytest.approx(2 * 0.0008 / 0.0001)


# ---------------------------------------------------------------- messages, alerts, limits
def snapshot_fixture():
    qs = phoenix_quotes() + hl_quotes(load("hyperliquid_meta_ctxs.json")) + [
        cex("JUP", "bybit", 0.2315, 0.00005), cex("SOL", "binanceusdm", 71.04, 0.00005),
        cex("NVDA", "bitget", 152.3, 0.0001, kind="equities"), cex("XAU", "bybit", 3660, 0.0001, kind="commodities")]
    return Snapshot(ts=time.time(), quotes=qs, gaps=build_gaps(qs))


def test_messages_render_and_show_units():
    s = snapshot_fixture()
    o = fmt.overview(s)
    assert "Solana Perps Radar" in o and "%/8h" in o and "APR" in o and "JUP" in o
    p = fmt.perp(s, "sol")
    assert "Phoenix (Solana)" in p and "Hyperliquid" in p and "break-even" in p and "Risks" in p
    assert "XAU" in fmt.perp(s, "GOLD") and "GOLD" in fmt.tradfi(s)
    assert "not listed on Phoenix" in fmt.perp(s, "DOESNOTEXIST")
    assert "NVDA" in fmt.tradfi(s)
    assert "fees pay back" in fmt.spreads(s)
    for text in (o, p, fmt.tradfi(s), fmt.spreads(s), fmt.HELP, fmt.ABOUT):
        assert len(text) < 4096                                                   # Telegram message limit


def test_number_formatting():
    assert fmt.usd(1_790_000) == "$1.79M" and fmt.usd(68_870) == "$68.9K" and fmt.usd(None) == "n/a"
    assert fmt.f8(0.000101) == "+0.0101%/8h" and fmt.f8(0.0001, True) == "≈+0.0100%/8h"
    assert fmt.apr(0.11) == "+11.0% APR"
    assert fmt.hours(30) == "~30h" and fmt.hours(100) == "~4.2 days" and fmt.hours(5000) == "over 60 days"


def test_alerts_are_deduplicated(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    s = snapshot_fixture()
    first = pick_alerts(s, store, max_n=3, cooldown_h=6)
    assert first and first[0][0].key == "JUP"
    for g, kind in first:
        store.log_alert(g.key, kind)
    assert pick_alerts(s, store, max_n=3, cooldown_h=6) == []
    assert store.subscribe(42) and not store.subscribe(42) and store.subscribers() == [42]
    assert store.unsubscribe(42) and store.subscribers() == []


def test_rate_limiter():
    now = [0.0]
    rl = RateLimiter(per_minute=2, clock=lambda: now[0])
    assert rl.allow(1) and rl.allow(1) and not rl.allow(1) and rl.allow(2)
    now[0] = 61
    assert rl.allow(1)


def test_top_funding_orders_by_size():
    s = snapshot_fixture()
    keys = [g.key for g in top_funding(s.gaps, 3)]
    assert keys[0] == "JUP"
