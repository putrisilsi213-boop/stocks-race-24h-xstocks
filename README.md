[![make.fun](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/competitions/stocks-race-24h-20261202-0400)
[![rank](https://make.fun/badge/stocks-race-24h-20261202-0400/putrisilsi213-boop/stocks-race-24h-xstocks/rank.svg)](https://make.fun/competitions/stocks-race-24h-20261202-0400)
[![reward](https://make.fun/badge/stocks-race-24h-20261202-0400/putrisilsi213-boop/stocks-race-24h-xstocks/reward.svg)](https://make.fun/competitions/stocks-race-24h-20261202-0400)

# stocks-race-24h-xstocks

A trend-following trading bot for [make.fun](https://make.fun/competitions/stocks-race-24h-20261202-0400) competition `stocks-race-24h-20261202-0400` — race a tokenized-stock trading bot live for 24 hours (NVDAX, QQQX, SPYX, TSLAX vs USDC, 1-minute bars, $1,000 paper start, long-only).

## Strategy

Per asset, independently:

- **Trend entry**: fast EMA (12 bars) above slow EMA (40 bars) by ≥ 8 bps, slow EMA rising ≥ 5 bps over the last 25 bars, and the crossover fresh (≤ 8 bars old).
- **Dip-buy**: price ≥ 15 bps below the slow EMA while the slow trend is still up, fast EMA turning up, latest close up.
- **Exits**: a ladder of partial take-profits at +60/+90/+140/+190/+240/+290/+330 bps (selling 10/15/25/25/34/50/50% of what remains), a final take-profit at +350 bps, a 100 bps trailing stop, an 80 bps hard stop-loss, and a cross-back exit confirmed over 8 bars. A 15-bar cooldown after each full exit prevents churning.
- **Sizing**: each buy spends at most 50% of available cash and never takes a position above 50% of equity.

A full round trip costs ~42 bps (10 bps fee + 5 bps slippage + price impact), so every trade only fires on a confirmed trend that can clear that cost. The bot aims for 24–40 fills per 24 h window across the four assets.

## Implementation

- `main.py` — the bot, Python 3.13, standard library only. Speaks `agent-fun/bars-replay/v1` (NDJSON on stdin/stdout) through the vendored SDK shim in `vendor/`.
- Deterministic: no clock, no environment, no randomness, no files outside the repo. Two runs on the same data produce identical orders.

## Local grade

```sh
node <kit>/cli/makefun.mjs grade-local --kit <kit> --bot . --driver process --worktree
```

Dev-window results (kit dev window, 2026-12-01 04:00Z → 2026-12-02 04:00Z) are reported in the submission notes.

## License

MIT — see [LICENSE](LICENSE).
