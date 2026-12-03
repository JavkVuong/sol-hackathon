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


def build_app(settings, radar, store, post_init=None, post_shutdown=None, agent=None) -> Application:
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
                     ("track", track), ("journal", journal), ("lessons", lessons), ("review", review)]:
        app.add_handler(CommandHandler(name, fn))
    return app


async def push_alerts(app: Application, settings, store, snap, agent=None) -> int:
    """Send new alerts to subscribers (and the optional public channel). Returns how many alerts went out."""
    picks = pick_alerts(snap, store, settings.alert_max_per_cycle, settings.alert_cooldown_h)
    if not picks:
        return 0
    targets = list(store.subscribers())
    if settings.alert_chat_id:
        targets.append(settings.alert_chat_id)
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
            except Forbidden:                                   # user blocked the bot
                store.unsubscribe(chat_id)
            except Exception as e:
                log.warning("alert to %s failed: %s", chat_id, e)
    return len(picks)
