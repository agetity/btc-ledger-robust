# Strategy — selective trend-following with a core position

## The problem this bot is solving

The final window is 288 fifteen-minute steps (3 days) that do not exist yet
when entries close. The bot starts with 1 BTC of paper money, trades ETH,
SOL and RAY quoted in BTC, pays 0.3% on every filled trade, must trade at
least 20% of total holdings per order, fills at the next candle's open, and
is scored on **final BTC × (1 − worst drawdown)**. An entry with no filled
trade ranks below every entry that traded.

Three facts drive the design:

1. **Fees punish churn.** A round trip costs 0.6% of the traded notional
   before any price move. The kit's one-candle momentum baseline makes 440
   trades on the practice window and scores 0.62. At 15-minute resolution
   these series are close to noise (practice-window 15m return stdev is
   31–46 bp, lag-1 autocorrelation is slightly negative), so any signal
   must be multi-hour and strong enough to clear the fee with room to spare.
2. **Drawdown is multiplied, not added.** A 3% worst drawdown costs 3% of
   the final balance in score terms, whatever happens afterwards. Position
   size and stops are therefore set to keep plausible drawdown near
   1–2%, not to maximise exposure.
3. **The window is short and starts cold.** There is no warmup history:
   the first candle is step 0. Indicators must work from a standing start,
   and a bot that waits forever for a perfect signal risks the
   no-trade bar. Both are handled explicitly (below).

## How the bot decides

All indicators are per asset on log closes quoted in BTC: EMA(12) and
EMA(48), 4h momentum (16 steps), 8h momentum (32 steps), and the stdev of
the last 32 fifteen-minute returns. The bot tracks its own cash, positions,
pending orders (an order fills at the next step's open only if that candle
exists; on a gap it was rejected and the state is left unchanged), equity
and equity drawdown, in floats — exact integer accounting belongs to the
harness and is not needed for decisions.

### Entries (at most 4 buys in the whole window)

- **Core position (first trade only, 20%).** From step 32, if at least two
  of the three assets have positive 8h momentum against BTC and this asset
  has the strongest 8h momentum (above +0.5%), buy 20%. This captures a
  steady alt-vs-BTC drift without waiting for a strong trend, at the
  minimum size the rules allow.
- **Trend entry (35%).** All of: at least 32 closes seen; EMA(12) above
  EMA(48); price at or above EMA(12); 4h momentum ≥ +1.5%; 8h momentum
  ≥ +2.0%; price no more than 6% above EMA(48) (do not chase a vertical
  move); 15m volatility ≤ 0.9%; the signal present on 2 consecutive steps;
  and market breadth — at least two assets with positive 8h momentum, so an
  idiosyncratic single-asset pump does not trigger an entry. The momentum
  thresholds are roughly 1–1.5 standard deviations of the corresponding
  practice-window momentum distributions and 2.5–3× the round-trip fee.
- **Forced trade (20%).** If nothing has filled by step 128 (and no buy is
  pending), buy 20% of the asset with the strongest 4h momentum. This
  exists purely to clear the minimum-trade bar with half the window left
  to manage the position.

Gates on every entry: at most 2 concurrent positions; position value at
most 75% of equity before buying; a 32-step (8h) cooldown for an asset
after it exits; no new core/trend buys after step 264 (a fresh position in
the last 6 hours rarely earns back its 0.6% round-trip fee and only adds
drawdown risk); no entries while equity drawdown exceeds 3%.

### Exits (binary: sell 100, which always closes the whole position)

- 3% hard stop below the fill price (immediate).
- Exit everything if equity drawdown exceeds 5%.
- After a minimum hold of 8 steps: 3% trailing stop below the highest
  close since entry; trend break (EMA(12) below EMA(48) and 4h momentum
  negative); or a 96-step (24h) time stop if 8h momentum has turned
  negative.

The 3% stops are wide relative to 15m noise (a 35% position stopped at
−3% costs ≈1% of equity) so ordinary wiggle does not force a fee-paying
exit, while a genuine reversal is still cut before it dominates the
drawdown term.

Parameters are round numbers derived from the fee, the score formula and
the practice window's volatility scale. They were **not** fitted to the
practice window's price path: the final is a future 3-day window, and the
practice path (flat for ~54 hours, then alts +9–11% against BTC in the
last 18 hours as BTC fell in USD terms) is one draw, not a schedule to
memorise. Sensitivity checks varying one parameter at a time (momentum
thresholds, trailing stop, size, EMA lengths, confirmation, cooldown)
moved the practice score within roughly 1.00–1.03 without changing the
character of the result.

## Backtest (practice window, exact engine replica)

`backtest.py` replicates the harness engine in integer pBTC (next-open
fills, 0.3% fee, end-of-window liquidation, score = final × (1 − worst
drawdown)) and the BTC-quoted candle construction. Results on the
288-step practice window:

| entry | score | final BTC | worst DD | trades |
|---|---|---|---|---|
| hold (ineligible, no trade) | 1.0000 | 1.0000 | 0.00% | 0 |
| kit momentum baseline | 0.6209 | 0.7880 | 21.20% | 440 |
| minimal: buy 20% ETH @ step 32, hold | 1.0127 | 1.0166 | 0.39% | 1 |
| **this bot** | **1.0042** | **1.0240** | **1.93%** | **7** |

Fills: buy RAY 20% (step 53), sell (89), buy RAY 35% (122), sell (173),
buy ETH 35% and RAY 35% (232), sell RAY (256); the ETH position is closed
by the end-of-window liquidation.

Honest reading: on this single path the bot finishes with more BTC than
the minimal trade (1.0240 vs 1.0166) but scores less, because its worst
drawdown is deeper (1.93% vs 0.39%). The practice window's late, large
alt rally rewards simply being long early and small; the bot's earlier
core/trend entries in RAY were stopped out during the flat first half.

### Walk-forward segments (fresh bot per segment, cold start)

| segment | score | final BTC | worst DD | trades |
|---|---|---|---|---|
| first half (steps 0–143) | 0.9875 | 0.9956 | 0.82% | 3 |
| second half (144–287) | 1.0238 | 1.0393 | 1.49% | 6 |
| Q1 (0–71) | 0.9965 | 1.0002 | 0.38% | 1 |
| Q2 (72–143) | 0.9961 | 1.0005 | 0.43% | 1 |
| Q3 (144–215) | 0.9945 | 0.9973 | 0.27% | 2 |
| Q4 (216–287) | 0.9959 | 1.0110 | 1.49% | 4 |

In flat/down segments the bot bleeds slowly (fees plus small stopped
losses, ≈0.4–1.3% of score per segment) rather than blowing up; it makes
its money when a multi-hour uptrend actually persists.

### Block-bootstrap scenarios

Joint 24-step block bootstrap of practice-window returns (preserving
cross-asset correlation), 80 paths per scenario, with an imposed uniform
drift; opens equal the previous close. Block resampling destroys trend
persistence beyond 6 hours, so these numbers are pessimistic for any
trend strategy and are reported as a stress test, not a forecast.

| scenario | bot median | bot p10–p90 | bot frac > 1 | minimal-trade median |
|---|---|---|---|---|
| drift −5% | 0.9755 | 0.9527–0.9975 | 5% | 0.9732 |
| drift 0% | 0.9805 | 0.9581–1.0136 | 19% | 0.9882 |
| drift +5% | 0.9875 | 0.9637–1.0335 | 28% | 0.9988 |
| drift +10% | 1.0076 | 0.9747–1.0623 | 56% | 1.0116 |
| raw (practice drift) | 0.9979 | 0.9702–1.0423 | 49% | 1.0106 |

The minimal trade has the better median in rising-drift scenarios (it is
long from step 32 with almost no drawdown) but a much thinner right tail:
at +10% drift its p90 is 1.0295 against the bot's 1.0623, and in a falling
market the bot's stops give it a slightly better median than staying long.
The bot is a deliberate trade of median for upside tail and downside
control, which is what a top-3-of-many prize structure rewards.

## Risks and limits

- If alts drift up steadily against BTC with no sharp trend, a small
  early long beats this bot; if they chop sideways, the bot loses roughly
  1–2% to fees and false entries; if they fall, stops cap the damage near
  the minimal trade's loss but do not eliminate it.
- RAY's higher volatility means it triggers momentum entries most often;
  the breadth filter and volatility cap mitigate but do not remove that
  concentration.
- Portfolio tracking is float-approximate and assumes orders fill as the
  rules describe; a rejected order (missing candle) is detected from the
  time gap and rolled back, but an order rejected for any other reason
  would leave the bot's view of its position stale until the next exit
  attempt, which the harness would reject harmlessly.
- Nothing here is fitted to, or claims knowledge of, the final window.
