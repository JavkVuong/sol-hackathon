# Solana Perps Radar

A Telegram bot that puts **Phoenix**, the Solana-native perpetual futures exchange, side by side with Binance, Bybit,
OKX, Bitget and Hyperliquid (Gate optional) — and tells you, in plain numbers, where Solana perps are priced or funded
differently and whether the gap is big enough to matter **after fees**.

Built for the Solana Foundation **Perps and Prediction Markets** hackathon (1–8 Dec 2026).

## Why

Most perp traders live on centralised exchanges and never look at on-chain venues. Phoenix lists 115 markets on
Solana — crypto, but also stocks (NVDA, TSLA, SPY…), commodities (gold, silver, oil) and FX — and their funding often
sits far from the CEX rate for the same asset. Those gaps are invisible unless you open seven tabs and convert seven
different funding conventions in your head. The radar does that every 90 seconds and pushes the gaps to Telegram,
where these traders already are.

## What it does

| Command | What you get |
|---|---|
| `/solperp` | Overview: Phoenix size, the biggest funding gaps and price gaps vs CEXs, the hottest stock/commodity perps |
| `/perp SOL` | One asset on every venue: price, funding per 8h and APR, open interest, volume, gap vs CEX median, the widest venue pair and the **fee-aware break-even time** |
| `/spreads` | Ranked funding gaps (widest pair per asset) with who pays whom and how many hours of funding pay back round-trip taker fees |
| `/tradfi` | Stocks, commodities and FX perps on Solana, with market-hours status and the CEX gap where one exists |
| `/alerts on` | A message when a large, liquid gap opens (de-duplicated, rate-limited), ending with the paper agent's verdict on it |
| `/track` | The **paper agent**: its open and closed paper trades (hedged funding carry) and P&L after fees and slippage |
| `/journal` | Its last closed trades, split into funding, price and costs, with why each loser lost |
| `/lessons` | The rules it changed because of those losses, with the replay evidence for each change |

Example (`/perp SOL`, trimmed, Phoenix and Hyperliquid numbers are live data from 3 Dec 2026):

```
🔎 SOL · Solana · crypto
Phoenix (Solana) $71.07 · 24h -1.5%
   funding +0.0101%/8h (+11.1% APR) · OI $1.79M · vol $2.41M · taker 3.5 bps
Hyperliquid $71.01 · funding -0.0112%/8h (-12.3% APR) · vol $162.2M · OI $287.4M
Widest pair: Phoenix vs Hyperliquid +0.0213%/8h (+23.4% APR)
   short Phoenix / long Hyperliquid collects it · round-trip taker fees 0.160% → break-even ~2.5 days
⚠️ Risks: Phoenix funding settles hourly and can flip sign.
```

## How Solana is used

- **Phoenix is the core data source.** Every row starts from a Phoenix perp market (on-chain order book on Solana),
  read from Phoenix's public API: `GET /v1/markets/stats/latest` (mark, oracle, funding, open interest, volume for all
  markets in one call) and `GET /v1/view/exchange/markets` (asset class, fees, market-hours status).
- The bot exists to surface what is happening on Solana perps — including Phoenix's tokenised-stock and commodity
  perps, which have no on-chain equivalent elsewhere — to traders who currently only see CEX data.

## Method (the numbers have to be right)

- **One unit everywhere: % of notional per 8 hours** (and a simple APR = ×3×365). Phoenix and Hyperliquid charge
  funding hourly, CEX perps every 8h, 4h or 1h; each venue is converted at the edge.
- **Units verified against live data, not assumed** (the Phoenix docs do not state them): Phoenix
  `current_funding_rate` is *percent per hour* (its `annualized_funding_rate` equals `current × 8760`, and BTC's
  0.00125 %/h matches Hyperliquid's 0.0000125 fraction/h for the same hour); Phoenix `open_interest` is in base units;
  Phoenix `takerFee` is a fraction. The captured responses are in `tests/fixtures/` and the tests pin these conversions.
- **Same ticker ≠ same asset.** A venue only counts when its price is within 5% of Phoenix, and stock/commodity perps
  are only compared with stock/commodity perps (e.g. a CEX token called NVDA is ignored).
- **1000× contracts** (`kBONK` on Phoenix/Hyperliquid, `1000BONK` on CEXs) are rescaled to one unit.
- **Fee-aware break-even**: opening and closing a hedged pair with taker orders on both venues costs
  `2 × (fee_A + fee_B)`. Break-even = that cost ÷ the current funding gap per hour. If a gap needs 20 days of unchanged
  funding to pay its fees, the bot says so.
- **Risk is shown, not hidden**: open interest and volume next to every gap, a liquidity filter for rankings and alerts,
  explicit warnings for thin markets, hourly funding flips and stock perps trading outside market hours, and "≈" when a
  venue did not report its funding interval (8h assumed).

**Live check, 3 Dec 2026 ~04:00 UTC** (same method run against the raw public APIs):
- BTC funding per 8h on every venue: Phoenix +0.0101% · Hyperliquid +0.0100% · Bybit +0.0094% · Binance +0.0060% ·
  Bitget +0.0060% · OKX +0.0053% — same order of magnitude everywhere, so the unit conversions line up.
- 105 of Phoenix's 115 markets matched at least one other venue (51 crypto, the rest stocks/commodities); 40 of them
  pass the liquidity filter; 6 had a funding gap of at least 0.03%/8h at that moment (e.g. JTO −0.069%/8h on Phoenix vs
  +0.010% CEX median; NVDA +0.026%/8h vs ~0% on CEX stock perps).
- Unmatched: FX pairs, WTI oil, and Solana-only tokens (ORE, PEARL, METADAO…) that no CEX lists.

This is a read-only data tool. No wallets, keys or orders. Nothing here is financial advice.

## Paper agent: would these alerts have paid?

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
| `legacy/cex.py` — read-only CEX market data via ccxt | `solperp/phoenix.py` — Phoenix API client and unit conversion |
| `legacy/symbols.py` — stock/crypto ticker classification | `solperp/hyperliquid.py` — Hyperliquid reference feed |
| `legacy/indicators.py` — EMA/swing helpers | `solperp/cexfeed.py` — bulk funding across CEXs, normalised to 8h |
| | `solperp/compare.py` — cross-venue gaps, price sanity check, fee-aware break-even, flags |
| | `solperp/fmt.py`, `solperp/bot.py` — English public Telegram bot, alerts, rate limiting |
| | `solperp/service.py`, `store.py`, `ratelimit.py`, `main.py`, tests, deployment |
| | `solperp/agent/` — paper-trading agent: recorded history, hedged paper trades, post-mortem tags, replay-gated learning, `/track` `/journal` `/lessons` |

The pre-existing code comes from the author's private Telegram signal bot (v5.9.3, last change 18 Nov 2026), which had
no Solana venue at all. See `legacy/__init__.py` and the first commit message.

## Run it

```bash
git clone https://github.com/JavkVuong/sol-hackathon && cd sol-hackathon
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # put your bot token from @BotFather in TELEGRAM_BOT_TOKEN
python main.py --once           # one refresh: per-venue counts, unit check, overview -> must end with "RESULT: PASS"
python main.py --agent-sim      # the paper agent on 5 days of SYNTHETIC data, no network (shows how it learns)
python main.py                  # start the bot (radar + paper agent; AGENT_ENABLED=false for the radar alone)
python main.py --agent-report   # later, on the server: the agent's trades and lessons so far
```

Tests (offline, no API keys or network): `pip install pytest && python -m pytest -q`

### On a server (systemd)

```bash
sudo useradd --system --create-home --home-dir /opt/solperp solperp
sudo -u solperp git clone https://github.com/JavkVuong/sol-hackathon /opt/solperp
cd /opt/solperp && sudo -u solperp python3 -m venv .venv && sudo -u solperp .venv/bin/pip install -r requirements.txt
sudo -u solperp cp .env.example .env && sudo -u solperp nano .env && sudo chmod 600 .env
sudo -u solperp .venv/bin/python main.py --once
sudo cp deploy/solperp.service /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl enable --now solperp
journalctl -u solperp -f
```

## Limits

- Funding moves every hour; a gap shown now can close or flip before any position is open. Break-even assumes the
  current gap holds, so read it as "how fast must this pay", not as expected profit.
- CEX open interest is not fetched in bulk (too many calls), so CEX rows show volume instead.
- Phoenix markets with little open interest are listed but not ranked or alerted (`MIN_OI_USD`, `MIN_VOL_USD`).
- The paper agent is an estimate of what the alerts were worth, not a backtest of real fills: funding is accrued from
  the published current rates (Phoenix settles hourly, most CEXs every 8h), fills are at the observed price plus a
  fixed slippage, with no order-book depth or latency. Its lessons come from at most 7 days of recorded history, and
  with few trades the gate rejects most changes, by design.

## Data sources

Phoenix public API (perp-api.phoenix.trade) · Hyperliquid public info API · Binance, Bybit, OKX, Bitget, Gate public
market data through [ccxt](https://github.com/ccxt/ccxt).

## License

**All rights reserved — not open source.** See [LICENSE](LICENSE). The code is public so it can be reviewed; hackathon
organisers, judges and sponsors may download and run it to evaluate the submission. Any other use needs written
permission from the author.
