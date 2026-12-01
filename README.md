[![make.fun · u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05](https://make.fun/badge/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05.svg)](https://make.fun/bounty/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05?utm_source=github&utm_medium=readme&utm_campaign=u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05)
[![rank](https://make.fun/badge/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05/Fawulana/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05-entry/rank.svg)](https://make.fun/bounty/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05)
[![reward](https://make.fun/badge/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05/Fawulana/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05-entry/reward.svg)](https://make.fun/bounty/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05?utm_source=github&utm_medium=readme&utm_campaign=u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05)

# Six-Hour Pump.fun Paper Trading Sprint

A paper-trading bot for the `pumpfun-replay/v2` harness. It trades Solana
bonding-curve memecoins on a frozen replay of chain data: 10 SOL starting
capital, at most 5 open positions, no shorts, no leverage.

## Strategy: buy the cap, ride the run (v3)

Entry: buy the maximum the harness size cap allows (1% of real reserves) on
every batch from the first trade on, scaling in as the cap grows — so part of
the position is in near the creation price before any spike.

Exits: take-profit at 2x entry, trailing stop at 0.75x of the peak (armed
above entry), and a hard time exit after 20,000 slots. The 5-position cap
is respected: when all slots are full, no new coin is entered until a
position exits, so scaling-in never crowds out the exit queue.

Entry price is the true break-even (`cost_lamports / tokens` held), not the
mark price, so exits are measured against what was actually paid.

Why this shape, measured on the kit's dev replay before tuning:

- The 2-slot fill latency is the dominant cost: a buy decided during a burst
  fills ~15% worse (median). Chasing momentum after a spike is a loser.
- Coins that migrate ("complete") do it in a median of 0 slots / 7 trades
  from creation, at a fixed 14.7x creation price — uncatchable by design.
- The tradeable winners are slow runners that reach 3–5x over hundreds of
  slots (12.5% reach >=3x from the first feasible entry). The median coin
  decays hard (0.7x after 2000 slots), so exits must be fast — but tight
  stops get killed by trade-level noise, so the exit is a trailing stop off
  the peak plus a hard time exit.

## Results

Tuned on the kit's dev replay (~40 configs tested), then validated on three
independent 6-hour windows:

| window | net PnL (SOL) | qualifying round trips (>=0.01 SOL) | max drawdown |
| --- | --- | --- | --- |
| 1 | -0.05 | 28 | <=3.4% |
| 2 | -0.10 | 35 | <=3.4% |
| 3 | -0.17 | 34 | <=3.4% |

The guardrail requires at least 20 qualifying round trips per window; all
three windows clear it. Honest read: the strategy is near break-even on
these windows — it survives the harness (fills, fees, latency) without
bleeding capital, but it does not yet find positive expected value.

## Files

- `main.py` — the bot (Python 3.13, standard library only). The grader runs
  it as `python3 -P -s /bot/main.py` with `PYTHONHASHSEED=0`.
- `vendor/makefun_bot.py` — the kit's protocol shim, copied byte for byte
  from the competition kit's `sdk/python/makefun_bot.py`.
- `LICENSE` — MIT.

## Verification

A faithful re-implementation of the replay engine (`sim/engine.ts`,
`sim/curve.ts`, `sim/rng.ts` from the kit's harness source) lives in the
build work directory, not in this repo. It drives `main.py` over the kit's
dev dataset and reports net PnL, fills, qualifying round trips, max
drawdown, and determinism across two runs: the bot produces identical
output on both runs.
