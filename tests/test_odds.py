"""Perp Odds / liquidation cover. Fixtures: live Phoenix SOL 1h candles and Kalshi SOL December one-touch markets,
captured 3 Dec 2026 ~06:25 UTC (SOL at $67.81 on Phoenix)."""
import json
import math
from pathlib import Path

import numpy as np
import pytest

from solperp import fmt
from solperp.desk import parse_guard_args
from solperp.odds import (build_board, estimate_liq, implied_vol, kalshi_fee, manual_position, p_touch,
                          parse_candles, parse_kalshi_events, parse_trader_state, pick_cover, realized_vol)

FX = Path(__file__).parent / "fixtures"
NOW = 1796279100            # 2026-12-03 06:25 UTC
SPOT = 67.81


def load(name):
    return json.loads((FX / name).read_text())


@pytest.fixture(scope="module")
def board():
    candles = parse_candles(load("phoenix_candles_sol_1h.json"))
    contracts = (parse_kalshi_events(load("kalshi_solminmon.json"), "SOL", "down") +
                 parse_kalshi_events(load("kalshi_solmaxmon.json"), "SOL", "up"))
    return build_board("SOL", SPOT, candles, contracts, now=NOW)


def test_touch_formula_matches_simulation():
    rng = np.random.default_rng(7)
    s, vol, years, steps, n = 67.8, 0.6, 28 / 365, 2000, 4000
    dt = years / steps
    paths = np.cumsum(-0.5 * vol * vol * dt + vol * math.sqrt(dt) * rng.standard_normal((n, steps)), axis=1)
    lo, hi = s * np.exp(paths.min(axis=1)), s * np.exp(paths.max(axis=1))
    for b in (65, 60, 55):
        assert abs(p_touch(s, b, vol, years) - (lo <= b).mean()) < 0.03
    for b in (75, 80, 90):
        assert abs(p_touch(s, b, vol, years) - (hi >= b).mean()) < 0.03


def test_touch_limits_and_monotonic():
    assert p_touch(100, 100, 0.5, 0.1) == 1.0
    assert p_touch(100, 90, 0.0, 0.1) == 0.0
    assert p_touch(100, 90, 0.5, 0.0) == 0.0
    ps = [p_touch(100, 90, v, 0.1) for v in (0.2, 0.4, 0.8)]
    assert ps[0] < ps[1] < ps[2]
    assert p_touch(100, 80, 0.5, 0.1) < p_touch(100, 90, 0.5, 0.1)


def test_implied_vol_round_trip():
    p = p_touch(67.8, 60, 0.7, 0.08)
    assert implied_vol(p, 67.8, 60, 0.08) == pytest.approx(0.7, abs=1e-6)
    assert implied_vol(0.0, 67.8, 60, 0.08) is None
    assert implied_vol(1.0, 67.8, 60, 0.08) is None


def test_kalshi_fee_rounds_up_to_the_cent():
    assert kalshi_fee(200, 0.55) == 3.47          # 0.07 x 200 x 0.55 x 0.45 = 3.465
    assert kalshi_fee(1, 0.50) == 0.02            # 0.0175 -> 0.02
    assert kalshi_fee(100, 0.10) == 0.63          # 0.63 exactly


def test_parse_kalshi_strikes_and_sides():
    down = parse_kalshi_events(load("kalshi_solminmon.json"), "SOL", "down")
    up = parse_kalshi_events(load("kalshi_solmaxmon.json"), "SOL", "up")
    assert [c.strike for c in down][:3] == [70, 65, 60]          # "less" strikes live in cap_strike
    assert [c.strike for c in up][:3] == [80, 85, 90]            # "greater" strikes live in floor_strike
    assert down[2].bid == 0.51 and down[2].ask == 0.55 and down[2].mid == pytest.approx(0.53)
    assert parse_kalshi_events(load("kalshi_solminmon.json"), "SOL", "up") == []


def test_board_on_live_capture(board):
    assert board.vol == pytest.approx(0.644, abs=0.005)            # Phoenix SOL, 7 days of 1h closes
    by = {(r.c.direction, r.c.strike): r for r in board.rows}
    assert by[("down", 70)].touched                                 # Phoenix low 67.76 < 70
    r60 = by[("down", 60)]
    assert not r60.touched and r60.model_p == pytest.approx(0.53, abs=0.02)
    assert r60.kalshi_vol == pytest.approx(board.vol, rel=0.05)    # near strikes: Kalshi ≈ Phoenix vol
    far = by[("up", 115)]
    assert far.kalshi_vol > board.vol * 1.3                         # tails carry a premium (smile)
    assert 1.0 < board.fear() < 1.5


def test_liquidation_estimate():
    assert estimate_liq(100, "long", 5, 0.005) == pytest.approx(80.5)
    assert estimate_liq(100, "short", 4, 0.005) == pytest.approx(124.5)


def test_cover_long_and_short(board):
    cv, why = pick_cover(manual_position("SOL", "long", 71, 5, 200), board)
    assert why == "" and cv.row.c.strike == 60                      # lowest strike >= liq 57.15 x 1.01
    assert cv.contracts == 200 and cv.cost == pytest.approx(110) and cv.fee == 3.47 and cv.payout == 200
    assert 0.3 < cv.liq_p < cv.row.model_p                          # exact-liq touch < touch of the $60 strike
    cv, why = pick_cover(manual_position("SOL", "short", 70, 4, 500), board)
    assert cv.row.c.strike == 85                                   # highest strike <= liq 87.15 x 0.99


def test_cover_refuses_when_liquidation_is_too_close(board):
    cv, why = pick_cover(manual_position("SOL", "long", 68, 40, 100), board)    # liq ~66.6, $65 is below it
    assert cv is None and "No cover fits" in why
    assert "below $65.00" in why and "17.1×" in why                  # the leverage at which $65 would work
    lev = 17.0
    cv, _ = pick_cover(manual_position("SOL", "long", 68, lev, 100), board)
    assert cv is not None and cv.row.c.strike == 65                  # and it does
    pos = manual_position("SOL", "long", 68, 40, 100)
    pos.liq_is_estimate = False                                      # wallet position: advise margin, not leverage
    assert "Add margin until your liquidation price is below $64.36" in pick_cover(pos, board)[1]


def test_trader_state_schema():
    """Shape from docs.phoenix.trade/api/trader/get-trader-state (no live wallet sample yet)."""
    payload = {"authority": "9xQeWvG816bUx9EPjHmaT23yvVM2ZWbrrpZb9PusVFin", "traderPdaIndex": 0, "snapshot": {
        "subaccounts": [{"subaccountIndex": 0, "collateral": "1000",
                         "positions": [{"symbol": "SOL", "basePositionLots": "-1500", "entryPriceUsd": "70.10"},
                                       {"symbol": "BTC", "basePositionLots": "20", "entryPriceUsd": "59000"}],
                         "margin": {"positions": {
                             "SOL": {"positionValue": "-1017.15", "positionInitialMargin": "203.43",
                                     "liquidationPrice": "86.40"},
                             "BTC": {"positionValue": "1180", "positionInitialMargin": "118",
                                     "liquidationPrice": "-1"}}}}]}}
    ps = parse_trader_state(payload)
    assert len(ps) == 1                                             # BTC has no boundary (-1) -> skipped
    p = ps[0]
    assert (p.asset, p.side, p.liq_price, p.liq_is_estimate, p.cross) == ("SOL", "short", 86.40, False, True)
    assert p.margin_usd == pytest.approx(1017.15 / 70.10 * (86.40 - 70.10))    # size x distance to liquidation
    assert p.source.startswith("wallet 9xQe")


def test_trader_state_live_shape(board):
    """Real response: numbers come as {"decimals","ui","value"} objects; -1 = no liquidation price."""
    ps = {p.asset: p for p in parse_trader_state(load("phoenix_trader_state_live.json"))}
    assert set(ps) == {"SOL", "ZEC"}                                # HOOD has liquidationPrice -1
    sol = ps["SOL"]
    assert sol.side == "short" and sol.entry == 68.61 and sol.liq_price == 96.53
    assert sol.notional_usd == pytest.approx(26373.8463) and sol.cross
    assert sol.margin_usd == pytest.approx(26373.8463 / 68.61 * (96.53 - 68.61))   # ≈ $10.7K, not the $1.05K IM
    assert parse_trader_state(load("phoenix_trader_state_live.json"), "zec")[0].asset == "ZEC"
    cv, why = pick_cover(sol, board)
    assert cv.row.c.strike == 95 and cv.contracts == math.ceil(sol.margin_usd)   # highest strike <= 96.53 x 0.99
    assert "cross margin" in fmt.cover(cv, why, sol, board)


def test_guard_args():
    assert parse_guard_args(["SOL", "long", "5x", "200"]) == \
        {"asset": "SOL", "side": "long", "leverage": 5.0, "margin": 200.0, "entry": None}
    assert parse_guard_args(["btc", "SHORT", "10", "$1,000", "59000"])["entry"] == 59000
    assert parse_guard_args(["9xQeWvG816bUx9EPjHmaT23yvVM2ZWbrrpZb9PusVFin"]) == \
        {"wallet": "9xQeWvG816bUx9EPjHmaT23yvVM2ZWbrrpZb9PusVFin"}
    for bad in ([], ["SOL", "up", "5x", "200"], ["SOL", "long", "1x", "200"], ["SOL", "long", "5x", "abc"]):
        with pytest.raises(ValueError):
            parse_guard_args(bad)


def test_messages_render(board):
    text = fmt.odds(board)
    assert "already crossed on Phoenix" in text and "Fear gauge" in text and "<pre>" in text
    assert text.count("<pre>") == text.count("</pre>") == 2
    pos = manual_position("SOL", "long", 71, 5, 200)
    cv, why = pick_cover(pos, board)
    t = fmt.cover(cv, why, pos, board)
    assert "below $60.00" in t and "200 × 55¢" in t and "Chance of liquidation" in t
    t = fmt.cover(None, "nothing <here>", pos, board)
    assert "&lt;here&gt;" in t


def test_btc_board_and_far_strike_note():
    candles = parse_candles(load("phoenix_candles_btc_1h.json"))
    contracts = (parse_kalshi_events(load("kalshi_btcminmon.json"), "BTC", "down") +
                 parse_kalshi_events(load("kalshi_btcmaxmon.json"), "BTC", "up"))
    b = build_board("BTC", 57134, candles, contracts, now=NOW + 53)
    strikes = {r.c.strike for r in b.rows}
    assert 60000 not in strikes                                     # finalized strike is skipped
    assert next(r for r in b.rows if r.c.strike == 57500).touched   # Phoenix low 56,802
    pos = manual_position("BTC", "long", 57134, 3, 500)
    cv, _ = pick_cover(pos, b)
    assert cv.row.c.strike == 42500
    assert "no strike closer" in fmt.cover(cv, "", pos, b)
    pos = manual_position("BTC", "long", 57134, 10, 300)
    cv, _ = pick_cover(pos, b)
    assert cv.thin and "Only 60 contracts" in fmt.cover(cv, "", pos, b)


def test_realized_vol_needs_enough_bars():
    c = parse_candles(load("phoenix_candles_sol_1h.json"))
    assert realized_vol(c[:10]) is None
