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
| `/alerts on` | A message when a large, liquid gap opens (de-duplicated, rate-limited) |

### New: Perp Odds and liquidation cover (Phoenix × Kalshi)

| Command | What you get |
|---|---|
| `/odds SOL` | Kalshi one-touch contracts ("How low / high will SOL get in December?") next to the probability Phoenix's own price and volatility imply, the volatility each Kalshi price implies, and a **fear gauge** (Kalshi vol ÷ Phoenix realized vol) |
| `/guard SOL long 5x 200 [entry]` | The chance this position is liquidated before the Kalshi deadline, and the Kalshi contract that **must pay before the liquidation can happen**, sized to the loss, with cost, Kalshi fee and liquidity |
| `/guard <wallet>` | The same for every open Phoenix position of a Solana wallet, using Phoenix's own liquidation price (public trader state, no keys) |
| `/watch …` | The agent: re-checks every 10 minutes and messages you only when the liquidation risk level rises |

Why it works: a Kalshi "Below $60" one-touch contract pays $1 if SOL trades below $60 at any time before the deadline —
the same event that liquidates a long. Kalshi settles on a per-minute trimmed mean of CF Benchmarks' index, so the cover
picker keeps a buffer between the strike and the liquidation price. Touch probabilities use the closed-form barrier
formula for a driftless GBM, checked against a 20,000-path simulation in `tests/test_odds.py`.

Live run, 3 Dec 2026 06:25 UTC (SOL $67.81 on Phoenix, 7-day realized vol 64%): Kalshi's "below $60 by 31 Dec" traded
at 53¢, Phoenix volatility gives 53% — but the tails disagree (Kalshi prices $35 at 2¢ vs <1% from Phoenix, an implied
vol of 92%): the prediction market charges for crash risk that recent perp volatility does not show.

```
🛡 Liquidation cover — SOL long 5.0×
Entry $71.00 · now $67.81 · liquidation $57.15 (estimate), -15.7% from now
Chance of liquidation before Dec 31: Kalshi ≤53% (price of the $60.00 contract) · Phoenix volatility 38%
Cover: Kalshi "How low will SOL get in December?" — below $60.00
Buy 200 × 55¢ = $110 + Kalshi fee $3.47 → pays $200 if triggered.
```

#### What happened next (3 → 5 Dec 2026)

On 3 Dec at 06:47 UTC the bot, running on our server, answered `/guard BTC long 10x 300`: entry $57,211, estimated
liquidation $51,776, chance of liquidation before 31 Dec 52–55%, cover = Kalshi "below $52,500" at 54¢ (300 contracts,
$162 + $5.22 fee, pays $300; only 71 contracts were offered at that price).

- 09:00 UTC: Phoenix BTC traded below $52,500 (hourly low $52,178). Kalshi settled "below $52,500" **Yes**.
- 12:00 UTC: Phoenix BTC traded below $51,776 (hourly low $50,857): the 10× long would have been liquidated, about three
  hours after the cover had triggered.
- Without cover the position loses $300. With it, about −$167 (−$300 − $167 + $300), before slippage on the contracts
  beyond the first 71. BTC kept falling to $40,911 on 5 Dec.

The same week Kalshi's SOL "below $60" settled Yes (4 Dec) — the strike `/guard SOL long 5x 200 71` had picked.
One episode, not a track record; it shows the mechanism working end to end on live markets.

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

## What is new (hackathon work) vs pre-existing

| Built **before** the hackathon (imported unchanged, commit `9cc157e`) | Built **during** the hackathon (from 3 Dec 2026) |
|---|---|
| `legacy/cex.py` — read-only CEX market data via ccxt | `solperp/phoenix.py` — Phoenix API client and unit conversion |
| `legacy/symbols.py` — stock/crypto ticker classification | `solperp/hyperliquid.py` — Hyperliquid reference feed |
| `legacy/indicators.py` — EMA/swing helpers | `solperp/cexfeed.py` — bulk funding across CEXs, normalised to 8h |
| | `solperp/compare.py` — cross-venue gaps, price sanity check, fee-aware break-even, flags |
| | `solperp/fmt.py`, `solperp/bot.py` — English public Telegram bot, alerts, rate limiting |
| | `solperp/service.py`, `store.py`, `ratelimit.py`, `main.py`, tests, deployment |
| | `solperp/odds.py`, `kalshi.py`, `desk.py`, `watch.py` — Perp Odds, liquidation cover, wallet mode, the `/watch` agent |

The pre-existing code comes from the author's private Telegram signal bot (v5.9.3, last change 18 Nov 2026), which had
no Solana venue at all. See `legacy/__init__.py` and the first commit message.

## Run it

```bash
git clone https://github.com/JavkVuong/sol-hackathon && cd sol-hackathon
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # put your bot token from @BotFather in TELEGRAM_BOT_TOKEN
python main.py --once           # one refresh: per-venue counts, unit check, overview -> must end with "RESULT: PASS"
python main.py --odds SOL       # Perp Odds board from live Phoenix + Kalshi data (no Telegram needed)
python main.py --guard SOL long 5x 200     # liquidation cover for a position (or: --guard <wallet>)
python main.py                  # start the bot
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

## Data sources

Phoenix public API (perp-api.phoenix.trade) · Hyperliquid public info API · Binance, Bybit, OKX, Bitget, Gate public
market data through [ccxt](https://github.com/ccxt/ccxt).

## License

**All rights reserved — not open source.** See [LICENSE](LICENSE). The code is public so it can be reviewed; hackathon
organisers, judges and sponsors may download and run it to evaluate the submission. Any other use needs written
permission from the author.
