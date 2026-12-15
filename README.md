# Pump.fun 6h Paper Replay — Medium-Commitment Launch Bot

[![make.fun bounty](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750.svg)](https://make.fun/c/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/z1ef/pumpfun-6h-medium-dev-v7/rank.svg)](https://make.fun/c/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/z1ef/pumpfun-6h-medium-dev-v7/reward.svg)](https://make.fun/c/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)

A deterministic paper-trading bot for make.fun's `pumpfun-replay` template
(`pumpfun-forward-6h`, ranked by net PnL). Paper money only; no real funds
are traded.

## Strategy

- **Selective entry.** Only launches whose creator bought a medium amount of
  their own coin in the create slot (0.30–1.20 SOL) are considered. Below
  that band a launch reads as throwaway or bundled; above it the creator
  holds a dump-sized bag. Entries are decided in slots 1–5 after creation,
  once at least 3 trades have printed and sells by others are still under
  10% of buys — a clean opening tape. A creator sell before entry skips the
  coin for good.
- **Capped, demand-scaled stakes.** Each buy is single-shot and bounded by
  the per-reply size cap (1% of the curve's real SOL reserve), aiming at
  0.25 SOL; entries wait until the cap allows at least 0.025 SOL instead of
  spending fees on dust-sized buys. No averaging, no pyramiding: size
  scales with proven demand at entry, and no single coin can dominate the
  result.
- **Disciplined exits.** Positions exit on a +30% take-profit, a −20% stop,
  a trailing stop (arms at +10%, exits 8% below the best liquidation
  value), a creator sell while held, 30 slots without a recorded trade, or
  a 120-slot time limit — whichever comes first.
- **Breadth pacing.** Tiny 0.015 SOL probe round trips are added only when
  the traded-coin count lags the pace needed for the 20-coin guardrail;
  probes are sold as soon as they fill.

The bot is a pure function of the batch stream (no clock, no randomness, no
I/O beyond the replay protocol), so repeated executions produce
byte-identical action logs.

## Layout

- `main.py` — the strategy (Python 3.13, standard library only).
- `vendor/makefun_bot.py` — the make.fun replay SDK shim, vendored as the
  kit instructs.
- `LICENSE` — MIT.
- `.makefun/owner.json` — the entrant's payout wallet claim.
