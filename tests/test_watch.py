"""The /watch agent: speaks only when the risk level rises."""
import asyncio
import json
from pathlib import Path

from solperp.odds import build_board, manual_position, parse_candles, parse_kalshi_events
from solperp.store import Store
from solperp.watch import check_all, normalize_spec, risk_level

FX = Path(__file__).parent / "fixtures"
NOW = 1796279100


def _board(spot):
    load = lambda n: json.loads((FX / n).read_text())
    contracts = (parse_kalshi_events(load("kalshi_solminmon.json"), "SOL", "down") +
                 parse_kalshi_events(load("kalshi_solmaxmon.json"), "SOL", "up"))
    return build_board("SOL", spot, parse_candles(load("phoenix_candles_sol_1h.json")), contracts, now=NOW)


class FakeDesk:
    def __init__(self):
        self.spot = 68.0

    def supported(self):
        return ["SOL"]

    async def board(self, asset):
        return _board(self.spot)

    async def wallet_positions(self, authority, asset=None):
        return []


def test_risk_levels():
    pos = manual_position("SOL", "long", 71, 3, 100)                 # liq ~ $47.7
    assert risk_level(pos, _board(68.0))[0] <= 1
    assert risk_level(pos, _board(49.0))[0] == 3                     # within 5 % of liquidation


def test_normalize_spec_freezes_entry():
    assert normalize_spec(["sol", "long", "5x", "200"], 68.18) == "SOL long 5x 200 68.18"
    assert normalize_spec(["SOL", "short", "4", "$500", "70"]) == "SOL short 4x 500 70"


def test_agent_alerts_once_when_risk_rises(tmp_path):
    store, desk, sent = Store(str(tmp_path / "w.db")), FakeDesk(), []

    async def send(chat_id, text):
        sent.append((chat_id, text))

    wid = store.add_watch(42, "SOL long 5x 200 71")
    store.set_watch_level(wid, "SOL:long", 2)                        # level recorded when the watch was added
    asyncio.run(check_all(desk, store, send))
    assert sent == []                                                # nothing new
    desk.spot = 59.0                                                 # SOL falls toward the ~$57 liquidation
    asyncio.run(check_all(desk, store, send))
    assert len(sent) == 1 and sent[0][0] == 42 and "critical" in sent[0][1]
    asyncio.run(check_all(desk, store, send))
    assert len(sent) == 1                                            # same level -> silent
    desk.spot = 70.0
    asyncio.run(check_all(desk, store, send))                        # calmer -> silent, level lowered
    desk.spot = 59.0
    asyncio.run(check_all(desk, store, send))
    assert len(sent) == 2                                            # heats up again -> reported again
    assert store.remove_watches(42) == 1 and store.watches(42) == []
