"""The live agent: hooks into the radar's refresh loop, records history, runs the paper book, reviews itself.

    agent = Agent(settings, AgentDB(settings.db_path))
    events = await agent.on_refresh(snapshot)     # every radar refresh; acts every AGENT_SAMPLE_S seconds
    agent.verdict(gap)                            # one line for alerts: would the agent trade this gap, and why not
"""
from __future__ import annotations

import asyncio
import logging
import time

from ..fmt import money
from ..model import venue_label
from .critic import post_mortem
from .db import AgentDB, load_samples
from .learner import LearnConfig, ReviewResult, review
from .obs import Obs, worth_recording
from .paper import PaperBook
from .policy import Policy, signal

log = logging.getLogger("agent")
REPLAY_DAYS = 7
MIN_REVIEW_HISTORY_H = 12


class Agent:
    def __init__(self, settings, db: AgentDB, cfg: LearnConfig | None = None, now: float | None = None):
        self.s, self.db, self.cfg = settings, db, cfg or LearnConfig()
        self.defaults = Policy.from_settings(settings)
        now = time.time() if now is None else now
        latest = db.latest_policy()
        if latest:
            version, self.policy_ts, d = latest
            policy = Policy.from_dict(d).with_fixed_from(self.defaults)
        else:
            version, self.policy_ts, policy = 0, now, self.defaults
            db.save_policy(0, now, policy, "start")
        self.book = PaperBook(policy, version, db.max_trade_id() + 1, db.open_trades())
        self.last_sample_ts = float(db.meta("last_sample_ts", 0.0))
        self.last_review_ts = float(db.meta("last_review_ts", 0.0))
        self.last_prune_ts = 0.0
        self.last_review: dict | None = db.meta("last_review")
        self._review_lock = asyncio.Lock()
        for ts, obs in db.samples(since=self.last_sample_ts - 3600):    # warm up streaks and the spike baseline
            self.book.observe(ts, obs)
        for t in db.closed_trades(since=self.last_sample_ts - 86400):    # and the wait before re-entering a market
            self.book.last_close[t.key] = max(self.book.last_close.get(t.key, 0.0), t.closed_ts)

    @property
    def policy(self) -> Policy:
        return self.book.policy

    @property
    def version(self) -> int:
        return self.book.version

    # ---------------------------------------------------------------- live loop
    def due(self, ts: float) -> bool:
        return ts - self.last_sample_ts >= self.s.agent_sample_s - 1

    def tick(self, ts: float, gaps) -> list:
        """Record one check, mark and exit open trades, open new ones. Returns [("open"|"close", Trade)]."""
        held = self.book.open
        obs = [Obs.from_gap(g, held[g.key].ref_venue if g.key in held else None) for g in gaps
               if worth_recording(g) or (g.key in held and g.refs and g.phx.price)]
        events = self.book.step(ts, obs)
        with self.db.batch():
            self.db.record(ts, obs)
            for t in self.book.open.values():
                self.db.save_trade(t)
            for kind, t in events:
                if kind == "close":
                    self.db.save_trade(t)
            self.last_sample_ts = ts
            self.db.set_meta("last_sample_ts", ts)
            if not self.last_review_ts:
                self.last_review_ts = ts                  # first review one review period after recording starts
                self.db.set_meta("last_review_ts", ts)
            if ts - self.last_prune_ts > 86400:
                self.db.prune(self.s.history_keep_days, ts)
                self.last_prune_ts = ts
        self.book.closed.clear()
        return events

    def review_due(self, ts: float) -> bool:
        return bool(self.last_review_ts) and ts - self.last_review_ts >= self.s.agent_review_h * 3600

    def review_now(self, ts: float, samples=None) -> ReviewResult:
        samples = self.db.samples(since=ts - REPLAY_DAYS * 86400, until=ts) if samples is None else samples
        return self.apply_review(self._review(ts, samples, self.db.lessons(("applied", "reverted"))))

    def _review(self, ts: float, samples, lessons: list) -> ReviewResult:
        """Pure CPU work (no database access), so it can run in a worker thread."""
        if len(samples) < 2 or samples[-1][0] - samples[0][0] < MIN_REVIEW_HISTORY_H * 3600:
            r = ReviewResult(ts=ts, before=self.policy, after=self.policy)
            r.skipped = f"needs at least {MIN_REVIEW_HISTORY_H}h of recorded history"
            return r
        return review(ts, samples, self.policy, lessons, self.cfg)

    def apply_review(self, r: ReviewResult) -> ReviewResult:
        last = {"ts": r.ts, "skipped": r.skipped, "replayed": r.replayed,
                "applied": sum(e["action"] == "applied" for e in r.entries),
                "reverted": sum(e["action"] == "reverted" for e in r.entries),
                "rejected": sum(e["action"] == "rejected" for e in r.entries)}
        with self.db.batch():                         # lessons, new rules and review time land together or not at all
            for e in r.entries:
                self.db.add_lesson(r.ts, e)
            if r.changed:
                v = self.version + 1
                note = ", ".join(f"{e['action']} {e['param']}" for e in r.entries if e["action"] != "rejected")
                self.db.save_policy(v, r.ts, r.after, note)
            self.db.set_meta("last_review_ts", r.ts)
            self.db.set_meta("last_review", last)
        if r.changed:
            self.book.set_policy(r.after, v)
            self.policy_ts = r.ts
        self.last_review_ts, self.last_review = r.ts, last
        return r

    async def on_refresh(self, snap) -> list:
        if not self.due(snap.ts):
            return []
        events = self.tick(snap.ts, snap.gaps)
        for kind, t in events:
            log.info("paper %s #%d %s %s net %+.2f", kind, t.id, t.key, t.exit_reason or t.side, t.net)
        if self.review_due(snap.ts):
            await self.review_async(snap.ts, force=False)
        return events

    async def review_async(self, ts: float, force: bool = True) -> ReviewResult | None:
        """Replays are CPU work: run them in a thread so the bot keeps answering commands. One review at a time;
        a scheduled review (force=False) is dropped if an owner's /review just ran."""
        async with self._review_lock:
            if not force and not self.review_due(ts):
                return None
            lessons = self.db.lessons(("applied", "reverted"))
            samples = await asyncio.to_thread(load_samples, self.db.path, ts - REPLAY_DAYS * 86400, ts)
            r = await asyncio.to_thread(self._review, ts, samples, lessons)
            self.apply_review(r)
        log.info("review: %s", self.last_review)
        return r

    # ---------------------------------------------------------------- read side (bot commands, alerts)
    def stats(self) -> dict:
        closed = self.db.closed_trades()
        pm = post_mortem(closed)
        since = [t for t in closed if t.opened_ts >= self.policy_ts]
        return {"closed": closed, "pm": pm, "since_policy": post_mortem(since),
                "open": sorted(self.book.open.values(), key=lambda t: t.id)}

    def verdict(self, g, now: float | None = None) -> str:
        """One plain line for a FUNDING alert: what the paper agent does with this gap."""
        now = time.time() if now is None else now
        t = self.book.open.get(g.key)
        if t is not None and t.checks == 0:
            return (f"🤖 Paper agent: opened paper trade #{t.id} ({t.side}, ${t.notional:,.0f} a leg). "
                    f"/track to follow it.")
        if t is not None:
            return (f"🤖 Paper agent: holding paper trade #{t.id} ({t.side}) for {t.hold_h:.1f}h, "
                    f"net {money(t.net)} so far.")
        sig = signal(Obs.from_gap(g), self.policy)
        if not sig.ok:
            return f"🤖 Paper agent: skips it, {sig.reason}."
        need = self.policy.confirm_n - self.book.streak.get(g.key, 0)
        if need > 1:
            return f"🤖 Paper agent: waits until the gap holds for {self.policy.confirm_n} checks in a row (learned rule)."
        wait_h = self.policy.reentry_h - (now - self.book.last_close.get(g.key, float("-inf"))) / 3600
        if wait_h > 0:
            return f"🤖 Paper agent: just closed a trade on this market, waits {wait_h * 60:.0f} more min before re-entering."
        if len(self.book.open) >= self.policy.max_open:
            return f"🤖 Paper agent: skips it, {self.policy.max_open} paper trades already open."
        side = "short Phoenix" if sig.direction > 0 else "long Phoenix"
        return (f"🤖 Paper agent: paper-trades it at the next check ({side} / hedge on "
                f"{venue_label(sig.ref.venue)}, ${self.policy.notional_usd:,.0f} a leg).")

