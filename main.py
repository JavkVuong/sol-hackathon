"""TouchGuard (liquidation odds and cover) + Solana Perps Radar — entry point.

    python main.py                          run the Telegram bot (needs TELEGRAM_BOT_TOKEN in .env)
    python main.py --once                   one refresh, print the overview and per-venue counts, then exit
    python main.py --odds SOL               print the Perp Odds board for one asset (live Phoenix + Kalshi data)
    python main.py --guard SOL long 5x 200  print the liquidation cover for a position (or --guard <wallet>)
    python main.py --agent-report           print the paper agent's trades and lessons from the database
    python main.py --agent-sim [DAYS]       run the paper agent on SYNTHETIC data to show how it learns
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys

from solperp.config import Settings
from solperp.hyperliquid import HyperliquidFeed
from solperp.phoenix import PhoenixFeed
from solperp.service import Radar
from solperp.store import Store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("main")


def make_radar(s: Settings) -> Radar:
    from solperp.cexfeed import CexFeed

    others = [CexFeed(x, s.cex_min_vol_usd) for x in s.cex_exchanges]
    if s.hyperliquid:
        others.append(HyperliquidFeed())
    return Radar(PhoenixFeed(), others, s)


async def once():
    from solperp import fmt

    s = Settings()
    radar = make_radar(s)
    try:
        snap = await radar.refresh()
        print(f"refresh {snap.seconds:.1f}s · counts {snap.counts} · errors {snap.errors}\n")
        print("Unit check — funding per 8h on every venue (BTC/ETH/SOL should sit near +0.01%/8h on most venues):")
        bad = 0
        for key in ("BTC", "ETH", "SOL"):
            row = [f"{q.venue} {fmt.f8(q.funding_8h, q.funding_assumed)}" for q in snap.quotes if q.key == key]
            print(f"  {key}: " + " · ".join(row))
        compared = [q for g in snap.gaps for q in [g.phx, *g.refs]]        # only quotes that are actually compared
        for q in compared:
            if q.funding_8h is not None and abs(q.funding_8h) > 0.02:           # >2 %/8h on a compared market: check units
                bad += 1
                print(f"  ⚠️ suspicious funding {q.venue} {q.symbol} {fmt.f8(q.funding_8h)}")
        matched = sum(1 for g in snap.gaps if g.refs)
        print(f"\nPhoenix markets matched to at least one other venue: {matched}/{len(snap.gaps)}")
        print("RESULT:", "PASS" if snap.counts.get("phoenix") and matched and not bad else "CHECK THE LINES ABOVE")
        print("\n" + fmt.overview(snap))
    finally:
        await radar.close()


def make_agent(s: Settings):
    if not s.agent_enabled:
        return None
    from solperp.agent.db import AgentDB
    from solperp.agent.runtime import Agent

    return Agent(s, AgentDB(s.db_path))


def agent_report():
    from solperp.agent import report

    from solperp.agent.db import AgentDB
    from solperp.agent.runtime import Agent

    s = Settings()
    db = AgentDB(s.db_path) if os.path.exists(s.db_path) else None
    if db is None or db.latest_policy() is None:       # read-only: never start the agent's history from a report
        sys.exit(f"No agent data in {s.db_path} (is AGENT_ENABLED=false, or has the bot not run yet?)")
    agent = Agent(s, db)
    for text in (report.track(agent), report.journal(agent, 15), report.lessons(agent)):
        print(report.plain(text) + "\n")


def agent_sim(days: float):
    from solperp.agent import report
    from solperp.agent.critic import post_mortem
    from solperp.agent.sim import START_TS, simulate
    from solperp.fmt import money

    print(f"SYNTHETIC DATA: {days:g} days of made-up Phoenix vs CEX funding gaps, to show how the agent learns.\n"
          "These numbers say nothing about real returns.\n")
    agent, static = simulate(days)
    closed = agent.db.closed_trades()
    for text in (report.track(agent), report.journal(agent, 6), report.lessons(agent, now=agent.last_sample_ts)):
        print(report.plain(text) + "\n")
    print("=" * 72)
    by_day: dict[int, list] = {}
    for t in closed:
        by_day.setdefault(int((t.opened_ts - START_TS) // 86400), []).append(t.net)
    print("Net P&L by day of entry (learning agent): " +
          " · ".join(f"day {d + 1} {money(sum(v))} ({len(v)} trades)" for d, v in sorted(by_day.items())))
    pm = post_mortem(closed)
    print(f"Learning agent: {pm.n} trades, {pm.wins} won, net {money(pm.net)}")
    print(f"Same start rules, never learning: {static.n} trades, {static.wins} won, net {money(static.net)}")


def _plain(text: str) -> str:
    import html
    import re

    return html.unescape(re.sub(r"<[^>]+>", "", text))


async def odds_cli(args: list[str]):
    from solperp.desk import OddsDesk

    desk = OddsDesk()
    if args and args[0] == "--guard":
        for t in await desk.guard_texts(args[1:]):
            print(_plain(t) + "\n")
    else:
        print(_plain(await desk.odds_text(args[1] if len(args) > 1 else "SOL")))


def run_bot():
    from solperp.bot import build_app, push_alerts, seed_alerts, watch_loop
    from solperp.desk import OddsDesk

    s = Settings()
    if not s.telegram_token:
        sys.exit("TELEGRAM_BOT_TOKEN is missing in .env")
    radar, store = make_radar(s), Store(s.db_path)
    agent = make_agent(s)
    desk = OddsDesk(radar=radar)

    async def post_init(application):
        state = {"seeded": False}

        async def on_refresh(snap):
            if agent is not None:
                try:
                    await agent.on_refresh(snap)
                except Exception:                       # the radar and its alerts keep running whatever happens
                    log.exception("paper agent failed")
            if not state["seeded"]:                       # gaps already open at start-up are not news
                state["seeded"] = True
                log.info("alerts: %d gap(s) already open at start-up marked as seen", seed_alerts(snap, store))
                return
            new, delivered = await push_alerts(application, s, store, snap, agent)
            if new:
                log.info("alerts: %d new gap(s), %d message(s) delivered to %d subscriber(s)", new, delivered,
                         len(store.subscribers()))

        application.bot_data["radar_task"] = asyncio.create_task(radar.run(on_refresh))
        application.bot_data["watch_task"] = asyncio.create_task(watch_loop(application, desk, store))

    async def post_shutdown(application):
        for name in ("radar_task", "watch_task"):
            t = application.bot_data.get(name)
            if t:
                t.cancel()
        await radar.close()

    app = build_app(s, radar, store, post_init=post_init, post_shutdown=post_shutdown, agent=agent, desk=desk)
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    if "--once" in sys.argv:
        asyncio.run(once())
    elif "--agent-report" in sys.argv:
        agent_report()
    elif "--agent-sim" in sys.argv:
        rest = sys.argv[sys.argv.index("--agent-sim") + 1:]
        agent_sim(float(rest[0]) if rest and rest[0].replace(".", "", 1).isdigit() else 5)
    elif len(sys.argv) > 1 and sys.argv[1] in ("--odds", "--guard"):
        asyncio.run(odds_cli(sys.argv[1:]))
    else:
        run_bot()
