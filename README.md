# Predict.fun 5-minute Up/Down: how often does a 90–99% favourite lose?

[中文](README.zh-CN.md) · Data: [outcometick](https://outcometick.com?utm_source=github&utm_medium=readme&utm_campaign=reversal-stats) · Sister repos: [Polymarket (5m)](https://github.com/outcometick/polymarket-reversal-stats), [Kalshi (15m)](https://github.com/outcometick/kalshi-reversal-stats)

In Predict.fun's 5-minute crypto Up/Down markets, once one side's price first reaches 90%, 93%, 95%, 98% or 99%, how often does that side still lose at the close? This repository answers that from tick-level order-book data and **updates itself every day**.

**Coverage:** 2026-08-25 → 2026-12-31 (UTC), 129 days, 110,537 settled 5-minute markets across BTC, BNB, ETH. Last updated 2026-12-31.

## Headline — all assets, mid price

| favourite first reached | rounds that got there | favourite lost | reversal rate | 95% interval | avg price at trigger | win rate − price |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 90% | 107,511 | 9,245 | 8.60% | 8.43% – 8.77% | 0.9068 | 0.72 pp |
| 93% | 104,112 | 6,136 | 5.89% | 5.75% – 6.04% | 0.9350 | 0.60 pp |
| 95% | 98,443 | 3,983 | 4.05% | 3.92% – 4.17% | 0.9546 | 0.49 pp |
| 98% | 71,933 | 1,066 | 1.48% | 1.40% – 1.57% | 0.9822 | 0.30 pp |
| 99% | 561 | 7 | 1.25% | 0.61% – 2.55% | 0.9900 | -0.25 pp |

![realised vs implied reversal rate](charts/calibration.svg)

*Implied* is 1 − the average price paid at the trigger. When the realised rate sits above it, the favourite at that price lost more often than its price said; "win rate − price" is the same gap seen from the buyer's side, before fees.

## By asset — reversal rate at each threshold (mid)

| asset | 90% | 93% | 95% | 98% | 99% | rounds at 95% |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| **all** | 8.60% | 5.89% | 4.05% | 1.48% | 1.25% | 98,443 |
| BTC | 8.44% | 5.81% | 3.89% | 1.48% | 1.29% | 35,634 |
| BNB | 8.32% | 5.67% | 4.06% | 1.65% | 2.13% | 27,293 |
| ETH | 9.02% | 6.17% | 4.20% | 1.42% | 0.98% | 35,516 |

## By price basis — all assets

| threshold | mid | best bid |
| --- | ---: | ---: |
| 90% | 8.60% | 7.63% |
| 93% | 5.89% | 5.03% |
| 95% | 4.05% | 3.30% |
| 98% | 1.48% | 1.13% |
| 99% | 1.25% | 0.60% |

## Over time

![weekly reversal rate](charts/weekly.svg)

## All the tables

- [`results/summary.csv`](results/summary.csv) — per asset × threshold: triggers, reversals, rate, 95% Wilson interval, average trigger price, win rate minus price
- [`results/by_price_basis.csv`](results/by_price_basis.csv) — the same, for each price basis
- [`results/daily.csv`](results/daily.csv) — per UTC day
- [`results/weekly.csv`](results/weekly.csv) — per week (Monday start, UTC)
- [`results/monthly.csv`](results/monthly.csv) — per month
- [`results/by_hour_utc.csv`](results/by_hour_utc.csv) — by the hour the market opened (UTC)
- [`results/by_seconds_to_close.csv`](results/by_seconds_to_close.csv) — by how many seconds before the close the threshold was first reached
- [`results/by_loser_peak.csv`](results/by_loser_peak.csv) — how high the losing side's mid price got before it lost
- [`results/data_quality.csv`](results/data_quality.csv) — per day and asset: rounds, settled, flat, unknown, rounds with no two-sided quote

Every table is computed from [`rounds/`](rounds/): one gzip CSV per UTC day, one row per market, with the outcome and — for each basis and threshold — which side got there first, when, and at what price. Use it to re-check a number or try your own thresholds.

## Definitions

- **Round**: one 5-minute market, assigned to the UTC day it opens.
- **Trigger**: the first moment inside the market's window when either side's price on the chosen basis is ≥ the threshold. That side is the favourite.
- **Reversal**: the favourite lost at settlement.
- Two price bases: **mid** and **best bid**. Predict.fun publishes one book per market (the Up side); Down is its mirror (a Down bid at 1 − p is an Up ask at p). There is no trade tape on Predict.fun, so there is no trade basis. Mid is counted only while both sides are quoted: a book with no ask is skipped rather than priced as 1.0. So a 99% mid needs an ask above 0.99, which only sub-cent ticks allow, and the 99% mid row has few rounds; for the 99% line read the best-bid basis.
- Only settled rounds count. A flat close is a **push** on Predict.fun (both sides are refunded), so those rounds are left out.
- **Wilson interval**: 95% score interval on the reversal rate.
- **Win rate − price**: favourite win rate minus the average trigger price, in percentage points. Mid and best bid are not prices you can buy at (you pay the ask), and no fees are included — read it as a description of the market, not as a strategy result.

## Reproduce it

Code is in [`reversal_stats/`](reversal_stats/) (Python 3.10+, standard library only).

```bash
# one free sample day, no key
curl -L https://github.com/outcometick/predict.fun-data-samples/releases/latest/download/predict-fun-data-samples.tar.gz | tar xz
python -m reversal_stats extract --venue predict --data ./predict-fun-data-samples --day <sample day> --out my-rounds
python -m reversal_stats report --venue predict --rounds my-rounds --out my-report

# any range you have a data subscription for
pip install outcometick
export OT_KEY="ck_..."
python -m reversal_stats fetch --venue predict --from <first day> --to <last day> --data ./archive
python -m reversal_stats extract --venue predict --data ./archive --from <first day> --to <last day> --out my-rounds
```

Inputs per day: orderbook snapshots and markets, as delivered by the [outcometick](https://outcometick.com?utm_source=github&utm_medium=readme&utm_campaign=reversal-stats) archive. The sample README names its day.

## Data and license

Market data: [outcometick](https://outcometick.com?utm_source=github&utm_medium=readme&utm_campaign=reversal-stats) — tick-level Polymarket, Predict.fun and Kalshi crypto Up/Down archives (order books, trades, settlement feeds), free sample days, and a hosted backtester. Results and rounds: CC BY 4.0, attribution "outcometick". Code: MIT.
