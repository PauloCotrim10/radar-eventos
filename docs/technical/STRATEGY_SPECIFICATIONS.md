# 100 Strategy Specifications

All entries below are research hypotheses, not validated profitable systems. The strategy registry JSON is the machine-readable source of truth. Every strategy must be made causal and parameterized before implementation.

| # | Strategy ID | Family | Horizon | Initial operational hypothesis |
|---:|---|---|---|---|
| 1 | `TA001_ORB_5M` | MomentumBreakout | intraday | Break above first 5-minute opening range high; require close above level and configurable RVOL; exit by ATR/time stop. |
| 2 | `TA002_ORB_15M` | MomentumBreakout | intraday | Break above first 15-minute opening range high; require close above level and configurable RVOL. |
| 3 | `TA003_ORB_30M` | MomentumBreakout | intraday | Break above first 30-minute opening range high; require close above level and configurable RVOL. |
| 4 | `TA004_ORB_VWAP` | MomentumBreakout | intraday | ORB breakout only when price is above session VWAP and VWAP slope is non-negative. |
| 5 | `TA005_ORB_RVOL` | MomentumBreakout | intraday | ORB breakout with relative volume threshold; RVOL calculated against time-of-day seasonal baseline. |
| 6 | `TA006_ORB_FAILED_BREAK` | MomentumBreakout | intraday | After upside ORB failure, short only after price closes back inside range and confirms lower low; long mirror is separately configurable. |
| 7 | `TA007_HIGH_20D` | MomentumBreakout | swing | Daily close exceeds prior 20-session high; use prior bars only; optional volume and market-trend filters. |
| 8 | `TA008_HIGH_50D` | MomentumBreakout | swing | Daily close exceeds prior 50-session high; use prior bars only. |
| 9 | `TA009_HIGH_52W` | MomentumBreakout | swing_position | Daily close exceeds prior 252-session high; account for split-adjusted prices. |
| 10 | `TA010_DONCHIAN_20` | MomentumBreakout | swing | Close breaks upper Donchian channel computed from preceding 20 completed bars. |
| 11 | `TA011_DONCHIAN_55` | MomentumBreakout | position | Close breaks upper Donchian channel computed from preceding 55 completed bars. |
| 12 | `TA012_VCP` | MomentumBreakout | swing | Operational VCP proxy: at least 3 successive pullbacks with contracting depth/range, declining volume, then pivot breakout; pivot detection must be causal. |
| 13 | `TA013_HIGH_TIGHT_FLAG` | MomentumBreakout | swing | Large prior impulse within a fixed lookback followed by a tight, shallow consolidation and breakout; parameters pre-registered. |
| 14 | `TA014_BULL_FLAG` | MomentumBreakout | swing | Impulse leg followed by bounded retracement/channel; enter on confirmed break of flag high. |
| 15 | `TA015_CUP_HANDLE` | MomentumBreakout | swing | Algorithmic cup/handle geometry with depth, symmetry and handle constraints; enter on pivot close breakout. |
| 16 | `TA016_FLAT_BASE` | MomentumBreakout | swing | Range contraction within maximum base depth and duration; enter on close above resistance. |
| 17 | `TA017_ASC_TRIANGLE` | MomentumBreakout | swing | At least two resistance tests within tolerance and rising swing lows; enter on confirmed resistance break. |
| 18 | `TA018_BULL_PENNANT` | MomentumBreakout | swing | Impulse pole followed by converging range; enter on close above pennant boundary. |
| 19 | `TA019_NR7_BREAK` | MomentumBreakout | swing | Today's true range is smallest of prior 7 completed sessions; enter on next confirmed break of NR7 high. |
| 20 | `TA020_INSIDE_BAR_BREAK` | MomentumBreakout | swing | Inside bar high/low contained within prior bar; enter on break of mother-bar high, with defined expiry. |
| 21 | `TA021_BB_SQUEEZE` | MomentumBreakout | swing | Bollinger bandwidth below rolling percentile threshold; enter on upper-band/price breakout with volatility expansion. |
| 22 | `TA022_KELTNER_SQUEEZE` | MomentumBreakout | swing | Bollinger bands contract inside Keltner channels; enter on confirmed bullish expansion. |
| 23 | `TA023_GAP_GO` | MomentumBreakout | intraday | Positive overnight gap above threshold plus opening volume; enter break of initial range high; avoid look-ahead. |
| 24 | `TA024_GAP_CONTINUATION` | MomentumBreakout | intraday | Positive gap holds above VWAP and opening range midpoint; enter confirmed continuation breakout. |
| 25 | `TA025_RS_BREAKOUT` | MomentumBreakout | swing | Stock relative-strength ratio versus SPY makes a rolling high and stock price breaks a defined resistance. |
| 26 | `TA026_EMA9_BOUNCE` | TrendPullback | swing | In uptrend, intraday/daily low tests EMA9 and bar closes back above; trend filter configurable. |
| 27 | `TA027_EMA21_BOUNCE` | TrendPullback | swing | In uptrend, low tests EMA21 and close recovers above; define touch tolerance and confirmation. |
| 28 | `TA028_SMA50_BOUNCE` | TrendPullback | swing | In uptrend, price tests SMA50 and closes back above; exclude repeated signals within cooldown. |
| 29 | `TA029_10W_MA_BOUNCE` | TrendPullback | position | Weekly low tests 10-week SMA and weekly close recovers above; use only completed weekly bars. |
| 30 | `TA030_20W_MA_BOUNCE` | TrendPullback | position | Weekly test and recovery of 20-week SMA, with weekly trend filter. |
| 31 | `TA031_40W_MA_BOUNCE` | TrendPullback | position | Weekly test and recovery of 40-week SMA; slow trend regime filter. |
| 32 | `TA032_SMA200_RECLAIM` | TrendPullback | position | Close crosses from below to above SMA200; require persistence or retest confirmation variant. |
| 33 | `TA033_GOLDEN_CROSS` | TrendPullback | position | SMA50 crosses above SMA200; signal only after close; test as entry and regime filter separately. |
| 34 | `TA034_EMA9_21_CROSS` | TrendPullback | swing | EMA9 crosses above EMA21; optionally require price above EMA50. |
| 35 | `TA035_EMA21_50_CROSS` | TrendPullback | swing | EMA21 crosses above SMA50; define exact EMA/SMA choice in config. |
| 36 | `TA036_MA_RIBBON_EXPANSION` | TrendPullback | position | Short-to-long moving averages align bullish and normalized spread expands above threshold. |
| 37 | `TA037_MA_20_50_200_ALIGN` | TrendPullback | position | Close>SMA20>SMA50>SMA200; entry on first alignment or pullback variant. |
| 38 | `TA038_MACD_ZERO_CROSS` | TrendPullback | swing | MACD line crosses above zero on completed bar; test with trend filter. |
| 39 | `TA039_MACD_SIGNAL_CROSS` | TrendPullback | swing | MACD line crosses above signal line; test histogram and trend filters. |
| 40 | `TA040_ADX_TREND` | TrendPullback | swing | ADX exceeds threshold and +DI>-DI; entry on directional confirmation, exit on trend deterioration. |
| 41 | `TA041_SUPERTREND_FLIP` | TrendPullback | swing | Supertrend changes from bearish to bullish on completed bar; ATR multiplier and period fixed per trial. |
| 42 | `TA042_VWAP_RECLAIM` | TrendPullback | intraday | Price crosses above session VWAP after trading below; require close confirmation and optional VWAP slope. |
| 43 | `TA043_ANCHORED_VWAP_BOUNCE` | TrendPullback | swing | Price tests anchored VWAP from a pre-defined event (earnings, swing low, 52-week high) and closes above. |
| 44 | `TA044_PARABOLIC_SAR` | TrendPullback | swing | Parabolic SAR flips below price; evaluate only with trend/volatility filters. |
| 45 | `TA045_ATR_TRAILING_TREND` | TrendPullback | position | Enter on trend breakout; exit when close crosses ATR-based trailing stop; compare Chandelier variants. |
| 46 | `TA046_RSI2_REVERSAL` | MeanReversion | swing | RSI(2) below threshold in eligible long-term uptrend; enter next bar, exit at mean/RSI threshold or time stop. |
| 47 | `TA047_RSI14_OVERSOLD` | MeanReversion | swing | RSI(14) crosses back above oversold threshold after entering oversold zone. |
| 48 | `TA048_RSI_BULL_DIVERGENCE` | MeanReversion | swing | Causal pivot lows: price lower low while RSI higher low; signal only after second pivot confirmed. |
| 49 | `TA049_MACD_BULL_DIVERGENCE` | MeanReversion | swing | Causal price lower low with MACD/histogram higher low; confirm with bullish trigger. |
| 50 | `TA050_BB_LOWER_RECLAIM` | MeanReversion | swing | Close below lower Bollinger band followed by close back inside; test trend-conditioned variant. |
| 51 | `TA051_BB_MEAN_REVERSION` | MeanReversion | swing | Standardized distance from moving average exceeds negative threshold; enter on re-entry toward mean. |
| 52 | `TA052_ZSCORE_REVERSION` | MeanReversion | swing | Rolling return/price residual z-score below negative threshold; use stationary definition and fixed lookback. |
| 53 | `TA053_VWAP_MEAN_REVERSION` | MeanReversion | intraday | Intraday deviation from VWAP exceeds volatility-scaled threshold and reverses; time-of-day normalization required. |
| 54 | `TA054_GAP_FILL` | MeanReversion | intraday | Negative gap partially/fully fills; enter only after reversal confirmation; define fill target and session expiry. |
| 55 | `TA055_FAILED_BREAKDOWN` | MeanReversion | swing | Price breaks prior support intrabar/close then reclaims support; require confirmation and invalidate below sweep low. |
| 56 | `TA056_CAPITULATION_REVERSAL` | MeanReversion | swing | Extreme volume and downside range percentile followed by close recovery; avoid subjective labels. |
| 57 | `TA057_THREE_DAY_SELL_OFF` | MeanReversion | swing | Three-session cumulative loss below historical percentile; enter next bar only with defined trend filter. |
| 58 | `TA058_FIVE_DAY_OVERSOLD` | MeanReversion | swing | Five-session return below rolling percentile; test unconditional and market-regime-conditioned variants. |
| 59 | `TA059_STOCHASTIC_REVERSAL` | MeanReversion | swing | Stochastic %K crosses above %D below oversold threshold; confirm completed bar. |
| 60 | `TA060_CONNORS_RSI` | MeanReversion | swing | Connors RSI composite below threshold; specify RSI period, streak RSI and percent-rank windows. |
| 61 | `TA061_DOUBLE_BOTTOM` | StructurePriceAction | swing | Two confirmed swing lows within price tolerance separated by minimum duration; enter neckline breakout. |
| 62 | `TA062_DOUBLE_TOP_FAILURE` | StructurePriceAction | swing | Two highs within tolerance followed by neckline/support break; short variant only where permitted. |
| 63 | `TA063_INVERSE_HEAD_SHOULDERS` | StructurePriceAction | swing | Causal pivot-based head/shoulders geometry and neckline breakout. |
| 64 | `TA064_HEAD_SHOULDERS` | StructurePriceAction | swing | Causal pivot-based bearish structure and neckline breakdown. |
| 65 | `TA065_WYCKOFF_SPRING` | StructurePriceAction | swing | Range support sweep followed by close back inside range and subsequent strength confirmation. |
| 66 | `TA066_WYCKOFF_SOS` | StructurePriceAction | swing | Strong range expansion above trading-range resistance followed by successful retest. |
| 67 | `TA067_WYCKOFF_LPS` | StructurePriceAction | swing | Higher-low retest after sign of strength; enter on local resistance break. |
| 68 | `TA068_WYCKOFF_UPTHRUST` | StructurePriceAction | swing | Resistance sweep followed by close back inside range and bearish confirmation. |
| 69 | `TA069_SR_FLIP` | StructurePriceAction | swing | Prior resistance breakout followed by retest that holds as support. |
| 70 | `TA070_LIQUIDITY_SWEEP_LOW` | StructurePriceAction | intraday | Sweep of prior session/swing low then reclaim; levels must be known before event. |
| 71 | `TA071_LIQUIDITY_SWEEP_HIGH` | StructurePriceAction | intraday | Sweep of prior session/swing high then rejection; levels must be known before event. |
| 72 | `TA072_FVG_RETEST` | StructurePriceAction | intraday_swing | Three-candle imbalance definition; enter on first retest with directional confirmation; test fill rules. |
| 73 | `TA073_ORDER_BLOCK_RETEST` | StructurePriceAction | swing | Mechanical definition of last opposing candle before displacement; retest entry; avoid discretionary labelling. |
| 74 | `TA074_PINBAR_REVERSAL` | StructurePriceAction | swing | Wick/body ratio and location constraints; enter only on next-bar confirmation. |
| 75 | `TA075_ENGULFING_BREAKOUT` | StructurePriceAction | swing | Bullish engulfing at pre-defined support followed by break of engulfing high. |
| 76 | `TA076_ELLIOTT_WAVE3` | ElliottFibonacci | position | Algorithmic pivot sequence identifies candidate wave-2 completion; enter only after wave-1 high break; no retrospective relabeling. |
| 77 | `TA077_ELLIOTT_WAVE5` | ElliottFibonacci | position | Causal wave-4 correction candidate and break of wave-3/structure trigger; exploratory hypothesis. |
| 78 | `TA078_ELLIOTT_ABC_COMPLETION` | ElliottFibonacci | swing | Causal A-B-C pivot geometry; enter after C pivot confirmation and trigger break. |
| 79 | `TA079_ELLIOTT_WAVE2_RETRACE` | ElliottFibonacci | swing | After impulse leg, retracement zone and reversal trigger; test without subjective wave labels. |
| 80 | `TA080_FIB_382_BOUNCE` | ElliottFibonacci | swing | Predefined confirmed impulse swing; retracement to 38.2% zone and bullish close. |
| 81 | `TA081_FIB_50_BOUNCE` | ElliottFibonacci | swing | Predefined confirmed impulse swing; retracement to 50% zone and bullish close. |
| 82 | `TA082_FIB_618_BOUNCE` | ElliottFibonacci | swing | Predefined confirmed impulse swing; retracement to 61.8% zone and bullish close. |
| 83 | `TA083_FIB_786_REVERSAL` | ElliottFibonacci | swing | Predefined confirmed impulse swing; 78.6% test and reversal confirmation. |
| 84 | `TA084_FIB_1618_EXTENSION` | ElliottFibonacci | position | Use confirmed impulse/correction anchors; evaluate 1.618 as exit target, not guaranteed forecast. |
| 85 | `TA085_FIB_CONFLUENCE` | ElliottFibonacci | swing | Pre-registered confluence zone from Fib + moving average/support; require independent confirmation. |
| 86 | `TA086_CROSS_SECTIONAL_MOMENTUM` | QuantFactors | position | Rank point-in-time eligible S&P 500 constituents by 12-1 month total return; long top decile, rebalance monthly. |
| 87 | `TA087_RESIDUAL_MOMENTUM` | QuantFactors | position | Rank residual momentum after market/sector factor regression; long top decile; point-in-time data. |
| 88 | `TA088_INDUSTRY_RELATIVE_STRENGTH` | QuantFactors | position | Rank industry groups by trailing risk-adjusted return; overweight top groups and leaders. |
| 89 | `TA089_RS_VS_SPY` | QuantFactors | swing | Stock/SPY ratio makes rolling high; rebalance or signal on defined lookback. |
| 90 | `TA090_RS_VS_SECTOR` | QuantFactors | swing | Stock/sector ETF ratio makes rolling high; sector mapping point-in-time. |
| 91 | `TA091_TIME_SERIES_MOMENTUM` | QuantFactors | position | Long when trailing 12-month excess return positive; test 1/3/6/12-month horizons. |
| 92 | `TA092_VOL_ADJUSTED_MOMENTUM` | QuantFactors | position | Momentum score divided by realized volatility; cross-sectional rank. |
| 93 | `TA093_QUALITY_MOMENTUM` | QuantFactors | position | Combine momentum rank with point-in-time profitability/quality score; avoid future financial data. |
| 94 | `TA094_VALUE_MOMENTUM` | QuantFactors | position | Combine valuation and momentum ranks; fundamental data lagged by actual public filing date. |
| 95 | `TA095_EARNINGS_SURPRISE_DRIFT` | QuantFactors | swing | Positive standardized earnings surprise and positive post-release price reaction; enter after public release. |
| 96 | `TA096_PEAD` | QuantFactors | swing_position | Post-earnings announcement drift; use timestamped announcement and actual tradable next bar. |
| 97 | `TA097_LOW_VOL_MOMENTUM` | QuantFactors | position | Momentum rank among lower-volatility subset; test risk-adjusted portfolio construction. |
| 98 | `TA098_BREAKOUT_PROBABILITY` | QuantFactors | all | Train calibrated classifier on causal features to estimate breakout probability; strict time-series CV and calibration. |
| 99 | `TA099_REGIME_SWITCHING` | QuantFactors | all | Select among pre-validated strategies using lagged market trend/volatility/breadth regime features. |
| 100 | `TA100_MULTI_FACTOR_ENSEMBLE` | QuantFactors | all | Combine only validated signals with out-of-sample weights; cap correlated strategies and prevent double-counting. |