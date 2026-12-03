"""Post-mortem: why did a paper trade lose? Each losing trade gets one or more error tags, and `post_mortem` ranks
the tags by how much money they cost, which is what the learner works on first."""
from __future__ import annotations

from dataclasses import dataclass, field

THIN_OI_USD = 250_000

ERROR_TAGS = {
    "SPIKE_ENTRY": "entered on a one-off spike (gap at least 2x its median of the previous hour)",
    "GAP_FLIPPED": "funding turned against the position: it paid funding instead of collecting it",
    "FEES_NOT_COVERED": "collected funding, but less than the round-trip fees and slippage",
    "BASIS_LOSS": "the two legs' prices drifted apart and cost more than the funding earned",
    "AFTER_HOURS": "stock/commodity perp entered while its real market was closed",
    "GAVE_BACK": "was in profit after costs at some point, then closed at a loss",
    "THIN_MARKET": "Phoenix open interest under $250K at entry",
}


def diagnose(t) -> list[str]:
    """Error tags for a closed trade. Winners get none."""
    if t.net >= 0:
        return []
    tags = []
    if t.entry_trail_med and abs(t.entry_gap_8h) >= 2 * t.entry_trail_med:
        tags.append("SPIKE_ENTRY")
    if t.funding_pnl < 0:
        tags.append("GAP_FLIPPED")
    elif t.funding_pnl < t.costs:
        tags.append("FEES_NOT_COVERED")
    if t.price_pnl < 0 and -t.price_pnl > max(t.funding_pnl, 0):
        tags.append("BASIS_LOSS")
    if t.kind != "crypto" and (t.entry_status or "active") != "active":
        tags.append("AFTER_HOURS")
    if t.peak_net is not None and t.peak_net > 0:
        tags.append("GAVE_BACK")
    if t.entry_oi_usd < THIN_OI_USD:
        tags.append("THIN_MARKET")
    return tags


@dataclass
class TagStat:
    n: int = 0
    usd_lost: float = 0.0
    examples: list = field(default_factory=list)


@dataclass
class PostMortem:
    n: int = 0
    wins: int = 0
    net: float = 0.0
    funding: float = 0.0
    price: float = 0.0
    costs: float = 0.0
    tags: dict = field(default_factory=dict)          # tag -> TagStat
    exits: dict = field(default_factory=dict)         # exit reason -> count

    @property
    def win_rate(self) -> float:
        return self.wins / self.n if self.n else 0.0

    def ranked(self) -> list[tuple[str, TagStat]]:
        return sorted(self.tags.items(), key=lambda kv: -kv[1].usd_lost)


def post_mortem(trades) -> PostMortem:
    pm = PostMortem()
    for t in trades:
        pm.n += 1
        pm.wins += t.net > 0
        pm.net += t.net
        pm.funding += t.funding_pnl
        pm.price += t.price_pnl
        pm.costs += t.costs
        pm.exits[t.exit_reason] = pm.exits.get(t.exit_reason, 0) + 1
        tags = t.tags if t.closed_ts is not None else diagnose(t)
        for tag in tags:
            st = pm.tags.setdefault(tag, TagStat())
            st.n += 1
            st.usd_lost += -t.net
            if len(st.examples) < 3:
                st.examples.append(t.id)
    return pm
