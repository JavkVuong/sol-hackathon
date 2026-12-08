# TouchGuard

**What are the odds your perp gets liquidated, and what would it cost to insure it?** A Telegram bot that answers that
for any position on **Phoenix**, the Solana perpetual futures exchange, using **Kalshi** prediction markets as the
price of protection.

Built for the Solana Foundation **Perps and Prediction Markets** hackathon (1–8 Dec 2026).

## The idea in one paragraph

Kalshi lists one-touch contracts on crypto prices: "How low will BTC get in December? — Below $52,500" pays $1 if BTC
trades below $52,500 **at any time** before 31 Dec, $0 otherwise. That is exactly the event that liquidates a leveraged
long. So for a 10× BTC long, the right Kalshi contract is liquidation insurance with a market price, and that price is
also the crowd's probability that the position dies. TouchGuard finds that contract for any Phoenix position, sizes it
to the loss, prices it against Phoenix's own volatility, and keeps watching the position.

## It already worked once (3 → 5 Dec 2026)

On 3 Dec at 06:47 UTC the bot, running on our server, answered `/guard BTC long 10x 300`: entry $57,211, estimated
liquidation $51,776, **chance of liquidation before 31 Dec 52–55%**, cover = Kalshi "below $52,500" at 54¢ (300
contracts, $162 + $5.22 fee, pays $300; only 71 contracts were offered at that price).

- 09:00 UTC: Phoenix BTC traded below $52,500 (hourly low $52,178). Kalshi settled "below $52,500" **Yes**.
- 12:00 UTC: Phoenix BTC traded below $51,776 (hourly low $50,857): the 10× long would have been liquidated, about
  three hours **after** the cover had triggered.
- Without cover the position loses $300. With it, about −$167 (−$300 − $167 + $300), before slippage on the contracts
  beyond the first 71. BTC kept falling to $40,911 on 5 Dec.

The same week Kalshi's SOL "below $60" settled Yes (4 Dec), the strike `/guard SOL long 5x 200 71` had picked. One
episode, not a track record; it shows the mechanism working end to end on live markets.

## Commands

| Command | What you get |
|---|---|
| `/guard SOL long 5x 200 [entry]` | Chance of liquidation before the Kalshi deadline (Kalshi's price and Phoenix's volatility), and the Kalshi contract that **must pay before the liquidation can happen**, sized to the loss, with cost, Kalshi fee and the size offered. If no contract fits, the leverage at which one would |
| `/guard <Solana wallet>` | The same for every open Phoenix position of that wallet, using **Phoenix's own liquidation price** from its public trader state. No keys, no sign-in |
| `/watch …` | The agent: re-checks the position or wallet every 10 minutes and messages you only when the risk level rises (calm → watch → danger → critical) |
| `/odds SOL` | Every Kalshi one-touch strike next to the probability Phoenix's price and volatility give, the volatility each Kalshi price implies, and a **fear gauge** (Kalshi vol ÷ Phoenix realized vol) |

Supported where Kalshi lists monthly one-touch markets: BTC (also weekly), ETH, SOL, XRP, DOGE, BNB, HYPE, ZEC, NEAR, TON.

```
🛡️ Liquidation cover — BTC long 10.0×
Entry $57,211 · now $57,211 · liquidation $51,776 (estimate), -9.5% from now
🎲 Chance of liquidation before Dec 31 (28.9 days): Kalshi ≤52% (price of the $52,500 contract) · Phoenix volatility 55%
Cover: Kalshi "How low will BTC get in December?" — below $52,500
Pays $1 per contract if BTC trades below $52,500 at any time before Dec 31. Your liquidation needs BTC below $51,776,
so it cannot happen without this paying first (the 1.4% gap absorbs Kalshi's smoothed price index).
Buy 300 × 54¢ = $162 + Kalshi fee $5.22 → pays $300 if triggered.
Phoenix-vol fair price 61¢ → Kalshi asks 7 points less than Phoenix's own volatility implies.
⚠️ Only 71 contracts are offered at that price; a bigger order pays more.
```
(real output, 3 Dec 2026 06:47 UTC)

## How it works

1. **Phoenix** (public API): live mark, one week of hourly candles for realized volatility, and for wallet mode the
   trader state with positions and Phoenix's liquidation price (`GET /v1/trader/state/{wallet}`).
2. **Kalshi** (public API, no key): the monthly and weekly one-touch series for the asset.
3. **Model**: probability that a driftless geometric Brownian motion touches a barrier B before time T
   (`P = N((x + σ²T/2)/σ√T) + (S/B)·N((x − σ²T/2)/σ√T)`, x = ln(B/S)), checked against a 20,000-path simulation in
   `tests/test_odds.py`. Inverting it on Kalshi's price gives the volatility the prediction market is charging.
4. **Cover picker**: for a long, the lowest "below" strike that is still at least 1% above the liquidation price; for
   a short, the mirror. The buffer exists because Kalshi settles on a per-minute trimmed mean of CF Benchmarks' index
   (its own rules), so a short wick on Phoenix can liquidate a position without moving that index. Contracts = loss
   if liquidated ÷ $1. Kalshi's fee is `roundup(0.07 × C × P × (1 − P))`.
5. **Loss if liquidated** = size × |liquidation − entry|. On a Phoenix cross-margin account this can be far larger
   than the position's own initial margin (one real wallet we checked: $10.7K vs $1.05K), and TouchGuard uses the
   larger, true number.

## Why Solana

- **Positions are public.** A Phoenix position, its margin and its liquidation price are on Solana and readable by
  anyone, so TouchGuard can guard any wallet without asking for keys or an exchange login. On a centralised exchange
  this product would need the user's API key.
- **Both legs can live in one wallet.** Kalshi contracts are available on Solana as SPL tokens through DFlow, so a
  Phoenix perp and the Kalshi contract that insures it can sit in the same Solana wallet. The next step (below) builds
  the DFlow transaction for the user to sign.
- **Phoenix is the volatility source.** Realized volatility, the live mark and "already crossed" checks all come from
  Phoenix's own candles, not a CEX.

## What is real, what is not (yet)

**Real:** live Phoenix and Kalshi data; `/odds`, `/guard` (manual and wallet), `/watch` running on a server since
3 Dec 2026; wallet mode checked against a real Phoenix wallet (the response format differs from Phoenix's published
schema, see `tests/fixtures/phoenix_trader_state_live.json`); 34 offline tests on captured live data.

**Not yet:**
- **Buying the cover inside the bot.** Today TouchGuard names the contract, size and price; buying needs DFlow's trade
  API, a DFlow API key and a wallet verified with Proof (not available in the US and some other countries). That is
  the next step.
- Kalshi's one-touch windows are monthly (weekly for BTC): cover ends on the contract's deadline.
- The model has no view on direction and uses 7-day realized volatility; Kalshi's prices often differ, which is the
  point of showing both.
- Some strikes are thin; the bot shows the size offered at the quoted price.
- On a cross-margin account the liquidation price moves with the other positions; `/watch` re-reads it every 10 minutes.
- The paper agent is an estimate of what the radar's alerts were worth, not a backtest of real fills (see its section).

## Also inside: Solana Perps Radar

The first part of the hackathon work, still running: Phoenix perps next to Binance, Bybit, OKX, Bitget and Hyperliquid.

| Command | What you get |
|---|---|
| `/solperp` | Phoenix size, the biggest funding and price gaps vs CEXs, the hottest stock and commodity perps |
| `/perp SOL` | One asset on every venue: price, funding per 8h and APR, open interest, volume, the widest venue pair and the fee-aware break-even time |
| `/spreads`, `/tradfi`, `/alerts on` | Ranked funding gaps; stock, commodity and FX perps on Solana; alerts when a new liquid gap opens, ending with the paper agent's verdict on it |
| `/track`, `/journal`, `/lessons` | The **paper agent**: its paper trades on those gaps, P&L after fees, why the losers lost, and the rules it changed |

Method: every venue converted to % of notional per 8 hours, with units checked against live data (Phoenix
`current_funding_rate` is percent per hour, `open_interest` is in base units); a venue only counts within 5% of
Phoenix's price; stock perps only compared with stock perps; 1000× contracts rescaled; break-even = round-trip taker
fees ÷ funding gap per hour. Live check on 3 Dec: 105 of Phoenix's 115 markets matched another venue, BTC funding per 8h
agreed across all six venues.

### Paper agent: would these alerts have paid?

A gap is only worth an alert if someone could collect it after costs. So the bot runs an agent that paper-trades every
gap its rules accept, keeps a journal, and changes its own rules when the journal shows a losing pattern. Paper only:
it never touches a wallet, a key or an exchange. Code in `solperp/agent/`.

1. **Records** the market every 5 min: each liquid Phoenix market with a funding gap, plus up to 4 reference venues
   (price, funding, fee), in SQLite. Every lesson is tested on this recorded history.
2. **Paper-trades** a hedged carry: short the leg that pays more funding, long the one that pays less, $1,000 each,
   hedged on the venue that pays the most to the other side. It starts by taking every gap the alerts would flag.
3. **Books honest P&L**: taker fees on all 4 fills plus 3 bps slippage per fill, funding accrued from the published
   rates between checks, and the price P&L of both legs with quantities fixed at entry. It exits when the collected gap
   closes or flips, after 72h, or at a −1% stop.
4. **Post-mortem**: every loser is tagged `SPIKE_ENTRY`, `GAP_FLIPPED`, `FEES_NOT_COVERED`, `BASIS_LOSS`, `AFTER_HOURS`,
   `GAVE_BACK` and/or `THIN_MARKET`.
5. **Learns, behind a gate.** Every 12h it replays its current rules over the recorded history (up to 7 days), ranks the
   tags by money lost and, for tags seen on at least 3 losers, tries fixes from a fixed catalogue: `SPIKE_ENTRY` → the
   gap must hold one more check; `FEES_NOT_COVERED` → only gaps whose costs pay back faster than the median failed
   trade's; `AFTER_HOURS` → skip stock perps while their market is closed; and so on. A fix is kept only if, on the
   same history, it earns at least one round trip of costs more than the current rules, is **not worse in either half**
   of the history, and keeps at least 40% of the trades. At most 2 changes per review, every rule stays inside hard
   bounds, and an old lesson is undone when undoing it passes the same gate.
6. **Explains itself**: each funding alert ends with the agent's verdict ("opened paper trade #12", or why it skips),
   and `/lessons` lists every change with its evidence.

Live trading and replays run the same code on the same stored numbers; a test checks that the live journal equals a
replay of its own history.

**Try it offline** (no network, about 5 s): `python main.py --agent-sim` runs the agent on a **synthetic** market made
up to exercise the mechanism (one-check spikes, slowly decaying gaps, after-hours stock perps drifting from their
reference). On the default 5 synthetic days it found four rules: costs must pay back within ~11h (it started at 10
days), the gap must hold 2 checks, skip after-hours stock perps, and a tighter stop. Net P&L by day of entry went from
−$61.78 on day 1 to +$3.09 and −$5.32 on days 4 and 5; over the 5 days it lost $175 on 50 trades, where the same
starting rules without learning lost $526 on 124. These are synthetic numbers that say nothing about real returns; what
they show is that, after costs, most gaps are not worth trading, and the agent learns which ones to leave alone. Real
results build up in `/track` from the moment the bot runs, and `python main.py --agent-report` prints them on the
server.

## What is new (hackathon work) vs pre-existing

| Built **before** the hackathon (imported unchanged, commit `9cc157e`) | Built **during** the hackathon (from 3 Dec 2026) |
|---|---|
| `legacy/cex.py` — read-only CEX market data via ccxt | `solperp/odds.py`, `kalshi.py`, `desk.py`, `watch.py` — TouchGuard: odds, cover, wallet mode, the `/watch` agent |
| `legacy/symbols.py` — stock/crypto ticker classification | `solperp/phoenix.py` — Phoenix API: markets, stats, candles, trader state |
| `legacy/indicators.py` — EMA/swing helpers | `solperp/hyperliquid.py`, `cexfeed.py`, `compare.py` — the radar |
| | `solperp/agent/` — paper-trading agent: recorded history, hedged paper trades, post-mortem tags, replay-gated learning |
| | `solperp/fmt.py`, `bot.py`, `service.py`, `store.py`, `ratelimit.py`, `main.py`, tests, deployment |

The pre-existing code comes from the author's private Telegram signal bot (v5.9.3, last change 18 Nov 2026), which had
no Solana venue and no prediction-market code. See `legacy/__init__.py` and the first commit message.

## Run it

```bash
git clone https://github.com/JavkVuong/sol-hackathon && cd sol-hackathon
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python main.py --guard BTC long 10x 300   # live Phoenix + Kalshi, no Telegram needed
python main.py --odds SOL
python main.py --once                     # radar self-check, must end with "RESULT: PASS"
cp .env.example .env                      # bot token from @BotFather in TELEGRAM_BOT_TOKEN
python main.py --agent-sim                # the paper agent on 5 days of SYNTHETIC data, no network
python main.py                            # start the bot (AGENT_ENABLED=false turns the paper agent off)
python main.py --agent-report             # later, on the server: the paper agent's trades and lessons
```

Tests (offline, no keys, no network): `pip install pytest && python -m pytest -q`

On a server: `deploy/solperp.service` (systemd); create a `solperp` user, clone to `/opt/solperp`, create the venv,
put the token in `/opt/solperp/.env` (chmod 600), then `systemctl enable --now solperp`.

## Data sources

Phoenix public API (perp-api.phoenix.trade) · Kalshi public market data (api.elections.kalshi.com) · Hyperliquid public
info API · Binance, Bybit, OKX, Bitget public market data through [ccxt](https://github.com/ccxt/ccxt).

Market data and a pricing model, not financial advice. TouchGuard never asks for keys and never trades.

## License

**All rights reserved — not open source.** See [LICENSE](LICENSE). The code is public so it can be reviewed; hackathon
organisers, judges and sponsors may download and run it to evaluate the submission. Any other use needs written
permission from the author.
