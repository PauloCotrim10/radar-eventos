# Architecture and Integration Specification

## 1. Integration principle
The Event Radar remains the system of record for event/fundamental research. Technical Intelligence is an additive capability. Both layers publish normalized, timestamped evidence into a common opportunity/confluence layer.

## 2. Logical components

### Existing layer (reuse after repository inspection)
- Event ingestion: news, SEC filings, earnings, corporate actions, macro and company events.
- Existing research agents: discovery, fundamentals, AI transformation, competitive intelligence, valuation, future/ARK-style opportunity, AI opportunity, contrarian challenge, risk, portfolio construction, CIO/committee, monitoring.
- Existing research reports, valuations, investment signals, portfolios, positions, agent runs and decisions.

### New/additive technical layer
1. Market Data Gateway
   - provider adapters; normalized OHLCV bars; corporate actions; trading calendar; market sessions; data-quality checks.
   - historical point-in-time S&P 500 membership.
   - daily/weekly bars first; intraday bars only where licensing and coverage are adequate.
2. Feature Engine
   - EMA/SMA, RSI, MACD, ATR, ADX, Bollinger/Keltner, VWAP, relative volume, relative strength, volatility, rolling highs/lows, pivots.
   - all features computed using data available at the signal timestamp.
3. Strategy Registry + Plugin Runtime
   - loads 100 plugin specifications.
   - each plugin is deterministic and versioned.
   - emits zero or more normalized signals.
4. Backtest & Validation Engine
   - event-driven execution simulation; realistic costs; portfolio accounting; walk-forward evaluation.
   - immutable experiment configs and data snapshots.
5. Technical Signal Store
   - signal, evidence, parameters, data lineage, run ID, validation state.
6. Confluence Engine
   - joins technical evidence with existing Event Radar records using canonical security ID and temporal validity.
   - no double-counting correlated signals or duplicate source events.
7. CIO / Research Committee
   - receives combined dossier and uncertainty; can request a contrarian review and risk analysis.
8. UI / Alerts
   - existing dashboard gains technical tab/panel, signal timeline, strategy evidence, backtest quality and integrated opportunity dossier.

## 3. Strategy plugin interface
Suggested typed contract (adapt to current code conventions):

```python
class StrategyPlugin(Protocol):
    strategy_id: str
    version: str
    timeframe: str
    required_features: set[str]

    def compute_features(self, context: MarketContext) -> FeatureSet: ...
    def generate_signals(
        self, context: MarketContext, params: Mapping[str, object]
    ) -> list[TechnicalSignal]: ...
    def validate_signal(
        self, context: MarketContext, signal: TechnicalSignal
    ) -> ValidationResult: ...
```

No plugin may access data after `context.as_of`. A signal is not executable merely because a pattern was detected; it must carry a confirmation rule, invalidation, horizon and data quality.

## 4. Normalized TechnicalSignal
Required fields:
- signal_id; security_id; ticker snapshot; strategy_id; strategy_version
- signal_type; direction; timeframe; signal_timestamp; available_at
- observed_at; as_of; entry_reference; invalidation_level; target_logic
- feature_values; parameter_set; evidence_bar_ids; data_provider
- universe_snapshot_id; data_quality_flags; validation_status
- backtest_experiment_id; confidence/calibration metadata (nullable until calibrated)
- created_at; expires_at; research_only flag

Use canonical security ID, not ticker alone, to handle ticker changes and historical mapping.

## 5. Confluence model
Confluence is not a naive sum of indicators. Group evidence into independent domains:
- Event/catalyst: earnings, SEC filings, product announcements, contracts, management changes.
- Fundamental: revenue growth, margins, cash flow, balance sheet, quality.
- Valuation: intrinsic value range, multiples, assumptions, sensitivity.
- Technical: trend, momentum, setup, volume, volatility, relative strength.
- Market regime: index trend, breadth, volatility, sector leadership.
- Risk: liquidity, gap risk, concentration, event proximity, drawdown.

Suggested output:
- opportunity_id, security_id, as_of
- domain_scores and domain_evidence
- positive/negative catalysts
- technical setup and invalidation
- fundamental thesis and valuation range
- expected holding horizon
- risk flags and scenario analysis
- confidence calibration and missing-data warnings
- decision status: research_only / watchlist / committee_review / human_approved / rejected

Do not let multiple correlated technical strategies create artificial confidence. Cluster strategies by family and correlation; cap family contribution. The score must be calibrated against future outcomes before being called a probability.

## 6. Workflow integration
Recommended logical sequence:
1. Existing Event Radar detects/updates an event or company dossier.
2. Security resolver maps event/company to canonical security ID.
3. Technical scheduler runs relevant strategy families for that security and current universe.
4. Signal validator checks freshness, data quality and causal timing.
5. Confluence engine joins new technical evidence with existing fundamental/event evidence.
6. Existing contrarian/risk agents challenge the combined thesis.
7. CIO/committee ranks opportunities and emits research recommendation.
8. Human approval gate remains mandatory before real investment.
9. Monitoring agent watches thesis invalidation, event updates and technical regime changes.

Also support technical-first discovery: a breakout or relative-strength signal may create a Radar candidate and trigger existing fundamental/event research. This is a new entry path into the same research workflow, not a separate workflow.

## 7. Data providers and licensing
Prior project context mentioned Alpaca and Financial Modeling Prep. Verify current contracts, plan limits, exchange coverage, historical depth, corporate actions, point-in-time constituents, delisted securities, intraday granularity, redistribution and commercial-use rights. SEC EDGAR is a filing source, not a complete price-data provider. FRED is macro data. ARK holdings should be timestamped snapshots, not assumed complete historical truth.

Do not pick a provider based only on API convenience. Produce a data coverage matrix before implementation.

## 8. Persistence
Prefer reuse of existing tables and canonical IDs. Add dedicated tables only if needed:
- technical_strategy_definitions
- technical_strategy_versions
- technical_feature_snapshots
- technical_signals
- backtest_experiments
- backtest_metrics
- backtest_trades
- universe_membership_snapshots
- confluence_evidence

Use JSONB for extensible feature/parameter evidence only where relational columns are not needed for filtering. Add indexes for security_id, strategy_id, signal_timestamp, run_id and validation_status.

## 9. Operational controls
- Feature flag `technical_intelligence_enabled`.
- Separate feature flags for intraday, paper mode and each family.
- Read-only market data access.
- No broker order-write permissions.
- Rate limits, retries, provider health, stale-data circuit breaker.
- Idempotent scheduled jobs and deterministic run IDs.
- Audit log of strategy/version/parameters/data snapshot.
