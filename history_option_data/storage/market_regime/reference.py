"""Loadable research reference for the supplied NIFTY regime plan."""

from dataclasses import asdict

from .classifier import RegimeConfig


def markdown_reference() -> dict:
    config = RegimeConfig()
    return {
        "id": "nifty-md-regime-v1",
        "name": "NIFTY Markdown regime strategy (research only)",
        "source": "Market Regime Engine Implementation Plan.md",
        "scope": "Classify completed candles only. No option legs, orders, sizing, stops, targets or trading P&L.",
        "replay": {"symbol": "NSE:NIFTY50-INDEX", "interval": "5", "spot_only": "1"},
        "strategy": {"strategy": "md-regime-v1", "symbol": "NSE:NIFTY50-INDEX", "interval": "5"},
        "parameters": asdict(config),
        "requirements": [
            "Completed NIFTY spot one-minute OHLC, aggregated into completed five-minute bars in IST.",
            "Valid previous-session OHLC; never use the current session's final high or low.",
            f"At least {config.warmup_bars} valid historical bars for indicator warm-up.",
            "Missing/invalid mandatory data produces UNCERTAIN; candles and indicators are never fabricated.",
        ],
        "rules": [
            {"name": "Bullish candidate", "condition":
             f"EMA{config.ema_fast} > EMA{config.ema_slow}, positive ATR-normalized EMA{config.ema_slow} "
             f"{config.slope_bars}-bar slope, ADX{config.indicator_period} > {config.trend_adx:g}, "
             "and higher-high/higher-low structure or an upside breakout."},
            {"name": "Bearish candidate", "condition":
             f"EMA{config.ema_fast} < EMA{config.ema_slow}, negative ATR-normalized EMA{config.ema_slow} "
             f"{config.slope_bars}-bar slope, ADX{config.indicator_period} > {config.trend_adx:g}, "
             "and lower-high/lower-low structure or a downside breakout."},
            {"name": "Neutral candidate", "condition":
             f"ADX < {config.neutral_adx:g}, absolute EMA gap / ATR < {config.neutral_gap:g}, "
             f"buffered prior-{config.range_bars}-bar containment, no breakout in the last "
             f"{config.breakout_memory} bars, and the implementation's range-width filter."},
            {"name": "Breakout", "condition":
             f"Completed close beyond the prior {config.range_bars}-bar high/low by "
             f"{config.breakout_atr:g} * ATR; current bar excluded from the prior range."},
            {"name": "Confirmation and invalidation", "condition":
             f"{config.confirmations} consecutive matching candidates confirm direction. An established trend "
             f"can persist with ADX >= {config.exit_adx:g}; price crossing EMA{config.ema_slow}, "
             "slope reversal, opposite breakout or invalid core data removes confirmation immediately."},
            {"name": "Volatility and permission", "condition":
             f"ATR{config.indicator_period} / median(previous {config.atr_baseline} ATR values) > "
             f"{config.elevated_atr:g} is ELEVATED. EXTREME/UNKNOWN blocks research signals. "
             "Conflicting or insufficient evidence is UNCERTAIN. Real trade eligibility is always false."},
        ],
        "implementation_notes": [
            f"The MD starts with trend ADX > 20 and gives > 22 as a hysteresis example; the existing engine "
            f"uses > {config.trend_adx:g}. These thresholds are experimental, not validated trading rules.",
            f"The MD requests a tested range-width filter without fixed bounds. The engine currently uses "
            f"{config.min_range_atr:g} to {config.max_range_atr:g} ATR; these bounds are not supplied MD defaults.",
            f"The engine uses {config.structure_bars} consecutive higher/lower bars for structure; the MD "
            "does not specify this count.",
            f"The engine marks ATR ratio > {config.extreme_atr:g} EXTREME. The MD does not prescribe that "
            "ATR-only threshold; it remains an implementation hypothesis.",
            "This V1 sample omits optional futures VWAP, VIX and PCR/OI. The existing context-enabled replay "
            "remains available separately. No second classifier or option strategy is created.",
            "The shared runner journals this strategy's regime decisions and confirmation state. Historical "
            "replay cannot establish live feed freshness or ingestion-time availability. Paper/live trading "
            "and mapped option trades remain disabled.",
        ],
    }
