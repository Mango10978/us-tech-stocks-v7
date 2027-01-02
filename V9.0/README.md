# US Tech Stocks Analysis — V9.0

V9.0 is a clean, independent rebuild. It does not copy or import the V8.x application directory. The old code remains untouched for reference only.

## Goals
- Mobile-first iPhone web interface.
- Provider-neutral market data adapters; every quote must carry source, timestamp, delay class and market session.
- Reproducible indicators: EMA(9/20), RSI(14), VWAP (intraday bars only), ATR(14), RVOL.
- Explicit trade-plan states: unavailable, stale, waiting, triggered-pending-confirmation, active, invalidated.
- Risk sizing from account equity and maximum risk; no fabricated prices or guaranteed predictions.
- Historical walk-forward evaluation with costs and out-of-sample metrics.
- Broad US equity universe with symbol validation and per-symbol data-quality status.

## Current delivery status
This folder is the V9.0 clean foundation. The indicator and risk/signal modules are implemented as deterministic Python code. Live provider connectivity, full 550+ symbol ingestion, AI provider integration, deployment and production verification are **not yet complete**. The web shell deliberately shows a no-data state until a real provider is configured.

## Structure
- `engine/indicators.py`: EMA, RSI, ATR, VWAP and relative volume.
- `engine/signals.py`: risk sizing and explicit signal-state evaluation.
- `web/index.html`: responsive iPhone-first dashboard shell; no simulated quotes.
- `tests/`: deterministic unit tests.
- `docs/RELEASE-GATES.md`: acceptance criteria before production.

## Local checks
Python 3.11+:
```bash
python -m unittest discover -s V9.0/tests -v
```

Do not put API keys in source files. Use deployment secrets/environment variables. Never expose keys in browser JavaScript.
