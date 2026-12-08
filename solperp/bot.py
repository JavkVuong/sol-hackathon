"""Public Telegram bot. Every command is read-only and answers from the cached snapshot."""
from __future__ import annotations

import logging
import time

from telegram import LinkPreviewOptions, Update
from telegram.constants import ParseMode
from telegram.error import Forbidden
from telegram.ext import Application, CommandHandler, ContextTypes

from . import fmt
from .agent import report as agent_report
from .ratelimit import RateLimiter
from .service import pick_alerts

log = logging.getLogger("bot")
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
WARMING = "⏳ First data refresh is still running — try again in a minute."
AGENT_OFF = "The paper agent is switched off on this bot (AGENT_ENABLED=false)."


def build_app(settings, radar, store, post_init=None, post_shutdown=None, agent=None, desk=None) -> Application:
    b = Application.builder().token(settings.telegram_token)
    if post_init is not None:
        b = b.post_init(post_init)
    if post_shutdown is not None:
        b = b.post_shutdown(post_shutdown)
    app = b.build()
    rl = RateLimiter(settings.rate_per_min)

    async def send(update: Update, text: str):
        await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, link_preview_options=NO_PREVIEW)

    async def gate(update: Update) -> bool:
        chat = update.effective_chat
        if chat is None or update.effective_message is None:
            return False
        if not rl.allow(chat.id):
            await send(update, "Slow down a little — max %d commands per minute." % settings.rate_per_min)
            return False
        return True

    def snap_or_none():
        return radar.snapshot

    async def help_(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if await gate(update):
            await send(update, fmt.HELP)

    async def about(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if await gate(update):
            await send(update, fmt.ABOUT)

    async def solperp(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await gate(update):
            return
        s = snap_or_none()
        await send(update, fmt.overview(s) if s else WARMING)

    async def perp(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await gate(update):
            return
        s = snap_or_none()
        if not s:
            await send(update, WARMING)
            return
        if not context.args:
            await send(update, "Usage: /perp SYMBOL — e.g. /perp SOL, /perp NVDA, /perp GOLD")
            return
        await send(update, fmt.perp(s, context.args[0][:20]))

    async def spreads(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await gate(update):
            return
        s = snap_or_none()
        n = 10
        if context.args and context.args[0].isdigit():
            n = max(1, min(20, int(context.args[0])))
        await send(update, fmt.spreads(s, n) if s else WARMING)

    async def tradfi(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await gate(update):
            return
        s = snap_or_none()
        await send(update, fmt.tradfi(s) if s else WARMING)

    async def alerts(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await gate(update):
            return
        arg = (context.args[0].lower() if context.args else "")
        cid = update.effective_chat.id
        if arg == "on":
            store.subscribe(cid)
            await send(update, "🔔 Alerts on. You get a message when a large Phoenix vs CEX gap opens "
                               f"(funding ≥ {settings.alert_spread_8h * 100:.3f}%/8h or price ≥ {settings.alert_basis * 100:.2f}%, "
                               f"max {settings.alert_max_per_cycle} per check, same asset at most every "
                               f"{settings.alert_cooldown_h:g}h). /alerts off to stop.")
        elif arg == "off":
            store.unsubscribe(cid)
            await send(update, "🔕 Alerts off.")
        else:
            on = cid in set(store.subscribers())
            await send(update, f"Alerts are {'on' if on else 'off'}. Use /alerts on or /alerts off.")

    async def odds(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await gate(update):
            return
        if desk is None:
            return
        asset = (context.args[0] if context.args else "SOL")[:12]
        try:
            await send(update, await desk.odds_text(asset))
        except Exception as e:
            log.warning("odds %s failed: %s", asset, e)
            await send(update, "Could not load Kalshi or Phoenix data right now — try again in a minute.")

    async def guard(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await gate(update):
            return
        if desk is None:
            return
        try:
            for text in await desk.guard_texts([a[:64] for a in (context.args or [])][:5]):
                await send(update, text)
        except Exception as e:
            log.warning("guard failed: %s", e)
            await send(update, "Could not load Kalshi or Phoenix data right now — try again in a minute.")

    async def watch(update: Update, context: ContextTypes.DEFAULT_TYPE):
        from .watch import MAX_WATCHES_PER_CHAT, normalize_spec, positions_for, risk_level

        if not await gate(update) or desk is None:
            return
        cid = update.effective_chat.id
        args = [a[:64] for a in (context.args or [])][:5]
        mine = store.watches(cid)
        if not args or args[0].lower() == "list":
            if not mine:
                await send(update, "No watches. Add one: /watch SOL long 5x 200 71 or /watch &lt;wallet&gt;")
            else:
                await send(update, "Watching:\n" + "\n".join(f"• {fmt.esc(s)}" for _, _, s in mine) +
                           "\n/watch off to stop all.")
            return
        if args[0].lower() == "off":
            n = store.remove_watches(cid)
            await send(update, f"Stopped {n} watch(es).")
            return
        if len(mine) >= MAX_WATCHES_PER_CHAT:
            await send(update, f"Max {MAX_WATCHES_PER_CHAT} watches per chat. /watch off to reset.")
            return
        try:
            spot = None
            if len(args) == 4:                                   # manual spec without entry: freeze today's price
                spot = (await desk.board(args[0])).spot
            spec = normalize_spec(args, spot)
            positions = await positions_for(desk, spec)
        except ValueError as e:
            await send(update, fmt.esc(str(e)))
            return
        except Exception as e:
            log.warning("watch add failed: %s", e)
            await send(update, "Could not load Phoenix or Kalshi data right now — try again in a minute.")
            return
        if not positions:
            await send(update, "Nothing to watch: no open Phoenix position with a liquidation price on an asset "
                               "Kalshi covers.")
            return
        wid = store.add_watch(cid, spec)
        lines = []
        for p in positions:
            level, prob, dist = risk_level(p, await desk.board(p.asset))
            store.set_watch_level(wid, f"{p.asset}:{p.side}", level)
            lines.append(f"• {fmt.esc(p.asset)} {p.side}: {('calm', 'watch', 'danger', 'critical')[level]} — "
                         f"liquidation {fmt.price(p.liq_price)}, {fmt.pct(dist, 1, sign=False)} away")
        await send(update, "👀 Watching (checked every 10 min; you hear from me only when risk goes up):\n" +
                   "\n".join(lines))

    async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if settings.owner_chat_id and str(update.effective_chat.id) != str(settings.owner_chat_id):
            return
        s = snap_or_none()
        if not s:
            await send(update, WARMING + (f"\nLast error: {fmt.esc(radar.last_error)}" if radar.last_error else ""))
            return
        venues = " · ".join(f"{fmt.esc(k)} {v}" for k, v in s.counts.items())
        errs = "\n".join(f"• {fmt.esc(k)}: {fmt.esc(v)}" for k, v in s.errors.items()) or "none"
        extra = ""
        if agent:
            lo, hi, n = agent.db.history_span()
            span = f"{(hi - lo) / 3600:.1f}h" if lo else "none yet"
            extra = (f"\nAgent: rules v{agent.version} · {len(agent.book.open)} open · history {n} checks ({span})"
                     f" · last check {fmt.ago(agent.last_sample_ts) if agent.last_sample_ts else 'never'}")
        await send(update, f"Updated {fmt.ago(s.ts)} in {s.seconds:.1f}s\nQuotes: {venues}\nGaps: {len(s.gaps)} · "
                           f"subscribers {len(store.subscribers())}{extra}\nVenue errors:\n{errs}")

    async def track(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if await gate(update):
            await send(update, agent_report.track(agent) if agent else AGENT_OFF)

    async def journal(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await gate(update):
            return
        n = 8
        if context.args and context.args[0].isdigit():
            n = max(1, min(15, int(context.args[0])))
        await send(update, agent_report.journal(agent, n) if agent else AGENT_OFF)

    async def lessons(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if await gate(update):
            await send(update, agent_report.lessons(agent) if agent else AGENT_OFF)

    async def review(update: Update, context: ContextTypes.DEFAULT_TYPE):
        """Owner only: run a learning review now instead of waiting for the next scheduled one."""
        if not settings.owner_chat_id or str(update.effective_chat.id) != str(settings.owner_chat_id) or not agent:
            return
        await send(update, "🧠 Replaying the recorded history with candidate fixes…")
        r = await agent.review_async(time.time())
        await send(update, agent_report.review_summary(r) + "\n\n" + agent_report.lessons(agent))

    for name, fn in [("start", help_), ("help", help_), ("about", about), ("solperp", solperp), ("perp", perp),
                     ("spreads", spreads), ("tradfi", tradfi), ("alerts", alerts), ("status", status),
                     ("track", track), ("journal", journal), ("lessons", lessons), ("review", review),
                     ("odds", odds), ("guard", guard), ("watch", watch)]:
        app.add_handler(CommandHandler(name, fn))
    return app


async def watch_loop(app: Application, desk, store, interval_s: float = 600):
    """The agent: every `interval_s`, re-check every watched position and message only when risk rises."""
    import asyncio

    from .watch import check_all

    async def deliver(chat_id, text):
        try:
            await app.bot.send_message(chat_id, text, parse_mode=ParseMode.HTML, link_preview_options=NO_PREVIEW)
        except Forbidden:
            store.remove_watches(chat_id)
        except Exception as e:
            log.warning("watch alert to %s failed: %s", chat_id, e)

    while True:
        try:
            n = await check_all(desk, store, deliver)
            if n:
                log.info("watch: sent %d alert(s)", n)
        except Exception as e:                                   # never let the agent die
            log.warning("watch pass failed: %s", e)
        await asyncio.sleep(interval_s)


def seed_alerts(snap, store) -> int:
    """Mark every gap that is already open at start-up as seen, so alerts are only about gaps that open later."""
    n = 0
    for g in snap.gaps:
        for kind in g.flags:
            if not store.recent_alert(g.key, kind, 1e6):
                store.log_alert(g.key, kind, "seen at start-up")
                n += 1
    return n


async def push_alerts(app: Application, settings, store, snap, agent=None) -> tuple[int, int]:
    """Send new alerts to subscribers (and the optional public channel).
    Returns (new gaps found, messages delivered)."""
    picks = pick_alerts(snap, store, settings.alert_max_per_cycle, settings.alert_cooldown_h)
    if not picks:
        return 0, 0
    targets = list(store.subscribers())
    if settings.alert_chat_id:
        targets.append(settings.alert_chat_id)
    delivered = 0
    for g, kind in picks:
        verdict = ""
        if agent is not None and kind == "FUNDING":
            try:
                verdict = agent.verdict(g)
            except Exception as e:                              # the alert matters more than the agent's note
                log.warning("agent verdict failed for %s: %s", g.key, e)
        text = fmt.alert(g, kind, verdict)
        store.log_alert(g.key, kind, text)
        for chat_id in targets:
            try:
                await app.bot.send_message(chat_id, text, parse_mode=ParseMode.HTML, link_preview_options=NO_PREVIEW)
                delivered += 1
            except Forbidden:                                   # user blocked the bot
                store.unsubscribe(chat_id)
            except Exception as e:
                log.warning("alert to %s failed: %s", chat_id, e)
    return len(picks), delivered
