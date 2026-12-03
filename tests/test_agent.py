"""Offline tests for the paper-trading agent (solperp/agent). No network, no Telegram.
Run: python -m pytest -q"""
import json
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from solperp import fmt                                                     # noqa: E402
from solperp.agent import report                                            # noqa: E402
from solperp.agent.critic import diagnose, post_mortem                      # noqa: E402
from solperp.agent.db import AgentDB                                        # noqa: E402
from solperp.agent.learner import LearnConfig, apply_fix, replay, review    # noqa: E402
from solperp.agent.obs import Leg, Obs                                      # noqa: E402
from solperp.agent.paper import PaperBook                                   # noqa: E402
from solperp.agent.policy import BOUNDS, Policy, round_trip_cost, signal, with_value  # noqa: E402
from solperp.agent.runtime import Agent                                     # noqa: E402
from solperp.agent.sim import SimSettings, simulate, synthetic_gaps         # noqa: E402
from solperp.compare import build_gaps                                      # noqa: E402
from solperp.model import Quote                                             # noqa: E402

T0 = 1_764_547_200.0
H = 3600.0
COST = 2 * (0.00035 + 0.0005) + 4 * 0.0003            # Phoenix 3.5 bps + Bybit 5 bps taker, 3 bps slippage, 4 fills


def ob(key="JTO", gap=0.0008, ref_f=0.0001, p_phx=2.0, p_ref=2.0, kind="crypto", status="active", oi=500_000,
       liquid=True):
    return Obs(key=key, symbol=key, kind=kind, status=status, liquid=liquid, oi_usd=oi, vol_usd=oi, gap_8h=gap,
               phx=Leg("phoenix", p_phx, ref_f + gap, 0.00035), refs=(Leg("bybit", p_ref, ref_f, 0.0005),))


def run(book, seq, step_h=1 / 12):
    """Feed [(Obs | list[Obs] | None)] one check apart; returns all events."""
    events = []
    for i, x in enumerate(seq):
        obs = [] if x is None else (x if isinstance(x, list) else [x])
        events += book.step(T0 + i * step_h * H, obs)
    return events


# ---------------------------------------------------------------- costs, entry rules
def test_round_trip_cost_and_breakeven():
    o = ob(gap=0.0008)
    assert round_trip_cost(o.phx, o.refs[0], 3) == pytest.approx(COST)            # 0.29% of notional
    sig = signal(o, Policy())
    assert sig.ok and sig.direction == 1 and sig.ref.venue == "bybit"
    assert sig.breakeven_h == pytest.approx(COST / (0.0008 / 8))                 # 29h at today's gap
    assert not signal(o, Policy(max_breakeven_h=20)).ok
    assert "to earn back" in signal(o, Policy(max_breakeven_h=20)).reason


def test_entry_filters_explain_themselves():
    assert "under its entry level" in signal(ob(gap=0.0002), Policy()).reason
    assert "open interest" in signal(ob(oi=10_000), Policy()).reason
    assert "liquidity" in signal(ob(liquid=False), Policy()).reason
    shut = ob(kind="equities", status="afterHours")
    assert signal(shut, Policy()).ok
    assert "market is closed" in signal(shut, Policy(skip_after_hours=True)).reason


def test_hedge_leg_is_the_venue_paying_the_other_side():
    o = Obs(key="SOL", symbol="SOL", kind="crypto", status="active", liquid=True, oi_usd=1e6, vol_usd=1e6,
            gap_8h=0.0006, phx=Leg("phoenix", 100, 0.0007, 0.00035),
            refs=(Leg("binanceusdm", 100, 0.0001, 0.0005), Leg("okx", 100, -0.0002, 0.0005),
                  Leg("bybit", 100, -0.0004, 0.0005, assumed=True), Leg("gate", 100, 0.0009, 0.0005)))
    sig = signal(o, Policy())
    assert sig.direction == 1 and sig.ref.venue == "okx"          # widest same-direction gap, reported interval
    assert sig.pair_8h == pytest.approx(0.0009)


# ---------------------------------------------------------------- paper P&L
def test_funding_accrues_and_costs_are_charged():
    book = PaperBook(Policy())
    ev = run(book, [ob(gap=0.0008), ob(gap=0.0008)], step_h=8)
    t = book.open["JTO"]
    assert [k for k, _ in ev] == ["open"] and t.side == "short Phoenix / long Bybit"
    assert t.funding_pnl == pytest.approx(1000 * 0.0008)                           # 8h of a 0.08%/8h gap
    assert t.price_pnl == pytest.approx(0) and t.costs == pytest.approx(1000 * COST)
    assert t.net == pytest.approx(0.8 - 2.9)


def test_price_legs_use_fixed_quantities_and_stop_out():
    book = PaperBook(Policy())
    run(book, [ob(gap=0.0008), ob(gap=0.0008, p_phx=2.04, p_ref=2.02)])             # Phoenix +2%, ref +1%
    t = book.closed[0]
    assert t.price_pnl == pytest.approx(1000 * (1.01 - 1.02))                      # short Phoenix lost 1% more
    assert t.exit_reason == "STOP" and "BASIS_LOSS" in t.tags
    book = PaperBook(Policy())
    run(book, [ob(gap=-0.0008), ob(gap=-0.0008, p_phx=2.02)])                      # long Phoenix, Phoenix +1%
    t = book.open["JTO"]
    assert t.direction == -1 and t.price_pnl == pytest.approx(10.0)


def test_gap_closing_exits_and_is_diagnosed():
    book = PaperBook(Policy())
    run(book, [ob(gap=0.0008), ob(gap=0.0008), ob(gap=0.00001)])
    t = book.closed[0]
    assert t.exit_reason == "GAP_CLOSED" and t.net < 0
    assert t.tags == ["FEES_NOT_COVERED"]
    book = PaperBook(Policy())
    run(book, [ob(gap=0.0008), ob(gap=-0.0008)], step_h=4)
    assert book.closed[0].funding_pnl == pytest.approx(0) and book.closed[0].exit_reason == "GAP_CLOSED"


def test_confirmation_filters_one_check_spikes():
    calm, spike = ob(gap=0.00002), ob(gap=0.0009)
    seq = [calm] * 8 + [spike, calm, calm]
    book = PaperBook(Policy())
    run(book, seq)
    assert len(book.closed) == 1 and "SPIKE_ENTRY" in book.closed[0].tags
    book = PaperBook(Policy(confirm_n=2))
    run(book, seq)
    assert not book.closed and not book.open
    book = PaperBook(Policy(confirm_n=2))
    run(book, [calm, spike, spike])                                                 # a gap that holds still trades
    assert "JTO" in book.open


def test_missing_leg_closes_after_30_minutes_and_reentry_waits():
    book = PaperBook(Policy())
    run(book, [ob()] + [None] * 7)
    assert book.closed[0].exit_reason == "DATA_MISSING"
    book = PaperBook(Policy(reentry_h=1))
    run(book, [ob(), ob(gap=0.00001)] + [ob()] * 3)
    assert len(book.closed) == 1 and not book.open                                 # cooldown after a close


def test_critic_tags():
    book = PaperBook(Policy())
    run(book, [ob(kind="equities", status="afterHours", oi=100_000), ob(gap=-0.002, kind="equities")], step_h=8)
    t = book.closed[0]
    assert {"GAP_FLIPPED", "AFTER_HOURS", "THIN_MARKET"} <= set(t.tags)
    book = PaperBook(Policy(max_hold_h=12))
    run(book, [ob(gap=0.003), ob(gap=0.003), ob(gap=0.003, p_phx=2.02)], step_h=8)  # profit, then basis loss
    t = book.closed[0]
    assert t.peak_net > 0 and t.net < 0 and "GAVE_BACK" in t.tags
    pm = post_mortem([t])
    assert pm.n == 1 and pm.wins == 0 and pm.tags["GAVE_BACK"].n == 1
    t.funding_pnl = 100
    assert diagnose(t) == []                                                        # winners have no tags


# ---------------------------------------------------------------- learning
def test_rules_stay_inside_bounds():
    p = Policy()
    assert with_value(p, "confirm_n", 99).confirm_n == 6
    assert with_value(p, "entry_spread_8h", 1.0).entry_spread_8h == BOUNDS["entry_spread_8h"][1]
    assert with_value(p, "max_breakeven_h", 28.83).max_breakeven_h == 29.0
    assert apply_fix(p, ("exit_spread_8h", "mul", 2)).exit_spread_8h == pytest.approx(0.0001)
    assert apply_fix(Policy(exit_spread_8h=0.0), ("exit_spread_8h", "mul", 2)).exit_spread_8h == pytest.approx(0.00005)
    losers = [type("T", (), {"entry_breakeven_h": h})() for h in (40, 60, 80)]
    assert apply_fix(p, ("max_breakeven_h", "median", "entry_breakeven_h"), losers).max_breakeven_h == 60


def test_learning_improves_the_replay_and_every_change_passed_the_gate(tmp_path):
    agent, static = simulate(days=3, seed=7, db_path=str(tmp_path / "sim.db"))
    applied = agent.db.lessons(("applied",))
    assert applied, "the synthetic market has losing patterns the agent should fix"
    for e in applied:
        assert e["gain"] > 0 and e["gain_h1"] >= 0 and e["gain_h2"] >= 0
        assert e["cand_n"] >= 0.4 * e["base_n"] and e["evidence_n"] >= 3
    for name, (lo, hi) in BOUNDS.items():
        assert lo <= getattr(agent.policy, name) <= hi
    samples = agent.db.samples()
    assert replay(samples, agent.policy).net > replay(samples, agent.defaults).net
    assert static.net == pytest.approx(replay(samples, agent.defaults).net)


def test_no_change_without_evidence():
    samples = [(T0 + i * 300, [ob(gap=0.00005)]) for i in range(200)]
    r = review(T0 + 200 * 300, samples, Policy(), [])
    assert not r.changed and "trades" in r.skipped


def steady_gap_history(hours=48, gap=0.0015):
    return [(T0 + i * 300, [ob("AAA", gap=gap), ob("BBB", gap=-gap)]) for i in range(int(hours * 12))]


def test_a_lesson_that_now_costs_money_is_undone():
    samples = steady_gap_history()
    too_strict = Policy(entry_spread_8h=0.003)                                      # trades nothing here
    lesson = {"id": 1, "ts": T0 - 48 * H, "action": "applied", "param": "entry_spread_8h", "old": 0.0003,
              "new": 0.003}
    r = review(samples[-1][0], samples, too_strict, [lesson])
    assert r.after.entry_spread_8h == 0.0003
    e = r.entries[0]
    assert e["action"] == "reverted" and e["reverts"] == 1 and e["gain"] > 0
    young = {**lesson, "ts": samples[-1][0] - H}                                    # too recent to re-test
    assert review(samples[-1][0], samples, too_strict, [young]).after == too_strict


# ---------------------------------------------------------------- live agent, storage, messages
def test_obs_survive_the_database_round_trip(tmp_path):
    qs = [Quote(venue="phoenix", key="JTO", symbol="JTO", price=2.0, funding_8h=-0.00069, oi_usd=4e5, vol_usd=9e5,
                taker_fee=0.00035, status="active"),
          Quote(venue="bybit", key="JTO", symbol="JTO/USDT:USDT", price=2.001, funding_8h=0.0001, vol_usd=5e7,
                taker_fee=0.00055),
          Quote(venue="okx", key="JTO", symbol="JTO/USDT:USDT", price=1.999, funding_8h=0.00012, vol_usd=4e7,
                funding_assumed=True)]
    g = build_gaps(qs)[0]
    o = Obs.from_gap(g)
    assert o.gap_8h == pytest.approx(-0.00069 - 0.00011) and len(o.refs) == 2 and o.refs[1].assumed
    db = AgentDB(str(tmp_path / "a.db"))
    db.record(T0, [o])
    assert db.samples() == [(T0, [o])]
    assert json.loads(o.to_json())["g"] == o.gap_8h


def test_live_agent_matches_a_replay_of_its_own_history(tmp_path):
    s = SimSettings()
    s.agent_review_h = 10_000                                                       # no learning in this test
    stream = synthetic_gaps(days=1.5, step_s=300, seed=3)
    agent = Agent(s, AgentDB(str(tmp_path / "live.db")), now=stream[0][0])
    for ts, gaps in stream:
        agent.tick(ts, gaps)
    for t in agent.book.close_all(stream[-1][0], "END"):
        agent.db.save_trade(t)
    live = sorted((t.key, t.opened_ts, round(t.net, 9)) for t in agent.db.closed_trades())
    rep = sorted((t.key, t.opened_ts, round(t.net, 9)) for t in replay(agent.db.samples(), agent.policy).trades)
    assert live and live == rep


def test_agent_restarts_with_its_trades_and_rules(tmp_path):
    path = str(tmp_path / "r.db")
    agent, _ = simulate(days=2, seed=11, db_path=path)
    again = Agent(SimSettings(), AgentDB(path))
    assert again.version == agent.version and again.policy == agent.policy
    assert again.book.next_id == agent.book.next_id


def test_reports_and_alert_verdicts_render(tmp_path):
    agent, _ = simulate(days=2, seed=7, db_path=str(tmp_path / "v.db"))
    for text in (report.track(agent), report.journal(agent, 15), report.lessons(agent, now=agent.last_sample_ts)):
        assert len(text) < 4096 and "Paper" in text and "<b>" in text
    assert "Closed" in report.track(agent) and "Rules now" in report.lessons(agent)
    gaps = synthetic_gaps(days=0.1, seed=7)[-1][1]
    g = max(gaps, key=lambda x: abs(x.spread_8h or 0))
    v = agent.verdict(g)
    assert v.startswith("🤖 Paper agent:")
    text = fmt.alert(g, "FUNDING", v)
    assert v in text and text.endswith(fmt.DISCLAIMER)
    assert "/track" in fmt.HELP and "Paper agent" in fmt.ABOUT and len(fmt.ABOUT) < 4096


def test_learn_config_defaults_are_conservative():
    c = LearnConfig()
    assert c.max_changes <= 2 and c.min_evidence >= 3 and 0 < c.keep_trades < 1


# ---------------------------------------------------------------- fixes from the QA pass
def fake_gap(key="JTO", gap=0.0008, n_refs=10, payer=None):
    """A radar Gap stand-in with `n_refs` reference venues, highest volume first. Only venue number `payer` (default:
    the last, lowest volume) pays the side opposite Phoenix; the others match Phoenix's funding."""
    payer = n_refs - 1 if payer is None else payer
    from types import SimpleNamespace as NS
    phx = NS(symbol=key, kind="crypto", status="active", oi_usd=5e5, vol_usd=5e5, price=2.0, funding_8h=0.0001 + gap,
             taker_fee=0.00035)
    refs = [NS(venue=f"v{i}", price=2.0, funding_8h=0.0001 + (0 if i == payer else gap),
               taker_fee=0.0005, funding_assumed=False) for i in range(n_refs)]
    return NS(key=key, phx=phx, refs=refs, liquid=True, spread_8h=gap)


def test_all_default_venues_are_recorded_and_a_held_venue_is_never_dropped():
    g = fake_gap(n_refs=5)                                       # 4 CEXs + Hyperliquid, the default setup
    assert len(Obs.from_gap(g).refs) == 5
    g = fake_gap(n_refs=10)
    assert "v9" not in [r.venue for r in Obs.from_gap(g).refs]
    assert Obs.from_gap(g, keep="v9").ref("v9") is not None


def test_a_trade_hedged_on_a_low_volume_venue_keeps_being_marked(tmp_path):
    s = SimSettings()
    agent = Agent(s, AgentDB(str(tmp_path / "k.db")), now=T0)
    g = fake_gap(n_refs=10)
    o = Obs.from_gap(g, keep="v9")                               # the one venue paying the other side
    sig = signal(o, agent.policy)
    assert sig.ok and sig.ref.venue == "v9"
    from solperp.agent.paper import open_trade
    agent.book.open["JTO"] = open_trade(1, T0, o, sig, agent.policy, None, 0)
    for i in range(1, 13):                                       # one hour of checks
        agent.tick(T0 + i * 300, [g])
    t = agent.book.open.get("JTO")
    assert t is not None and t.checks == 12 and t.missing_since is None


def test_streaks_do_not_span_a_hole_in_the_data():
    book = PaperBook(Policy(confirm_n=2))
    book.step(T0, [ob(gap=0.0009)])
    book.step(T0 + 2 * H, [ob(gap=0.0009)])                      # bot was down for 2h: this is check 1 again
    assert not book.open
    book.step(T0 + 2 * H + 300, [ob(gap=0.0009)])
    assert "JTO" in book.open


def test_restart_remembers_recent_closes_for_the_reentry_wait(tmp_path):
    path = str(tmp_path / "w.db")
    agent = Agent(SimSettings(), AgentDB(path), now=T0)
    agent.book.step(T0, [ob()])
    agent.book.step(T0 + 300, [ob(gap=0.00001)])                 # gap closed: trade closes
    t = agent.book.closed[0]
    agent.db.save_trade(t)
    agent.db.set_meta("last_sample_ts", T0 + 300)
    again = Agent(SimSettings(), AgentDB(path))
    assert again.book.last_close["JTO"] == t.closed_ts
    assert "waits" in again.verdict(fake_gap(n_refs=2, payer=0), now=T0 + 600)
    again.book.step(T0 + 600, [ob()])
    assert not again.book.open                                   # still inside the 1h wait


def test_agent_report_does_not_create_agent_history(tmp_path, monkeypatch, capsys):
    import main
    from solperp.store import Store
    path = str(tmp_path / "radar-only.db")
    Store(path)                                                  # the radar has run, the agent never has
    monkeypatch.setenv("DB_PATH", path)
    with pytest.raises(SystemExit):
        main.agent_report()
    assert AgentDB(path).latest_policy() is None
