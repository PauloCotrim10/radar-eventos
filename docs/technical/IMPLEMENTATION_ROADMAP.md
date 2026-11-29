# Implementation Roadmap

## Phase 0 — Reconnaissance and baseline (no production changes)
- Map actual repository, current Radar pipeline and agent graph.
- Run tests; capture baseline.
- Map actual schemas and existing signal contracts.
- Confirm data providers, licenses and coverage.
- Produce integration plan and identify unknowns.

Exit: approved plan with file-level reuse map and no unresolved destructive changes.

## Phase 1 — Data foundation and contracts
- Canonical security identity and point-in-time S&P 500 membership.
- Market calendar and session definitions.
- Market-data adapter interface and data-quality checks.
- Normalized OHLCV and corporate actions.
- Feature computation with as-of guarantees.
- Technical signal schema and audit lineage.

Exit: golden data fixtures, unit/integration tests, reproducible data snapshot.

## Phase 2 — Backtest engine
- Event-driven simulator and portfolio accounting.
- Realistic fills/cost model.
- Corporate actions, delistings, liquidity and trading sessions.
- Walk-forward, holdout and regime reporting.
- Experiment registry and reproducibility.

Exit: benchmark strategies and hand-calculated fixtures reconcile.

## Phase 3 — Ten representative plugins
Implement:
- TA001 ORB_5M
- TA007 HIGH_20D
- TA012 VCP
- TA027 EMA21_BOUNCE
- TA029 10W_MA_BOUNCE
- TA046 RSI2_REVERSAL
- TA065 WYCKOFF_SPRING
- TA082 FIB_618_BOUNCE
- TA086 CROSS_SECTIONAL_MOMENTUM
- TA099 REGIME_SWITCHING

For each: spec, parameter grid, code, tests, sample output, backtest report, failure modes.

Exit: reproducible reports and no leakage.

## Phase 4 — Family expansion
Implement remaining 90 in batches. Prioritize shared feature reuse. Do not launch all strategies with expensive intraday data until coverage/cost is approved.

Exit: 100 registry entries implemented or explicitly marked blocked/deferred with reason.

## Phase 5 — Radar integration
- Add technical-first candidate path and event-first technical enrichment.
- Add confluence evidence and family de-duplication.
- Add CIO/committee dossier sections and contrarian/risk review.
- Add UI panel and alert types behind feature flags.

Exit: integration tests prove existing Radar still works when technical layer is disabled and enabled.

## Phase 6 — Shadow/paper research
- Run scheduled signals without orders.
- Monitor stale data, false positives, drift, calibration, signal decay and strategy correlation.
- Compare simulated fills to observable market conditions.

Exit: operational review, documented failure modes and explicit human decision.

## Phase 7 — Future live-trading discussion
Out of scope for this implementation. Requires separate authorization, compliance review, broker permissions, risk limits, kill switch and explicit human approval. No order placement in this project phase.
