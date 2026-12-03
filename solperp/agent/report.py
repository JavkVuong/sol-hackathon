"""Telegram texts (HTML parse mode) for the paper agent: /track, /journal, /lessons."""
from __future__ import annotations

import re
import time

from ..fmt import esc, f8, hours, money, usd
from .critic import ERROR_TAGS
from .policy import BOUNDS, Policy

PAPER = "📝 Paper trading only: no wallets, no keys, no orders. Funding is estimated from published rates."

# rule -> (short name, value format, sentence for the current rules)
PARAM_LABEL = {
    "entry_spread_8h": ("entry gap", lambda v: f"{v * 100:.4f}%/8h",
                        lambda v: f"enter when the gap vs CEX median is at least {v * 100:.4f}%/8h"),
    "max_breakeven_h": ("pay-back limit", lambda v: hours(v),
                        lambda v: f"only if fees + slippage pay back within {hours(v)} at today's gap"),
    "min_oi_usd": ("min Phoenix OI", lambda v: usd(v), lambda v: f"Phoenix open interest at least {usd(v)}"),
    "confirm_n": ("confirmation checks", lambda v: str(int(v)),
                  lambda v: "enter on the first check" if int(v) == 1 else f"the gap must hold for {int(v)} checks in a row"),
    "skip_after_hours": ("after-hours stocks", lambda v: "skip" if v else "trade",
                         lambda v: "skip stocks/commodities while their market is closed" if v
                         else "trade stocks/commodities at any hour"),
    "exit_spread_8h": ("exit gap", lambda v: f"{v * 100:.4f}%/8h",
                       lambda v: f"exit when the collected gap falls under {v * 100:.4f}%/8h"),
    "max_hold_h": ("max hold", lambda v: hours(v), lambda v: f"hold at most {hours(v)}"),
    "stop_loss": ("stop-loss", lambda v: f"{v * 100:.1f}%", lambda v: f"stop out at a loss of {v * 100:.1f}% of notional"),
}


def _when(ts: float) -> str:
    return time.strftime("%d %b %H:%M UTC", time.gmtime(ts))


def track(agent) -> str:
    st = agent.stats()
    pm, opn, p = st["pm"], st["open"], agent.policy
    lines = ["📒 <b>Paper agent</b> · hedged funding carry, Phoenix vs the venue paying the other side",
             f"Rules v{agent.version} · ${p.notional_usd:,.0f} a leg · taker fees + {p.slippage_bps:g} bps slippage per fill",
             ""]
    if pm.n:
        avg_h = sum(t.hold_h for t in st["closed"]) / pm.n
        lines.append(f"<b>Closed</b>: {pm.n} trades · {pm.wins} won ({pm.win_rate:.0%}) · net <b>{money(pm.net)}</b> · "
                     f"avg hold {avg_h:.1f}h")
        lines.append(f"   funding {money(pm.funding)} · price legs {money(pm.price)} · fees+slippage {money(-pm.costs)}")
        sp = st["since_policy"]
        if agent.version and sp.n:
            lines.append(f"   since rules v{agent.version}: {sp.n} trades · net {money(sp.net)}")
    else:
        lines.append("No closed paper trades yet. The agent checks every "
                     f"{agent.s.agent_sample_s / 60:.0f} min and trades gaps its rules accept.")
    lines.append("")
    lines.append(f"<b>Open</b> ({len(opn)}):" if opn else "<b>Open</b>: none")
    for t in opn[:10]:
        lines.append(f"#{t.id} <b>{esc(t.symbol)}</b> {esc(t.side)} · {t.hold_h:.1f}h · collecting {f8(t.collecting_8h)}\n"
                     f"   funding {money(t.funding_pnl)} · price {money(t.price_pnl)} · net after exit costs "
                     f"<b>{money(t.net)}</b>")
    lines += ["", "/journal · /lessons", PAPER]
    return "\n".join(lines)


def journal(agent, n: int = 8) -> str:
    trades = agent.db.closed_trades(limit=n)
    lines = [f"📓 <b>Paper journal</b> · last {len(trades)} closed trades, newest first", ""]
    if not trades:
        lines.append("Nothing closed yet.")
    for t in trades:
        if sum(len(x) for x in lines) > 3300:              # stay under Telegram's 4096-character limit
            break
        mark = "✅" if t.net > 0 else "❌"
        lines.append(f"{mark} #{t.id} <b>{esc(t.symbol)}</b> {esc(t.side)} · {t.hold_h:.1f}h · exit {esc(t.exit_reason)}\n"
                     f"   entry gap {f8(t.entry_gap_8h)} · net <b>{money(t.net)}</b> (funding {money(t.funding_pnl)}, "
                     f"price {money(t.price_pnl)}, costs {money(-t.costs)})")
        if t.tags:
            lines.append("   why it lost: " + ", ".join(esc(x) for x in t.tags))
    seen = [k for k in ERROR_TAGS if any(k in t.tags for t in trades)]
    if seen:
        lines += [""] + [f"<b>{k}</b>: {esc(ERROR_TAGS[k])}" for k in seen]
    lines += ["", "/lessons shows what the agent changed because of them.", PAPER]
    return "\n".join(lines)


def lessons(agent, now: float | None = None) -> str:
    p, start = agent.policy, Policy.from_dict(agent.db.first_policy() or {}, agent.defaults)
    lines = ["🧠 <b>What the paper agent learned</b>",
             "Each change had to earn more on the replayed history than the old rule, in both halves of it.", "",
             f"<b>Rules now (v{agent.version})</b>"]
    for name in BOUNDS:
        short, f, sentence = PARAM_LABEL[name]
        v, v0 = getattr(p, name), getattr(start, name)
        was = "learned" if isinstance(v, bool) else f"started at {f(v0)}"
        lines.append(f"• {sentence(v)}" + (f" <i>({was})</i>" if v != v0 else ""))
    log = agent.db.lessons(("applied", "reverted"))
    rejected = len(agent.db.lessons(("rejected",)))
    lines += ["", f"<b>Changes</b> ({len(log)})" if log else "<b>Changes</b>: none yet"]
    if len(log) > 6:
        lines.append(f"… {len(log) - 6} earlier, latest 6:")
    for e in log[-6:]:
        short, f, _s = PARAM_LABEL[e["param"]]
        if e["action"] == "applied":
            lines.append(f"{_when(e['ts'])} ✅ {short}: {f(e['old'])} → <b>{f(e['new'])}</b>\n"
                         f"   from {esc(e['tag'])}: {e['evidence_n']} losing trades, {money(-e['evidence_usd'])} · "
                         f"replay {money(e['gain'])} ({money(e['gain_h1'])} / {money(e['gain_h2'])} by half)")
        else:
            lines.append(f"{_when(e['ts'])} ↩️ undid {short}: {f(e['old'])} → {f(e['new'])} · "
                         f"undoing it earns {money(e['gain'])} on replay")
    if rejected:
        lines.append(f"Ideas tested and rejected by the replay gate: {rejected}")
    lr = agent.last_review
    if lr:
        rp = lr.get("replayed") or {}
        extra = f" · skipped: {esc(lr['skipped'])}" if lr.get("skipped") else ""
        lines += ["", f"Last review {_when(lr['ts'])}: current rules over the last {rp.get('hours', 0):g}h of history → "
                      f"{rp.get('n', 0)} trades, net {money(rp.get('net', 0))}{extra}"]
    now = time.time() if now is None else now
    next_h = max(0.0, (agent.last_review_ts + agent.s.agent_review_h * 3600 - now) / 3600) \
        if agent.last_review_ts else agent.s.agent_review_h
    lines += [f"Next review in ~{next_h:.0f}h.", PAPER]
    return "\n".join(lines)


def review_summary(r) -> str:
    if r.skipped:
        return f"Review skipped: {esc(r.skipped)}."
    rp = r.replayed
    lines = [f"Review: current rules over {rp.get('hours', 0):g}h of history → {rp.get('n', 0)} trades, "
             f"net {money(rp.get('net', 0))}"]
    for e in r.entries:
        short, f, _s = PARAM_LABEL[e["param"]]
        icon = {"applied": "✅", "reverted": "↩️"}.get(e["action"], "✗")
        lines.append(f"{icon} {short} {f(e['old'])} → {f(e['new'])}: replay {money(e['gain'])}"
                     + (f" · {esc(e['why'])}" if e["action"] == "rejected" else ""))
    if not r.entries:
        lines.append("No losing pattern had enough evidence for a fix.")
    return "\n".join(lines[:20])


def plain(html_text: str) -> str:
    """Telegram HTML to console text (for main.py --agent-report / --agent-sim)."""
    return re.sub(r"</?[a-z]+>", "", html_text).replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
