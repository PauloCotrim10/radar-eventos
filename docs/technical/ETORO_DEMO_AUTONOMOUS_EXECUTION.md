# eToro Demo Autonomous Execution Addendum

## Scope
Implement automatic order execution ONLY against the user's existing eToro Demo/virtual trading account. No real-money trading, no Agent Portfolio creation, no live API key, and no broker write access for the real environment.

## Important product distinction
eToro documents a Demo Trading API with demo portfolio endpoints and a demo order endpoint. eToro Agent Portfolios are a distinct product and may involve real funds being allocated/copy-traded despite the agent portfolio itself showing a virtual balance. Do not create or use Agent Portfolios for this paper-trading project.

## Required environment isolation
Use separate credentials and configuration:
- `ETORO_TRADING_MODE=demo`
- `ETORO_DEMO_API_KEY`
- `ETORO_DEMO_USER_KEY`
- `ETORO_DEMO_WRITE_ENABLED=false` initially

The app must refuse to start execution if mode is not exactly `demo`, if credentials are missing, or if any real-mode setting is detected. No real credentials should be present in the environment. Never print secrets in logs. `.env` must be gitignored.

## Execution phases
1. Read-only connectivity: authenticate, retrieve Demo account and positions, retrieve instrument metadata and quotes.
2. Shadow mode: generate signals and hypothetical orders; no POST calls.
3. Demo execution: after explicit user configuration, enable Demo write scope and execute orders only through the documented Demo execution endpoint.
4. Reconciliation: after each order, query order/position state and reconcile fills, partial fills, rejects, cash, exposure and P/L.
5. Performance reporting: equity curve, realized/unrealized P&L, costs, slippage proxy, turnover, drawdown and per-strategy attribution.

## Execution service design
- Single centralized execution gateway; strategies never call broker endpoints directly.
- Strategy agents emit proposals only.
- Risk manager validates every proposed order.
- Portfolio allocator resolves collisions and duplicate signals.
- Execution gateway validates instrument ID, market status, order size, buying power, exposure, cash, leverage and duplicate client intent.
- Idempotency: persist a unique internal order intent ID and prevent duplicate submissions on retries.
- Circuit breakers: stale data, API errors, rate limits, large spreads, volatility shock, daily loss limit, drawdown limit, repeated rejects, portfolio mismatch.
- Kill switch: immediately stop new orders; optional controlled cancellation/close policy must be separately configured.
- Every order and decision is auditable with timestamps, strategy/version, evidence, parameters, risk checks, API request ID and broker response.
- Do not assume Demo fills/slippage reproduce live execution.

## Initial risk policy (configurable; user must approve values)
Suggested conservative paper-trading defaults, not investment advice:
- No leverage; long-only initially.
- Max risk at stop per trade: 0.25% of virtual equity.
- Max single position: 5% of virtual equity.
- Max aggregate exposure: 50% of virtual equity.
- Max concurrent positions: 10.
- Daily loss circuit breaker: 1.5% of start-of-day equity.
- Portfolio drawdown circuit breaker: 8% from peak.
- No averaging down.
- No new position when quote/data is stale or spread exceeds configured threshold.
- Avoid holding through earnings initially unless the strategy is explicitly event-tested.
These values must live in a versioned configuration file and be displayed in the dashboard.

## Strategy-to-order policy
- Do not run all 100 strategies as independent trading accounts.
- Signals are grouped by family and deduplicated.
- A strategy is eligible for Demo execution only after its causal tests and walk-forward research gates pass.
- Begin with 10 representative strategies and a small set of liquid S&P 500 instruments.
- A strategy's signal must include entry trigger, invalidation, expiry, timeframe and rationale.
- The portfolio allocator selects one coherent position plan where signals conflict.
- Elliott Wave and subjective pattern detectors remain research-only until their definitions are reproducible and robust.

## eToro API requirements
Use current official eToro API docs as source of truth for endpoint paths, schemas, scopes, order types, instrument identifiers, rate limits and position reconciliation. Expected documented separation includes Demo portfolio reads and Demo order execution. Do not copy endpoint assumptions from unofficial SDKs.
- Read account/portfolio from Demo namespace.
- Submit orders only to the Demo execution namespace.
- Require Demo-specific write permission; read-only first.
- Generate a unique `x-request-id` per request.
- Handle HTTP 429 using documented rate-limit policy and backoff.
- Confirm every accepted order by querying resulting order/position state.
- Never fall back from Demo endpoint to real endpoint.

## Required tests
- Unit tests for risk calculations, sizing, rounding and duplicate suppression.
- Contract tests with mocked eToro Demo responses.
- Negative tests proving real endpoints are rejected.
- Test that `ETORO_TRADING_MODE=real` hard-fails.
- Test that a Demo API outage does not trigger a real-mode fallback.
- Test partial fills, rejected orders, stale quotes, market closed, insufficient funds, rate limit and timeout after broker acceptance.
- End-to-end test: Event Radar/technical signal -> committee -> risk -> demo order intent -> demo API -> reconciliation.
- Kill-switch test.

## Claude Code first tasks
1. Inspect the repository and current handoff docs.
2. Verify eToro current API documentation and exact Demo scopes/endpoints.
3. Map existing portfolio, investment-signal and approval services.
4. Propose a Demo-only execution design without modifying existing workflows.
5. Implement read-only Demo connectivity and tests first.
6. Implement shadow mode.
7. Only after user explicitly enables it, implement Demo order writes.
8. Add UI status clearly labelled `DEMO / VIRTUAL — NOT REAL MONEY`.
9. Keep live execution entirely absent from this implementation.
