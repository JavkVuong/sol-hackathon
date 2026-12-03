"""Learning from mistakes, with a replay gate.

At each review the agent replays its current rules over the recorded history, ranks the error tags of the losing
trades by money lost, and for each tag with enough evidence tries the matching fixes from a fixed catalogue. A fix is
adopted only if, replayed over the same history, it
  - earns at least one round trip of costs more than the current rules (or 10% of their result, if larger),
  - is not worse in either half of the history (a guard against fitting one lucky stretch), and
  - keeps at least 40% of the trades (so "never trade" cannot win by default).
At most two changes per review. Older lessons are re-tested and rolled back when undoing them now passes the same gate.
Every number stays inside `policy.BOUNDS`.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field

from ..fmt import money
from .critic import post_mortem
from .paper import PaperBook
from .policy import Policy, with_value

# (rule, how to change it, by how much). "median" sets the rule to the median value seen on the losing trades with
# that tag, e.g. "only take gaps whose costs pay back faster than the typical trade that failed to cover them".
FIXES: dict[str, list[tuple]] = {
    "SPIKE_ENTRY": [("confirm_n", "add", 1)],
    "GAP_FLIPPED": [("confirm_n", "add", 1), ("entry_spread_8h", "mul", 1.5)],
    "FEES_NOT_COVERED": [("max_breakeven_h", "median", "entry_breakeven_h"), ("entry_spread_8h", "mul", 1.5)],
    "BASIS_LOSS": [("min_oi_usd", "mul", 3), ("stop_loss", "mul", 0.6)],
    "AFTER_HOURS": [("skip_after_hours", "set", True)],
    "GAVE_BACK": [("exit_spread_8h", "mul", 2), ("max_hold_h", "mul", 0.5)],
    "THIN_MARKET": [("min_oi_usd", "mul", 3)],
}


@dataclass
class LearnConfig:
    min_trades: int = 5             # replayed trades needed before a review changes anything
    min_evidence: int = 3           # losing trades with the same tag before its fixes are tried
    max_changes: int = 2            # per review
    min_gain_frac: float = 0.003    # of notional (= one round trip of costs at default fees)
    min_gain_rel: float = 0.10      # or 10% of the current rules' replay result, whichever is larger
    keep_trades: float = 0.4
    revert_after_h: float = 24      # lessons at least this old are re-tested


def apply_fix(p: Policy, fix: tuple, evidence: list | None = None) -> Policy:
    name, op, x = fix
    cur = getattr(p, name)
    if op == "set":
        v = x
    elif op == "add":
        v = cur + x
    elif op == "median":
        vals = [getattr(t, x) for t in evidence or [] if getattr(t, x) is not None]
        if not vals:
            return p
        v = min(cur, statistics.median(vals))
    else:
        v = cur * x if cur else 0.00005          # exit_spread_8h may start at 0
    return with_value(p, name, v)


@dataclass
class Replay:
    trades: list
    net: float
    n: int
    wins: int
    net_h1: float
    net_h2: float


def replay(samples, policy: Policy) -> Replay:
    """Run `policy` from scratch over recorded samples [(ts, [Obs])]. Trades still open at the end are closed at the
    last prices with exit costs charged, so every replay is judged on the same footing."""
    book = PaperBook(policy)
    for ts, obs in samples:
        book.step(ts, obs)
    if samples:
        book.close_all(samples[-1][0], "END")
    trades = book.closed
    mid = (samples[0][0] + samples[-1][0]) / 2 if samples else 0
    h1 = sum(t.net for t in trades if t.opened_ts < mid)
    return Replay(trades=trades, net=sum(t.net for t in trades), n=len(trades),
                  wins=sum(1 for t in trades if t.net > 0), net_h1=h1, net_h2=sum(t.net for t in trades) - h1)


def gate(base: Replay, cand: Replay, notional: float, cfg: LearnConfig, check_trades: bool = True) -> tuple[bool, str]:
    need = max(cfg.min_gain_frac * notional, cfg.min_gain_rel * abs(base.net))
    gain = cand.net - base.net
    fails = []
    if gain < need:
        fails.append(f"gain {money(gain)} is under the {money(need)} needed")
    if cand.net_h1 < base.net_h1 or cand.net_h2 < base.net_h2:
        fails.append("worse in one half of the history")
    if check_trades and cand.n < cfg.keep_trades * base.n:
        fails.append(f"keeps only {cand.n}/{base.n} trades")
    return not fails, "; ".join(fails) or "passed"


@dataclass
class ReviewResult:
    ts: float
    before: Policy
    after: Policy
    entries: list = field(default_factory=list)     # dicts, stored in the lessons log
    replayed: dict = field(default_factory=dict)    # summary of the current rules over the history
    skipped: str = ""

    @property
    def changed(self) -> bool:
        return self.after != self.before


def _entry(action, name, old, new, base: Replay, cand: Replay, why, tag=None, ev=None, reverts=None) -> dict:
    return {"action": action, "param": name, "old": old, "new": new, "tag": tag,
            "evidence_n": ev.n if ev else None, "evidence_usd": round(ev.usd_lost, 2) if ev else None,
            "base_net": round(base.net, 2), "cand_net": round(cand.net, 2), "gain": round(cand.net - base.net, 2),
            "gain_h1": round(cand.net_h1 - base.net_h1, 2), "gain_h2": round(cand.net_h2 - base.net_h2, 2),
            "base_n": base.n, "cand_n": cand.n, "why": why, "reverts": reverts}


def review(ts: float, samples, policy: Policy, lessons: list[dict], cfg: LearnConfig | None = None) -> ReviewResult:
    """One learning step. `lessons` is the log so far (dicts with id, ts, action, param, old, new)."""
    cfg = cfg or LearnConfig()
    res = ReviewResult(ts=ts, before=policy, after=policy)
    base = replay(samples, policy)
    pm = post_mortem(base.trades)
    res.replayed = {"n": base.n, "wins": base.wins, "net": round(base.net, 2), "hours": _span_h(samples),
                    "tags": {k: [v.n, round(v.usd_lost, 2)] for k, v in pm.ranked()}}
    cur, notional = policy, policy.notional_usd

    # 1) roll back lessons that now cost money
    reverted = {e["reverts"] for e in lessons if e.get("action") == "reverted"}
    for e in sorted(lessons, key=lambda e: -e["ts"]):
        if e.get("action") != "applied" or e["id"] in reverted or ts - e["ts"] < cfg.revert_after_h * 3600:
            continue
        if getattr(cur, e["param"]) != e["new"]:            # superseded by a later lesson on the same rule
            continue
        back = with_value(cur, e["param"], e["old"])
        r = replay(samples, back)
        ok, why = gate(base, r, notional, cfg, check_trades=False)
        if ok:
            res.entries.append(_entry("reverted", e["param"], e["new"], e["old"], base, r, why, reverts=e["id"]))
            cur, base = back, r

    # 2) fixes for the most expensive mistakes (judged on the rules as they stand after any rollback)
    if res.entries:
        pm = post_mortem(base.trades)
    if base.n < cfg.min_trades:
        res.skipped = f"only {base.n} trades in the replayed history, a fix needs {cfg.min_trades}"
        res.after = cur
        return res
    passed, tried = [], set()
    for tag, st in pm.ranked():
        if st.n < cfg.min_evidence or tag not in FIXES:
            continue
        losers = [t for t in base.trades if tag in t.tags]
        for fix in FIXES[tag]:
            cand = apply_fix(cur, fix, losers)
            if cand == cur or (fix[0], getattr(cand, fix[0])) in tried:
                continue
            tried.add((fix[0], getattr(cand, fix[0])))
            r = replay(samples, cand)
            ok, why = gate(base, r, notional, cfg)
            entry = _entry("applied" if ok else "rejected", fix[0], getattr(cur, fix[0]), getattr(cand, fix[0]),
                           base, r, why, tag=tag, ev=st)
            if ok:
                passed.append((r, fix, tag, st, entry, losers))
            else:
                res.entries.append(entry)
    applied = 0
    for r, fix, tag, st, entry, losers in sorted(passed, key=lambda x: -x[0].net):
        if applied >= cfg.max_changes:
            entry["action"], entry["why"] = "rejected", "passed, but this review already made its changes"
            res.entries.append(entry)
            continue
        cand = apply_fix(cur, fix, losers)
        if cand == cur:                                      # an earlier change already covers it
            continue
        if applied:                                          # re-check on top of the change just made
            r = replay(samples, cand)
            ok, why = gate(base, r, notional, cfg)
            entry = _entry("applied" if ok else "rejected", fix[0], getattr(cur, fix[0]), getattr(cand, fix[0]),
                           base, r, why, tag=tag, ev=st)
            if not ok:
                res.entries.append(entry)
                continue
        res.entries.append(entry)
        cur, base = cand, r
        applied += 1
    res.after = cur
    return res


def _span_h(samples) -> float:
    return round((samples[-1][0] - samples[0][0]) / 3600, 1) if len(samples) > 1 else 0.0

