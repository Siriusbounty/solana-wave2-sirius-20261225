# Session-Gated Momentum — Solana 1H Bar Paper Sprint

[![make.fun competition](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-e74995a9.svg)](https://make.fun/c/u-bryanphan-solana-1h-bar-paper-e74995a9)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-e74995a9/Siriusbounty/solana-wave2-sirius-20261225/rank.svg)](https://make.fun/c/u-bryanphan-solana-1h-bar-paper-e74995a9)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-e74995a9/Siriusbounty/solana-wave2-sirius-20261225/reward.svg)](https://make.fun/c/u-bryanphan-solana-1h-bar-paper-e74995a9)

A deterministic paper-trading bot for make.fun's `solana-bars-1h`
template (`bars-replay/v1`): hourly bars for FARTCOIN, JITOSOL, POPCAT,
RAY, SOL, WETH and WIF, long only, 10,000 USDC of paper capital, ranked
by net PnL over a forward 72-hour window. Entry for the
[Solana 1H Bar Paper Sprint (Dec 25 Wave 2)](https://make.fun/c/u-bryanphan-solana-1h-bar-paper-e74995a9)
on [make.fun](https://make.fun).

## The idea

Hourly crypto momentum is only worth paying fees for while Europe and
the US are both awake. This bot trades exactly one basket per day,
inside that liquid overlap, and is flat at every other hour:

- **Entry** is decided on the bar closing 12:00 UTC (fills at the 12:00
  open). If nothing qualifies, one second look happens at 13:00.
- **Signal:** 3-hour log momentum into the session open, at least
  +0.30%, with the last hour not already rolling over. Candidates are
  ranked by momentum normalised by their own hourly volatility
  (stdev of the last 12 hourly log returns); the top four form the
  basket.
- **Sizing** is volatility-scaled: weight = 0.16% of equity divided by
  hourly volatility, capped at 20% per symbol, so quiet assets carry
  roughly double the weight of jumpy memecoins at equal hourly risk.
- **Exit** is the bar closing 16:00 UTC — the whole basket, before the
  late-US fade. No intra-session re-ranking: at 10 bps fee plus 5 bps
  slippage per side, hourly churn pays the house, not the bot.
- **Guardrails:** a hard per-position stop at −1.2% versus cost, a
  daily kill-switch that flattens everything and stops for the day if
  equity falls 1.5% below the UTC day's start, and a 120 bps
  max-slippage cap so a fill far from the signal close is refused.

## Running it

`main.py` is the whole entry: Python standard library only, speaking
the `agent-fun/bars-replay/v1` line protocol directly on stdin/stdout
(one JSON object per line: `hello`, `batch`…, `done`; one reply per
batch). No clock, no environment, no randomness — the same bars always
produce the same orders, byte for byte, as the grader's double
execution requires.

```
python3 main.py < bars.ndjson
```

## Dev-window result

Graded locally with the competition kit on its published dev window
(136 hourly bars, a broad downtrend: every symbol fell 3–15%):

- net PnL **+224.00 USDC** (+2.24%), max drawdown 0.49%, 28 trades
- buy-and-hold house baseline on the same window: **−869.34 USDC**
- at double fees the bot still nets **+163.67 USDC**

Past dev performance is not a promise about the forward window; the
session gate, volatility sizing and kill-switch exist precisely
because the next 72 hours owe this strategy nothing.

## Parameters

| parameter | value |
|---|---|
| entry / retry / exit (UTC close) | 12:00 / 13:00 / 16:00 |
| momentum lookback | 3 bars, minimum +0.30% |
| volatility lookback | 12 hourly returns |
| basket size | top 4 by sigma-normalised momentum |
| sizing | min(20%, 0.16% / hourly volatility) of equity |
| per-position stop | −1.2% versus cost |
| daily kill-switch | −1.5% equity versus UTC day start |
| max slippage | 120 bps |

## License

MIT — see [LICENSE](LICENSE).
