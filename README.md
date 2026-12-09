# btc-ledger-robust

[![make.fun bounty](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![rank](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/agetity/btc-ledger-robust/rank.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![reward](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/agetity/btc-ledger-robust/reward.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)

Entry for the make.fun bounty
[BTC Ledger: Trade 14 Assets, Keep the Most BTC](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4).

A selective trend-following bot for the `agent-fun/btc-ledger/v1`
protocol: it starts with 1 BTC of paper money and trades ETH, SOL and RAY
quoted in BTC on 15-minute candles, paying a 0.3% fee per filled trade,
scored on final BTC × (1 − worst drawdown) over a future 288-step window.

Because the fee and the drawdown term punish churn, the bot trades rarely:
a 20% core position when market breadth is positive, 35% trend entries
only on a confirmed multi-hour uptrend shared by at least two assets, at
most 4 buys in the window, 3% trailing/hard stops, an 8-hour cooldown
after exits, and a forced 20% trade at step 128 if nothing has filled yet
(an entry with no filled trade cannot take a prize). See
[STRATEGY.md](STRATEGY.md) for the full rationale and honest backtest
numbers, including where a minimal single trade beats it.

## Run

```sh
python3 main.py
```

Reads one JSON candle per line on stdin and answers each with one JSON
decision line on stdout, flushed immediately, until end of input.
Deterministic, standard library only, no network.

## Backtest

```sh
python3 backtest.py /path/to/kit/dataset/candles
```

Replicates the harness engine exactly (integer pBTC, next-open fills,
0.3% fee, end-of-window liquidation) and reports the practice-window
result, baselines, split-half/quarter segments and block-bootstrap
scenarios.

## License

MIT — see [LICENSE](LICENSE).
