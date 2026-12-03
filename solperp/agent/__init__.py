"""Paper-trading agent that learns from its own losing trades.

Every few minutes it records the radar's funding gaps, paper-trades the ones its policy accepts as hedged funding
carry (one leg on Phoenix, the other on the reference venue that pays the other side), journals each trade with fees,
slippage, funding and price P&L, tags every loser with why it lost, and periodically tests fixes for its most expensive
mistakes by replaying the recorded history. A fix is adopted only if it would have earned more in both halves of that
history. Paper only: no wallets, keys or orders.
"""
