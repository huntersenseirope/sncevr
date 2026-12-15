# TradingView – sheet from public sources

- Package: `com.tradingview.tradingviewapp`
- Date: 2026-11-24. **Public sources, not the APK**; the «from APK» rows are completed with
  `bash tools/analyze_apps.sh tradingview`.

## Charts and replay

| What | Found | Source |
|---|---|---|
| Android app | native since 2018, with the same drawing tools and indicators as the website | [TradingView blog](https://www.tradingview.com/blog/en/meet-the-tradingview-app-for-android-10038) |
| Charts library | for those who embed their library (Advanced Charts) there are no native wrappers: a WebView with a native ↔ JavaScript bridge is used; on mobile a single price scale and touch zoom/scroll buttons | [Charting Library documentation](https://www.tradingview.com/charting-library-docs/latest/mobile_specifics/) |
| Bar Replay | rewinds the chart and replays it at the chosen speed and resolution | [App Store](https://apps.apple.com/KW/app/id1205990992) |
| Legend on mobile | close and % change; OHLC and indicator values only in «tracking mode» (long press on the bar) | [documentation](https://www.tradingview.com/charting-library-docs/v29/mobile_specifics) |
| Library used by the app itself (WebView or native) | from APK | — |

## Alerts

| What | Found | Source |
|---|---|---|
| Channels | alerts in the cloud, notified by email, app, desktop or **webhook** | [App Store](https://apps.apple.com/kz/app/id1205990992) |
| Problems | users report alerts not synchronized between phone and tablet and a log where each alert must be opened to mark it as read | [App Store](https://apps.apple.com/PL/app/id1205990992), [App Store](https://apps.apple.com/IN/app/id1205990992) |
| FCM, notification channels | from APK | — |

## From the phone

| What | Found | Source |
|---|---|---|
| Paper trading | simulated account built into the chart | [App Store](https://apps.apple.com/KW/app/id1205990992) |
| User request | open the chart directly instead of the watchlist | [App Store](https://apps.apple.com/PL/app/id1205990992) |
| Timeframe | changing the interval on one chart does not change it on the other open ones (complaint) | [App Store](https://apps.apple.com/QA/app/id1205990992) |

## What to bring to QTS

- Replay with speed and step control; one chart drives the cursor and the
  others (drawdown, equity) follow it.
- On mobile show close and change, and the rest only on long press.
- The generic webhook already planned (WEBHOOK_URL) is the same mechanism as
  TradingView; keep a single «read» state per alert, not per device.
- Open the dashboard directly on the chart of the last backtest.


---

📡 Signals: [free trading signals — daily picks](https://194-242-56-10.sslip.io/m/gh)
