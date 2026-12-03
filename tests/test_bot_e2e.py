"""End-to-end, offline: synthetic radar snapshots -> agent.on_refresh -> push_alerts -> every Telegram command.
A fake bot records what would be sent; each message is checked against Telegram's HTML rules and length limit.
Needs python-telegram-bot (in requirements.txt) but no token, no network. Run: python -m pytest -q"""
import asyncio
import html
import os
import re
import sys
import time
from html.parser import HTMLParser
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from solperp.agent.db import AgentDB                    # noqa: E402
from solperp.agent.runtime import Agent                 # noqa: E402
from solperp.agent.sim import SimSettings, synthetic_gaps   # noqa: E402
from solperp.bot import build_app, push_alerts          # noqa: E402
from solperp.service import Snapshot                    # noqa: E402
from solperp.store import Store                         # noqa: E402

OWNER, OTHER = 1, 2
TG_TAGS = {"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "a", "code", "pre", "blockquote", "tg-spoiler",
           "span", "tg-emoji"}


class _Check(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.stack, self.errors, self.text = [], [], []

    def handle_starttag(self, tag, attrs):
        if tag not in TG_TAGS:
            self.errors.append(f"tag <{tag}> is not allowed")
        self.stack.append(tag)

    def handle_endtag(self, tag):
        if not self.stack or self.stack.pop() != tag:
            self.errors.append(f"unbalanced </{tag}>")

    def handle_data(self, data):
        self.text.append(data)

    def handle_entityref(self, name):
        if name not in ("lt", "gt", "amp", "quot"):
            self.errors.append(f"entity &{name}; is not supported")
        self.text.append(html.unescape(f"&{name};"))

    def handle_charref(self, name):
        self.text.append(html.unescape(f"&#{name};"))


def telegram_html_problems(text: str) -> list[str]:
    """Problems Telegram would reject a parse_mode=HTML message for (or silently mangle)."""
    errors = []
    if re.search(r"&(?!(lt|gt|amp|quot|#\d+|#x[0-9a-fA-F]+);)", text):
        errors.append("bare & (must be &amp;)")
    if re.search(r"<(?!/?[a-z][a-z-]*[ >])", text):
        errors.append("bare < (must be &lt;)")
    p = _Check()
    p.feed(text)
    p.close()
    errors += p.errors + [f"<{t}> never closed" for t in p.stack]
    visible = "".join(p.text)
    if len(visible.encode("utf-16-le")) // 2 > 4096:
        errors.append(f"{len(visible)} characters, over Telegram's 4096 limit")
    if not visible.strip():
        errors.append("empty message")
    return errors


def test_validator_catches_bad_html():
    assert telegram_html_problems("<b>ok</b> &amp; fine") == []
    assert telegram_html_problems("P&L <b>x</b>")
    assert telegram_html_problems("<b>open")
    assert telegram_html_problems("<div>x</div>")
    assert telegram_html_problems("1 < 2")
    assert telegram_html_problems("x" * 5000)


class Settings(SimSettings):
    telegram_token = "123456:TEST-TOKEN-NOT-REAL"
    rate_per_min = 10_000
    owner_chat_id = str(OWNER)
    alert_chat_id = ""
    alert_max_per_cycle = 3
    alert_cooldown_h = 6


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kw):
        assert kw.get("parse_mode") == "HTML"
        self.sent.append((chat_id, text))


def fake_update(chat_id, sink):
    async def reply_text(text, **kw):
        assert kw.get("parse_mode") == "HTML"
        sink.append(text)
    return SimpleNamespace(effective_chat=SimpleNamespace(id=chat_id),
                           effective_message=SimpleNamespace(reply_text=reply_text))


def test_radar_agent_alerts_and_commands_end_to_end(tmp_path):
    asyncio.run(_e2e(str(tmp_path / "bot.db")))


async def _e2e(path):
    s = Settings()
    days = 2.0
    start = time.time() - days * 86400                  # recent, so /review's "last 7 days" covers the stream
    stream = synthetic_gaps(days, int(s.agent_sample_s), seed=3, start_ts=start)
    radar = SimpleNamespace(snapshot=None)
    store = Store(path)
    store.subscribe(OWNER)
    agent = Agent(s, AgentDB(path), now=stream[0][0])
    app = build_app(s, radar, store, agent=agent)
    cmds = {c: h.callback for h in app.handlers[0] for c in h.commands}
    for name in ("track", "journal", "lessons", "review", "status", "help", "about", "spreads", "perp"):
        assert name in cmds, name
    bot = FakeBot()
    fake_app = SimpleNamespace(bot=bot)
    replies = []

    async def command(name, *args, chat=OWNER):
        out = []
        await cmds[name](fake_update(chat, out), SimpleNamespace(args=list(args)))
        replies.extend((name, t) for t in out)
        return out

    reviews = 0
    for i, (ts, gaps) in enumerate(stream):
        # the radar refreshes every 90 s; the agent only acts every 5 min, so feed each check twice like the live loop
        for dt in (0, 90):
            snap = Snapshot(ts=ts + dt, quotes=[], gaps=gaps, counts={"phoenix": len(gaps)}, seconds=1.0)
            radar.snapshot = snap
            before = agent.last_review_ts
            await agent.on_refresh(snap)
            reviews += agent.last_review_ts != before and before != 0
            await push_alerts(fake_app, s, store, snap, agent)
        if i % 96 == 0:                                   # every 8 hours, a user reads everything
            for name, args in [("track", ()), ("journal", ()), ("journal", ("15",)), ("lessons", ()),
                               ("status", ()), ("spreads", ()), ("perp", ("SOL",))]:
                await command(name, *args)

    assert reviews >= 2, "scheduled reviews should have run every 12h of checks"
    assert agent.db.closed_trades(), "the agent should have closed paper trades on two days of synthetic gaps"

    # /review: owner only; others get no answer. A scheduled review right after it is skipped, not run twice.
    assert await command("review", chat=OTHER) == []
    out = await command("review")
    assert len(out) == 2 and "Replaying" in out[0] and "What the paper agent learned" in out[1]
    n_lessons = len(agent.db.lessons())
    assert await agent.review_async(agent.last_review_ts + 60, force=False) is None
    assert len(agent.db.lessons()) == n_lessons

    for name in ("help", "about", "track", "lessons"):
        await command(name)
    await command("journal", "99")                       # clamped to 15
    await command("journal", "abc")                      # ignored, default 8

    alerts = [t for _c, t in bot.sent]
    funding = [t for t in alerts if "funding gap" in t]
    assert funding and all("🤖 Paper agent:" in t for t in funding), "every FUNDING alert carries the agent's verdict"

    bad = [(name, p, t[:200]) for name, t in replies + [("alert", t) for t in alerts]
           for p in telegram_html_problems(t)]
    assert not bad, bad

    # a restart picks up the same rules, open trades and history
    again = Agent(s, AgentDB(path))
    assert again.version == agent.version and again.policy == agent.policy
    assert set(again.book.open) == set(agent.book.open)
