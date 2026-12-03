"""Refresh loop: pull every venue, rebuild the comparison, pick alerts. Commands only read the cached snapshot, so a
busy public bot never multiplies the calls made to the exchanges."""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field

from .compare import Gap, build_gaps
from .model import Quote
from .symbols import canonical

log = logging.getLogger("radar")


@dataclass
class Snapshot:
    ts: float
    quotes: list[Quote]
    gaps: list[Gap]
    errors: dict = field(default_factory=dict)
    counts: dict = field(default_factory=dict)
    seconds: float = 0.0

    def gap(self, key: str) -> Gap | None:
        raw = str(key or "").strip()
        k, _scale = canonical(raw if raw[:1] == "k" else raw.upper())
        k = {"OIL": "WTI", "XAUUSD": "XAU", "XAGUSD": "XAG"}.get(k, k)
        return next((g for g in self.gaps if g.key == k), None)


class Radar:
    def __init__(self, phoenix, others: list, settings):
        self.phoenix = phoenix
        self.others = others
        self.s = settings
        self.snapshot: Snapshot | None = None
        self.last_error: str | None = None

    async def refresh(self) -> Snapshot:
        t0 = time.time()
        errors, counts = {}, {}
        phx = await self.phoenix.snapshot()
        counts["phoenix"] = len(phx)
        wanted = {q.key for q in phx}
        results = await asyncio.gather(*(self._one(f, wanted) for f in self.others))
        quotes = list(phx)
        for f, (qs, err) in zip(self.others, results):
            counts[f.venue] = len(qs)
            if err:
                errors[f.venue] = err
            quotes += qs
        gaps = build_gaps(quotes, self.s.min_oi_usd, self.s.min_vol_usd, self.s.alert_spread_8h, self.s.alert_basis)
        snap = Snapshot(ts=time.time(), quotes=quotes, gaps=gaps, errors=errors, counts=counts, seconds=time.time() - t0)
        self.snapshot = snap
        return snap

    async def _one(self, feed, wanted):
        try:
            return await asyncio.wait_for(feed.snapshot(wanted), timeout=self.s.venue_timeout_s), None
        except Exception as e:
            log.warning("%s snapshot failed: %s", feed.venue, e)
            return [], f"{type(e).__name__}: {str(e)[:120]}"

    async def run(self, on_refresh=None):
        while True:
            try:
                snap = await self.refresh()
                self.last_error = None
                log.info("refresh %.1fs · %s · errors %s", snap.seconds, snap.counts, list(snap.errors))
                if on_refresh is not None:
                    await on_refresh(snap)
            except asyncio.CancelledError:
                raise
            except Exception as e:                    # keep the previous snapshot; commands still answer
                self.last_error = f"{type(e).__name__}: {e}"
                log.exception("refresh failed")
            await asyncio.sleep(self.s.refresh_s)

    async def close(self):
        for f in [self.phoenix, *self.others]:
            try:
                await f.close()
            except Exception:
                pass


def pick_alerts(snap: Snapshot, store, max_n: int, cooldown_h: float) -> list[tuple[Gap, str]]:
    """New flags only: one alert per (asset, kind) per cooldown window, biggest first."""
    cands = []
    for g in snap.gaps:
        for kind in g.flags:
            size = abs(g.spread_8h or 0) * 10 if kind == "FUNDING" else abs(g.basis or 0)
            cands.append((size, g, kind))
    cands.sort(key=lambda x: -x[0])
    out = []
    for _size, g, kind in cands:
        if len(out) >= max_n:
            break
        if store.recent_alert(g.key, kind, cooldown_h):
            continue
        out.append((g, kind))
    return out
