#!/usr/bin/env python3
"""Backtest main.py's Bot on the kit's practice (dev) dataset.

Replicates the harness engine exactly (integer pBTC accounting, next-open
fills, 0.3% fee, end-of-window liquidation, score = final BTC x
(1 - worst drawdown)) and the BTC-quoted candle construction
(open = asset USD open / BTC USD open, close likewise, floored).

Usage:
    python3 backtest.py /path/to/kit/dataset/candles

Also reports split-half / quarter walk-forward segments (fresh bot each,
like the final's cold start) and joint block-bootstrap scenarios with
imposed drift, which destroy trend persistence beyond the block length
and are therefore pessimistic for a trend strategy.
"""

import gzip
import json
import math
import os
import random
import statistics as st
import sys

from main import Bot

ASSETS = ["ETH", "SOL", "RAY"]
START = 10**12


def load_steps(candles_dir):
    def load(a):
        with gzip.open(os.path.join(candles_dir, a + ".ndjson.gz"), "rt") as f:
            return [json.loads(line) for line in f]

    btc = load("BTC")
    series = {a: load(a) for a in ASSETS}
    steps = []
    for i, b in enumerate(btc):
        step = []
        for a in ASSETS:
            r = series[a][i]
            o = int(r["o"]) * 10**12 // int(b["o"])
            c = int(r["c"]) * 10**12 // int(b["c"])
            step.append({"asset": a, "t": int(r["t"]), "o": o, "c": c})
        steps.append(step)
    return steps


def run(steps, decide):
    """Exact replica of the kit ledger engine. decide(k, candle) -> dict."""
    btc = START
    qty, latest, curve, pending, fills = {}, {}, [START], [], []
    universe = []
    for s in steps:
        for cd in s:
            if cd["asset"] not in universe:
                universe.append(cd["asset"])
                qty[cd["asset"]] = 0

    def equity():
        return btc + sum(
            qty[a] * latest[a] // 10**12 for a in qty if qty[a] > 0
        )

    last = len(steps) - 1
    for k, step in enumerate(steps):
        opens = {cd["asset"]: cd["o"] for cd in step}
        for p in pending:
            op = opens.get(p["asset"])
            if op is None:
                continue
            if p["side"] == "buy":
                q = (p["amount"] * 9970 // 10000) * 10**12 // op
                if q == 0:
                    continue
                btc -= p["amount"]
                qty[p["asset"]] += q
                fills.append((k, p["asset"], "buy"))
            else:
                gross = p["amount"] * op // 10**12
                btc += gross * 9970 // 10000
                qty[p["asset"]] -= p["amount"]
                fills.append((k, p["asset"], "sell"))
        pending = []
        for cd in step:
            latest[cd["asset"]] = cd["c"]
            d = decide(k, cd)
            if not isinstance(d, dict) or d.get("action") not in ("buy", "sell"):
                continue
            pct = d.get("pct")
            if not isinstance(pct, int) or not (20 <= pct <= 100) or k == last:
                continue
            want = equity() * pct // 100
            if d["action"] == "buy":
                waiting = sum(p["amount"] for p in pending if p["side"] == "buy")
                if want > btc - waiting:
                    continue
                pending.append({"asset": cd["asset"], "side": "buy", "amount": want})
            else:
                selling = sum(
                    p["amount"]
                    for p in pending
                    if p["side"] == "sell" and p["asset"] == cd["asset"]
                )
                left = qty[cd["asset"]] - selling
                if left <= 0:
                    continue
                q = want * 10**12 // cd["c"]
                if q == 0:
                    continue
                pending.append(
                    {"asset": cd["asset"], "side": "sell", "amount": min(q, left)}
                )
        curve.append(equity())
    for a in universe:
        if qty[a] > 0:
            gross = qty[a] * latest[a] // 10**12
            btc += gross * 9970 // 10000
            qty[a] = 0
    curve.append(btc)
    peak, worst = curve[0], 1.0
    for e in curve:
        peak = max(peak, e)
        worst = min(worst, e / peak)
    return {
        "score": btc / START * worst,
        "final": btc / START,
        "dd": 1 - worst,
        "trades": len(fills),
        "fills": fills,
    }


def bot_decide():
    bot = Bot()
    return lambda k, cd: bot.decide(cd["asset"], cd["t"], cd["o"] / 1e12, cd["c"] / 1e12)


def show(name, decide, steps):
    r = run(steps, decide)
    print(
        f"{name:34s} score {r['score']:.4f} final {r['final']:.4f} "
        f"DD {r['dd'] * 100:.2f}% trades {r['trades']}"
    )
    return r


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    steps = load_steps(sys.argv[1])
    print(f"dev steps: {len(steps)}")
    show("hold (no trade, ineligible)", lambda k, cd: {"action": "hold"}, steps)

    views = {}

    def momentum_baseline(k, cd):
        v = views.setdefault(cd["asset"], [False, None])
        if v[1] and k == v[1][1] + 1:
            v[0] = v[1][0] == "buy"
        v[1] = None
        if cd["c"] > cd["o"] and not v[0]:
            v[1] = ("buy", k)
            return {"action": "buy", "pct": 20}
        if cd["c"] < cd["o"] and v[0]:
            v[1] = ("sell", k)
            return {"action": "sell", "pct": 100}
        return {"action": "hold"}

    show("kit momentum baseline", momentum_baseline, steps)
    show(
        "minimal: buy 20% ETH @32, hold",
        lambda k, cd: {"action": "buy", "pct": 20}
        if (k == 32 and cd["asset"] == "ETH")
        else {"action": "hold"},
        steps,
    )
    r = show("STRATEGY (main.py)", bot_decide(), steps)
    print("  fills:", r["fills"])
    for name, seg in [
        ("STRATEGY first half (0-143)", steps[:144]),
        ("STRATEGY second half (144-287)", steps[144:]),
        ("STRATEGY Q1 (0-71)", steps[:72]),
        ("STRATEGY Q2 (72-143)", steps[72:144]),
        ("STRATEGY Q3 (144-215)", steps[144:216]),
        ("STRATEGY Q4 (216-287)", steps[216:]),
    ]:
        show(name, bot_decide(), seg)

    # Joint block bootstrap with imposed drift (seeded, reproducible).
    closes = {a: [s[i]["c"] for s in steps] for i, a in enumerate(ASSETS)}
    rets = [
        [math.log(closes[a][i] / closes[a][i - 1]) for a in ASSETS]
        for i in range(1, len(steps))
    ]
    means = [st.mean(r[j] for r in rets) for j in range(3)]
    centered = [[r[j] - means[j] for j in range(3)] for r in rets]

    def make_path(rng, drift_total, block=24, center=True):
        src = centered if center else rets
        seq = []
        while len(seq) < len(steps) - 1:
            s = rng.randrange(0, len(src) - block)
            seq.extend(src[s : s + block])
        seq = seq[: len(steps) - 1]
        d = drift_total / (len(steps) - 1)
        px = {a: closes[a][0] for a in ASSETS}
        out = []
        for i in range(len(steps)):
            step = []
            for j, a in enumerate(ASSETS):
                o = px[a]
                c = o if i == 0 else int(o * math.exp(seq[i - 1][j] + d))
                step.append({"asset": a, "t": i * 900000, "o": int(o), "c": int(c)})
                px[a] = c
            out.append(step)
        return out

    def minimal(k, cd):
        return (
            {"action": "buy", "pct": 20}
            if (k == 32 and cd["asset"] == "ETH")
            else {"action": "hold"}
        )

    rng = random.Random(20261209)
    for name, drift, center in [
        ("bootstrap drift -5%", -0.05, True),
        ("bootstrap drift 0%", 0.0, True),
        ("bootstrap drift +5%", 0.05, True),
        ("bootstrap drift +10%", 0.10, True),
        ("bootstrap raw (dev drift)", 0.0, False),
    ]:
        paths = [make_path(rng, drift, center=center) for _ in range(80)]
        for label, mk in [("strategy", bot_decide), ("minimal", lambda: minimal)]:
            scores = sorted(run(p, mk())["score"] for p in paths)
            print(
                f"{name:28s} {label:9s} median {st.median(scores):.4f} "
                f"mean {st.mean(scores):.4f} p10 {scores[8]:.4f} "
                f"p90 {scores[72]:.4f} frac>1 "
                f"{sum(s > 1 for s in scores) / len(scores) * 100:.0f}%"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
