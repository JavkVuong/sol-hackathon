"""English Telegram messages (HTML parse mode). Every number shown says its unit."""
from __future__ import annotations

import html
import time

from .compare import Gap, phoenix_totals, top_basis, top_funding
from .model import Quote, venue_label

DISCLAIMER = "⚠️ Market data, not financial advice. Funding changes every hour."
KIND_LABEL = {"crypto": "crypto", "equities": "stocks/ETFs", "commodities": "commodities", "fx": "FX", "other": "other"}


def esc(s) -> str:
    return html.escape(str(s or ""), quote=False)


def usd(x) -> str:
    if x is None:
        return "n/a"
    a = abs(x)
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if a >= div:
            return f"${x / div:.2f}{suf}" if a < 10 * div else f"${x / div:.1f}{suf}"
    return f"${x:.0f}"


def price(x) -> str:
    if x is None:
        return "n/a"
    a = abs(x)
    if a >= 1000:
        return f"${x:,.0f}"
    if a >= 1:
        return f"${x:,.2f}"
    if a >= 0.01:
        return f"${x:.4f}"
    return f"${x:.8f}".rstrip("0")


def pct(x, d: int = 2, sign: bool = True) -> str:
    if x is None:
        return "n/a"
    return f"{x * 100:+.{d}f}%" if sign else f"{x * 100:.{d}f}%"


def f8(x, assumed: bool = False) -> str:
    if x is None:
        return "n/a"
    return ("≈" if assumed else "") + f"{x * 100:+.4f}%/8h"


def apr(x) -> str:
    return "n/a" if x is None else f"{x * 100:+.1f}% APR"


def hours(h) -> str:
    if h is None:
        return "n/a"
    if h < 48:
        return f"~{h:.0f}h"
    if h < 24 * 60:
        return f"~{h / 24:.1f} days"
    return "over 60 days"


def money(x) -> str:
    """Signed USD with cents, for P&L: +$2.91 / −$0.40."""
    if x is None:
        return "n/a"
    return f"{'+' if x >= 0 else '−'}${abs(x):,.2f}"


def bps(x) -> str:
    return "n/a" if x is None else f"{x * 1e4:.1f} bps"


def ago(ts: float) -> str:
    s = max(0, time.time() - ts)
    return f"{s:.0f}s ago" if s < 120 else f"{s / 60:.0f} min ago"


def _ref_name(g: Gap) -> str:
    return venue_label(g.best_ref.venue) if g.best_ref else "n/a"


def overview(snap) -> str:
    t = phoenix_totals(snap.quotes)
    kinds = " · ".join(f"{n} {KIND_LABEL.get(k, k)}" for k, n in sorted(t["by_kind"].items(), key=lambda kv: -kv[1]))
    lines = [
        f"🛰 <b>Solana Perps Radar</b> · Phoenix vs CEX · updated {ago(snap.ts)}",
        f"Phoenix: {t['markets']} markets ({kinds}) · OI {usd(t['oi_usd'])} · 24h vol {usd(t['vol_usd'])}",
        "",
        "<b>Biggest funding gaps</b> (Phoenix minus CEX median, per 8h)",
    ]
    tf = top_funding(snap.gaps, 5)
    if not tf:
        lines.append("• none above the liquidity filter right now")
    for i, g in enumerate(tf, 1):
        lines.append(f"{i}. <b>{esc(g.phx.symbol)}</b> {f8(g.phx.funding_8h)} vs {f8(g.ref_funding_8h)} → "
                     f"gap {f8(g.spread_8h)} ({apr(g.spread_apr)}) · OI {usd(g.phx.oi_usd)}")
    tb = top_basis(snap.gaps, 3)
    if tb:
        lines += ["", "<b>Biggest price gaps</b> (Phoenix vs CEX median)"]
        for g in tb:
            lines.append(f"• <b>{esc(g.phx.symbol)}</b> {pct(g.basis, 2)} · OI {usd(g.phx.oi_usd)}")
    tradfi = [g for g in snap.gaps if g.phx.kind != "crypto" and g.phx.funding_8h is not None and g.liquid]
    if tradfi:
        hot = sorted(tradfi, key=lambda g: -abs(g.phx.funding_8h))[:3]
        lines += ["", "<b>Stocks & commodities on Solana</b> (highest funding)"]
        for g in hot:
            lines.append(f"• <b>{esc(g.phx.symbol)}</b> {f8(g.phx.funding_8h)} ({apr(g.phx.apr)}) · {_status(g.phx)}")
    lines += ["", "/perp SOL · /spreads · /tradfi · /help", DISCLAIMER]
    return "\n".join(lines)


def _status(q: Quote) -> str:
    st = q.status or "active"
    return {"active": "market open", "afterHours": "after hours", "reopen": "reopening"}.get(st, esc(st))


def spreads(snap, n: int = 10) -> str:
    gs = top_funding(snap.gaps, n)
    lines = [f"📊 <b>Funding gaps: Phoenix vs other venues</b> · updated {ago(snap.ts)}",
             "Widest pair per asset, after round-trip taker fees.", ""]
    if not gs:
        lines.append("No liquid Phoenix market has a measurable gap right now.")
    for g in gs:
        lines.append(
            f"<b>{esc(g.phx.symbol)}</b> vs {esc(_ref_name(g))}: {f8(g.best_spread_8h)} ({apr(g.best_apr)})\n"
            f"   {esc(g.carry_side or '')} · fees pay back in {hours(g.breakeven_h)} · OI {usd(g.phx.oi_usd)}")
    lines += ["", "Break-even assumes today's gap holds; it rarely does for long.", DISCLAIMER]
    return "\n".join(lines)


def perp(snap, key: str) -> str:
    key = key.upper()
    g = snap.gap(key)
    if g is None:
        return (f"<b>{esc(key)}</b> is not listed on Phoenix (or has no live price). "
                f"Try /perp SOL, /perp NVDA, /perp GOLD or see /solperp.")
    q = g.phx
    name = f" · {esc(q.name)}" if q.name and q.name.upper() != q.symbol.upper() else ""
    alias = f" (= {esc(g.key)} on CEXs)" if q.symbol.upper().lstrip("K") != g.key and q.symbol[:1] != "k" else ""
    lines = [f"🔎 <b>{esc(q.symbol)}</b>{alias}{name} · {KIND_LABEL.get(q.kind, q.kind)} · updated {ago(snap.ts)}", ""]
    lines.append(f"<b>{venue_label('phoenix')}</b> {price(q.price)} · 24h {pct(q.change_24h, 1)}"
                 + (f" · {_status(q)}" if q.kind != "crypto" else ""))
    lines.append(f"   funding {f8(q.funding_8h)} ({apr(q.apr)}) · OI {usd(q.oi_usd)} · vol {usd(q.vol_usd)}"
                 f" · taker {bps(q.taker_fee)}")
    if q.premium is not None:
        lines.append(f"   mark vs oracle {pct(q.premium, 3)}")
    for r in g.refs[:6]:
        extra = f" · OI {usd(r.oi_usd)}" if r.oi_usd else ""
        lines.append(f"<b>{esc(venue_label(r.venue))}</b> {price(r.price)} · funding {f8(r.funding_8h, r.funding_assumed)}"
                     f" ({apr(r.apr)}) · vol {usd(r.vol_usd)}{extra}")
    if not g.refs:
        lines.append("No CEX or Hyperliquid market with a matching price — Phoenix-only asset.")
    lines.append("")
    if g.spread_8h is not None:
        lines.append(f"<b>Gap vs CEX median</b>: {f8(g.spread_8h)} ({apr(g.spread_apr)})"
                     + (f" · price {pct(g.basis, 2)}" if g.basis is not None else ""))
    if g.best_ref is not None and g.best_spread_8h:
        lines.append(f"<b>Widest pair</b>: Phoenix vs {esc(_ref_name(g))} {f8(g.best_spread_8h)} ({apr(g.best_apr)})")
        lines.append(f"   {esc(g.carry_side)} collects it · round-trip taker fees "
                     f"{pct(2 * ((q.taker_fee or 0) + (g.best_ref.taker_fee or 0)), 3, False)} → break-even {hours(g.breakeven_h)}")
    risks = ["Phoenix funding settles hourly and can flip sign"]
    if not g.liquid:
        risks.append(f"thin market (OI {usd(q.oi_usd)}, vol {usd(q.vol_usd)}) — slippage")
    elif (q.oi_usd or 0) < 1_000_000:
        risks.append(f"Phoenix OI only {usd(q.oi_usd)} — keep size small")
    if q.kind != "crypto":
        risks.append("stock/commodity perps keep trading when the real market is closed; prices then drift")
    if any(r.funding_assumed for r in g.refs):
        risks.append("≈ = venue did not report its funding interval, 8h assumed")
    lines.append("⚠️ Risks: " + "; ".join(risks) + ".")
    return "\n".join(lines)


def tradfi(snap, n: int = 12) -> str:
    gs = [g for g in snap.gaps if g.phx.kind != "crypto"]
    gs.sort(key=lambda g: -(g.phx.oi_usd or 0))
    lines = [f"🏛 <b>Stocks, commodities & FX on Solana (Phoenix)</b> · updated {ago(snap.ts)}",
             "Sorted by open interest. Gap = Phoenix funding minus CEX median.",
             "Many CEX stock perps charge 0% funding, so for stocks the gap is mostly Phoenix's own funding.", ""]
    if not gs:
        lines.append("No non-crypto markets in the latest snapshot.")
    for g in gs[:n]:
        q = g.phx
        cex = f" · gap {f8(g.spread_8h)}" if g.spread_8h is not None else " · no CEX match"
        lines.append(f"<b>{esc(q.symbol)}</b> {price(q.price)} · {f8(q.funding_8h)} ({apr(q.apr)}) · OI {usd(q.oi_usd)}"
                     f" · {_status(q)}{cex}")
    lines += ["", "Use /perp NVDA (or any symbol) for every venue.", DISCLAIMER]
    return "\n".join(lines)


def alert(g: Gap, kind: str, extra: str = "") -> str:
    if kind == "FUNDING":
        head = (f"🚨 <b>{esc(g.phx.symbol)}</b> funding gap {f8(g.spread_8h)} ({apr(g.spread_apr)})\n"
                f"Phoenix {f8(g.phx.funding_8h)} vs CEX median {f8(g.ref_funding_8h)}")
        if g.best_ref is not None:
            head += (f"\nWidest: vs {esc(_ref_name(g))} {f8(g.best_spread_8h)} · {esc(g.carry_side)} · "
                     f"break-even {hours(g.breakeven_h)}")
    else:
        head = f"🚨 <b>{esc(g.phx.symbol)}</b> price gap {pct(g.basis, 2)} between Phoenix and CEX median"
    extra = f"\n{extra}" if extra else ""
    return head + f"\nOI {usd(g.phx.oi_usd)} · vol {usd(g.phx.vol_usd)} · /perp {esc(g.phx.symbol)}{extra}\n{DISCLAIMER}"


def _when(ts: float, now: float) -> str:
    d = (ts - now) / 86400
    day = time.strftime("%b %d", time.gmtime(ts - 5 * 3600))          # Kalshi deadlines are US Eastern
    return f"{day} ({d:.1f} days)" if d >= 1 else f"{day} ({d * 24:.0f}h)"


def _prob(x) -> str:
    if x is None:
        return "  n/a"
    if 0 < x < 0.005:
        return "  <1%"
    return f"{x * 100:4.0f}%"


def _pts(x) -> str:
    if x is None:
        return "  n/a"
    v = round(x * 100)
    return f"{v:+5d}" if v else "    0"


def odds(board, max_rows: int = 8) -> str:
    """Kalshi one-touch prices next to the probability Phoenix's own volatility implies."""
    a = esc(board.asset)
    lines = [f"🎯 <b>{a} Perp Odds</b> — Kalshi one-touch vs Phoenix perps",
             f"Phoenix {price(board.spot)} · Phoenix realized vol (7d) "
             f"{'n/a' if board.vol is None else f'{board.vol * 100:.0f}%'} a year"]
    for direction, q in (("down", "trade below"), ("up", "trade above")):
        rows = board.side(direction)
        if not rows:
            continue
        by_event: dict[str, list] = {}
        for r in rows:
            by_event.setdefault(r.c.event_ticker, []).append(r)
        for ev_rows in by_event.values():
            c0 = ev_rows[0].c
            lines.append(f"\n<b>Will {a} {q}… before {_when(c0.close_ts, board.ts)}?</b>")
            table = ["Strike    Kalshi Perps  Gap K-vol"]
            for r in ev_rows[:max_rows]:
                if r.touched:
                    table.append(f"{price(r.c.strike):<9} already crossed on Phoenix")
                    continue
                kv = "  n/a" if r.kalshi_vol is None else f"{r.kalshi_vol * 100:4.0f}%"
                table.append(f"{price(r.c.strike):<9} {_prob(r.c.mid)} {_prob(r.model_p)} {_pts(r.gap)} {kv}")
            lines.append("<pre>" + esc("\n".join(table)) + "</pre>")
    fear = board.fear()
    if fear is not None:
        word = ("more volatility than" if fear > 1.05 else "less volatility than" if fear < 0.95
                else "about the same volatility as")
        lines.append(f"🌡️ Fear gauge {fear:.2f}× — Kalshi traders price {word} {a} has shown on "
                     f"Phoenix over the last 7 days.")
    lines.append("Kalshi = mid price of a $1 contract (= the crowd's probability). Perps = probability from Phoenix "
                 "price and volatility, no view on direction. Gap = Kalshi − Perps, in points. K-vol = volatility "
                 "the Kalshi price implies.")
    lines.append(f"/guard {a} long 5x 1000 — price liquidation cover for a position")
    lines.append(DISCLAIMER_ODDS)
    return "\n".join(lines)


def cover(cv, reason: str, pos, board) -> str:
    a = esc(pos.asset)
    lev = pos.notional_usd / pos.margin_usd if pos.margin_usd and not pos.cross else None
    dist = pos.liq_price / board.spot - 1
    est = " (estimate)" if pos.liq_is_estimate else " (from Phoenix)"
    tag = " · cross margin" if pos.cross else (f" {lev:.1f}×" if lev else "")
    lines = [f"🛡️ <b>Liquidation cover — {a} {pos.side}</b>{tag}",
             f"Entry {price(pos.entry)} · now {price(board.spot)} · liquidation {price(pos.liq_price)}{est}, "
             f"{pct(dist, 1)} from now",
             f"Loss if liquidated ≈ {usd(pos.margin_usd)} · position {usd(pos.notional_usd)} · {esc(pos.source)}"]
    if cv is None:
        lines.append("\n" + esc(reason))
        return "\n".join(lines + [DISCLAIMER_ODDS])
    c, r = cv.row.c, cv.row
    word = "below" if c.direction == "down" else "above"
    odds_bits = [f"Kalshi ≤{c.mid * 100:.0f}% (price of the {price(c.strike)} contract)"] if c.mid is not None else []
    if cv.liq_p is not None:
        odds_bits.append(f"Phoenix volatility {cv.liq_p * 100:.0f}% (at your exact liquidation price)")
    if odds_bits:
        lines.append(f"\n🎲 <b>Chance of liquidation before {_when(c.close_ts, board.ts)}</b>: " + " · ".join(odds_bits))
    lines += [
        f"\n<b>Cover:</b> Kalshi “{esc(c.title)}” — <b>{word} {price(c.strike)}</b>",
        f"Pays $1 per contract if {a} trades {word} {price(c.strike)} at any time before {_when(c.close_ts, board.ts)}. "
        f"Your liquidation needs {a} {word} {price(pos.liq_price)}, so it cannot happen without this paying first "
        f"(the {pct(abs(c.strike / pos.liq_price - 1), 1, sign=False)} gap absorbs Kalshi's smoothed price index).",
        f"Buy {cv.contracts} × {c.ask * 100:.0f}¢ = {usd(cv.cost)} + Kalshi fee ${cv.fee:.2f} → pays "
        f"{usd(cv.payout)} if triggered.",
        f"Cost of cover: {pct(cv.total / pos.margin_usd, 0, sign=False)} of the loss it covers.",
    ]
    if abs(c.strike / pos.liq_price - 1) > 0.05:
        lines.append(f"ℹ️ Kalshi has no strike closer to your liquidation price, so this contract also pays in many "
                     f"cases where you are not liquidated — that is part of what it costs.")
    if cv.fair_cost is not None and r.model_p is not None:
        diff = (c.ask - r.model_p) * 100
        lines.append(f"Phoenix-vol fair price {r.model_p * 100:.0f}¢ → Kalshi asks "
                     f"{abs(diff):.0f} points {'more' if diff > 0 else 'less'} than Phoenix's own volatility implies.")
    if cv.thin:
        lines.append(f"⚠️ Only {c.ask_size:.0f} contracts are offered at that price; a bigger order pays more.")
    if pos.cross:
        lines.append("⚠️ Cross margin: your liquidation price moves with your other positions. /watch keeps it "
                     "checked.")
    lines += ["⚠️ Cover lasts only until the contract's deadline. Buying Kalshi contracts on Solana goes through DFlow "
              "and needs a Proof-verified wallet; not available in the US and some other countries.",
              DISCLAIMER_ODDS]
    return "\n".join(lines)


DISCLAIMER_ODDS = "Market data and a pricing model, not financial advice."

HELP = """🛡️ <b>TouchGuard</b> — liquidation odds and cover for Phoenix perps, priced by Kalshi

/guard SOL long 5x 200 [ENTRY] — chance this position is liquidated before the Kalshi deadline, and the Kalshi contract that pays before the liquidation can happen (asset, long|short, leverage, margin in $)
/guard &lt;WALLET&gt; — the same for every open Phoenix position of a Solana wallet (public data, no keys)
/watch &lt;same as /guard&gt; — I re-check every 10 min and message you only when the risk rises · /watch list · /watch off
/odds SOL — every Kalshi one-touch strike vs what Phoenix volatility implies, plus the fear gauge
Assets: BTC, ETH, SOL, XRP, DOGE, BNB, HYPE, ZEC, NEAR, TON

<b>Solana Perps Radar</b> (Phoenix vs Binance, Bybit, OKX, Bitget, Hyperliquid)
/solperp — overview · /perp SOL — one asset on every venue · /spreads — funding gaps
/tradfi — stock, commodity and FX perps on Solana · /alerts on|off · /about — sources and method

<b>Paper agent</b> (funding carry, paper money only)
/track — open and closed paper trades, P&amp;L after fees · /journal — last trades and why the losers lost · /lessons — the rules it changed

Reads public data only. Never asks for keys, never trades real money. Not financial advice."""

ABOUT = """<b>How it works</b>
• TouchGuard: Kalshi one-touch contracts (public API) pay $1 if the price trades beyond a strike at any time before the deadline — the same event that liquidates a position. Probabilities come from Phoenix's price and 7-day volatility (driftless barrier model); liquidation prices from Phoenix's public trader state, or estimated from your leverage.
• Phoenix stats from the public Phoenix API (perp-api.phoenix.trade), refreshed every ~90 s.
• CEX prices and funding through ccxt (public endpoints only); Hyperliquid from its public info API.
• Funding is converted to the same unit everywhere: % of notional per 8 hours. Phoenix and Hyperliquid charge hourly,
  many CEX perps every 8h, 4h or 1h.
• A venue only counts as the same asset when its price is within 5% of Phoenix (same ticker ≠ same coin).
• Break-even = round-trip taker fees on both venues ÷ the current funding gap per hour. Funding moves, so treat it as
  an upper bound on how fast a gap must close to be worth anything.


<b>Paper agent</b>
• Every 5 min it records the gaps and paper-trades the ones its rules accept as a hedged pair (short the leg that
  pays more funding, long the other, same notional), charging taker fees and slippage on every fill.
• Every closed loser gets tags (spike entry, gap flipped, fees not covered, basis loss, after hours…). Every 12h it
  tries fixes for its costliest mistakes and keeps a change only if replaying the recorded history with it earns
  more, in both halves of the history (at most two changes per review, and a change that stops paying is undone).
  Paper only: nothing is ever sent to an exchange.

Source (all rights reserved): github.com/JavkVuong/sol-hackathon"""
