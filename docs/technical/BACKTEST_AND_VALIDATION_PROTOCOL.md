# Backtest and Validation Protocol

## 1. Research standard
Every strategy begins as `SPECIFICATION_DRAFT`, then `IMPLEMENTED_UNTESTED`, `IN_SAMPLE`, `OUT_OF_SAMPLE`, `PAPER_SHADOW`, and only then `RESEARCH_VALIDATED`. These statuses describe research maturity, not a promise of future returns.

## 2. Universe and point-in-time data
- Use historical S&P 500 constituent membership with effective dates, including additions, removals, delistings and ticker/security-ID changes.
- Never backtest the current 500 constituents over the entire history.
- Include delisting returns and corporate actions.
- Store both raw and adjusted prices; define which one each feature/execution model uses.
- Dividends and splits must be handled consistently.
- Preserve publication timestamps for earnings, filings, news and macro releases.
- Use data available at the decision timestamp only.
- Document vendor coverage gaps and licensing.

## 3. Execution model
- A signal generated from a completed bar cannot fill at that same bar's close unless the strategy explicitly models a market-on-close order submitted before the relevant cutoff and has data to justify it.
- Default: next bar open or realistic next executable quote.
- Intraday strategies require timestamped bid/ask or conservative spread model.
- Include commissions, regulatory/exchange fees where applicable, spread, slippage, market impact and borrow cost/availability for shorts.
- Stress costs at 1x, 1.5x and 2x base assumptions.
- Model partial fills, halts, limit-up/down and liquidity constraints where data permits.
- No fractional fills at impossible prices.
- Respect regular session, pre-market and after-hours rules explicitly.

## 4. Train / validation / test
Use chronological splits, not random shuffling:
- Initial development window: approximately 60%.
- Validation: approximately 20%.
- Untouched final test: approximately 20%.
This is a starting template; choose actual dates based on data coverage and strategy horizon.
- Add rolling walk-forward windows.
- Purge overlapping labels/trades where needed and apply embargo around boundaries.
- Keep a final holdout untouched until strategy and parameters are frozen.
- Re-run across bull, bear, sideways, high-volatility and low-volatility regimes.
- Report by sector, market cap, liquidity, year and regime.

## 5. Multiple testing / overfitting
There are 100 strategies and many parameter variants. Record every attempted configuration, including failed experiments.
- Pre-register bounded parameter grids.
- Avoid optimizing on final test.
- Use Deflated Sharpe Ratio where assumptions are met.
- Use Probability of Backtest Overfitting / combinatorially symmetric cross-validation where suitable.
- Apply false-discovery or family-wise corrections when testing many hypotheses.
- Use bootstrap confidence intervals and block bootstrap for serial dependence.
- Compare with simple baselines.
- Prefer broad stable parameter plateaus over a single sharp optimum.
- Report number of trials and selection procedure.

## 6. Required metrics
At minimum:
- CAGR, total return, excess return versus SPY and sector benchmark.
- Annualized volatility, Sharpe, Sortino, Calmar.
- Maximum drawdown, drawdown duration, recovery time.
- Profit factor, expectancy, win rate, average win/loss, payoff ratio.
- Turnover, exposure, trade count, average holding period.
- Capacity estimate, average traded notional, participation rate.
- Tail loss, worst day/week/month, expected shortfall where appropriate.
- Long/short attribution and borrow cost if relevant.
- Performance by year, regime, sector, size and liquidity.
- Gross and net-of-cost performance.
Do not use a fixed universal win-rate target. A low win-rate trend strategy can be valid if payoff and drawdown are attractive.

## 7. Benchmarks and controls
- SPY buy-and-hold for broad equity exposure.
- Sector ETF or sector index for sector-relative strategies.
- Cash/T-bill benchmark for absolute return strategies.
- Buy-and-hold of same constituent universe as a diagnostic, not as sole benchmark.
- Randomized-entry or shuffled-signal controls where useful.
- Compare equal-weight and risk-weighted portfolio variants.

## 8. Signal validation
Each signal must be tested for:
- Causality: no future bar/feature used.
- Stability: small parameter changes do not destroy performance.
- Robustness: multiple periods and regimes.
- Economic rationale: explain why edge may exist.
- Capacity: sufficient liquidity at intended capital.
- Incrementality: adds value beyond existing event/fundamental signals.
- Correlation: does not duplicate another strategy's exposure.
- Calibration: if probability/confidence is displayed, test reliability and calibration.

## 9. Portfolio-level validation
Individual strategy results are not sufficient. Evaluate combined portfolios:
- Correlation and overlap between strategies.
- Family concentration and sector concentration.
- Risk contribution, not just capital allocation.
- Concurrent signal collisions.
- Exposure caps, volatility targeting and drawdown controls.
- Turnover and transaction costs after aggregation.
- Marginal contribution to portfolio Sharpe/drawdown.
- Ablation tests: remove one family at a time.
- Robustness to delayed execution and missed signals.

## 10. Acceptance gates (initial, configurable)
A strategy may progress to paper-shadow only if:
- No known look-ahead/survivorship/data leakage.
- Positive net expectancy out-of-sample with uncertainty reported.
- Adequate trade count for the horizon; report confidence intervals.
- Net performance not dependent on one ticker, sector or short period.
- Cost stress does not erase the entire edge.
- Drawdown and tail risk within approved limits.
- Parameter robustness and regime analysis documented.
- Baseline comparison and independent review completed.

Do not hard-code universal Sharpe, profit-factor or drawdown cutoffs as truth. Make policy thresholds configurable and appropriate to strategy family/horizon.

## 11. Reproducibility
Every experiment stores:
- immutable data snapshot/version and provider
- point-in-time universe snapshot
- strategy code commit and strategy version
- full parameter set and configuration hash
- execution/cost assumptions
- train/validation/test dates
- random seeds
- run timestamp and environment
- raw trades and equity curve
- metrics and validation report
