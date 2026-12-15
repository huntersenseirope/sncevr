# Replay Trader – sheet from public sources

- Package: `nl.buqe.chartreplay` (developer Daan Koeman)
- Date: 2026-11-24. **Public sources, not the APK**.

| Found | Source |
|---|---|
| replays real historical data bar by bar «as if it were live», to practice without risk | [mwm.ai, from the store listing](https://mwm.ai/apps/replay-trader/6778979705) |
| simulated environment: you open and close positions while the bars advance | same |
| from APK | — |

Similar apps of the same kind add: choosing a start date and time from a calendar
([TradeSimuFx](https://apps.apple.com/jp/app/fxtester/id1516365841?l=en)) and replaying your own real
trades imported from a file ([TradeReplay for Mac](https://apps.apple.com/app/id6766245495)).

## What to bring to QTS

- Replay starting from a chosen date, then bar by bar; at each step only the data
  up to t (the same anti-look-ahead rule as the project).
- Extension: overlay the bot's real trades on the replay (from the `bot-state` branch) to
  review the decisions taken.
