# V9.0 production release gates

A green build alone is not a production release.

1. Data provenance: each quote includes symbol, provider, timestamp, timezone, session, delay class and currency.
2. Freshness: stale/missing/market-closed states are distinguished; stale data cannot create actionable signals.
3. Corporate actions: adjusted/unadjusted OHLC handling is documented and tested for splits/dividends.
4. Indicators: deterministic unit tests plus comparison against an independent reference dataset.
5. Signals: explicit entry/stop/target state machine; premarket/after-hours triggers are pending confirmation, not active fills.
6. Risk: position sizing caps per-trade risk; supports fractional-share policy and buying-power constraints.
7. Backtest: chronological walk-forward split, commissions/slippage, no look-ahead bias, delisted-symbol/survivorship caveats.
8. Universe: source, refresh timestamp, duplicate/delisted handling and per-symbol coverage report for the requested 550+ symbols.
9. AI: AI may explain verified structured data only; it cannot invent quotes, confidence or historical win rates.
10. Security: secrets server-side, authentication reviewed, rate limits and error redaction enabled.
11. Mobile: iPhone Safari layout, touch targets, loading/error/empty states and offline/retry behavior checked.
12. Deployment: staging smoke test, rollback artifact, production URL health check and post-deploy verification.

Until all gates are checked, display “BETA / NOT A LIVE TRADING SIGNAL”.
