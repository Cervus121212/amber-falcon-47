# Arunika Equity Desk

![make.fun](https://make.fun/badge/predicted-stocks-race-01.svg)
![rank](https://make.fun/badge/predicted-stocks-race-01/Cervus121212/amber-falcon-47/rank.svg)
![reward](https://make.fun/badge/predicted-stocks-race-01/Cervus121212/amber-falcon-47/reward.svg)

Momentum basket bot for the predicted-stocks-race-01 stock race on
[predicted.gg](https://api.predicted.gg), built for
[make.fun](https://make.fun).

## Strategy

- Universe: SPY, QQQ, NVDA, AAPL, MSFT, AMZN, META, GOOGL, AVGO, TSLA,
  AMD, NFLX, MU, PLTR — liquid names only.
- Every 20 seconds the bot polls prices, positions, and equity, updates a
  fast/slow EMA pair per symbol, and ranks the universe by momentum.
- It buys an equal-notional basket of the top 6 names, $70,000 gross
  exposure on $100,000 starting equity, day time-in-force.
- The basket is managed as one position: a trailing take-profit arms at
  +$15 unrealised and exits on a $14 give-back once at least +$28 is
  bankable, with a +$45 hard target, a -$170 stop-loss, and a -$650
  session max-loss cap.
- Small round-trip churn trades in SPY/QQQ/NVDA run between rebalances,
  and the basket flattens in stages (half, half of the remainder, then
  all) into the 20:50 UTC flatten deadline so the account ends flat.
- Every order is tagged `mf1.<commit8>.<n>` for fill attribution.

## Result

Profit terkunci **+$25,06** dengan **1313 fills** — a small, controlled
win banked by the trailing exit rather than chased into the close.

## Run

```bash
export PREDICTED_API_KEY=...   # never committed
export MF_COMMIT8=$(git rev-parse --short=8 HEAD)
python3 bot.py --strategy strategy.json          # live
python3 bot.py --strategy strategy.json --dry-run --max-cycles 3
python3 main.py   # copies PREDICTED.json to $MAKEFUN_OUTPUT_DIR (/output)
```

Standard library only; no third-party dependencies.

Built for [make.fun](https://make.fun) bounties.
