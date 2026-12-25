"""Shared indicator maths for the MCP servers.

RSI and ADX use Wilder's smoothing (seeded with a simple average, then
alpha = 1/period), which is what exchanges and charting tools display. Plain
rolling means give materially different readings.
"""

from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

# Wilder smoothing remembers its seed, so load about this many periods of
# history before trusting the latest value.
WILDER_WARMUP_PERIODS = 10


def warmup_bars(period: int, requested: int) -> int:
    """Bars to fetch so a Wilder indicator of ``period`` has settled."""
    return max(requested, period * WILDER_WARMUP_PERIODS)


def wilder_smooth(series: pd.Series, period: int) -> pd.Series:
    """Wilder's moving average. Leading NaNs are skipped before seeding."""
    values = series.to_numpy(dtype=float)
    out = np.full(len(values), np.nan)
    valid = np.flatnonzero(~np.isnan(values))
    if len(valid) == 0 or len(values) - valid[0] < period:
        return pd.Series(out, index=series.index)

    seed = valid[0] + period - 1
    out[seed] = values[valid[0]:seed + 1].mean()
    for i in range(seed + 1, len(values)):
        out[i] = (out[i - 1] * (period - 1) + values[i]) / period
    return pd.Series(out, index=series.index)


def wilder_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """Wilder RSI. 100 when there are no losses, 50 when price never moved."""
    delta = close.astype(float).diff()
    avg_gain = wilder_smooth(delta.clip(lower=0), period)
    avg_loss = wilder_smooth(-delta.clip(upper=0), period)
    total = avg_gain + avg_loss
    rsi = 100 * avg_gain / total.where(total != 0)
    return rsi.mask(total == 0, 50.0)


def wilder_adx(df: pd.DataFrame, period: int = 14) -> pd.DataFrame:
    """Return a frame with ``adx``, ``plus_di`` and ``minus_di``."""
    high, low, close = (df[c].astype(float) for c in ("high", "low", "close"))
    prev_close = close.shift()
    true_range = pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1
    ).max(axis=1)

    up, down = high.diff(), -low.diff()
    plus_dm = up.where((up > down) & (up > 0), 0.0)
    minus_dm = down.where((down > up) & (down > 0), 0.0)
    # The first bar has no previous bar, so it has no directional movement.
    for s in (true_range, plus_dm, minus_dm):
        s.iloc[0] = np.nan

    atr = wilder_smooth(true_range, period)
    atr = atr.where(atr != 0)
    plus_di = 100 * wilder_smooth(plus_dm, period) / atr
    minus_di = 100 * wilder_smooth(minus_dm, period) / atr
    di_sum = plus_di + minus_di
    dx = (100 * (plus_di - minus_di).abs() / di_sum.where(di_sum != 0)).mask(di_sum == 0, 0.0)
    return pd.DataFrame(
        {"adx": wilder_smooth(dx, period), "plus_di": plus_di, "minus_di": minus_di}
    )


def swing_points(prices: pd.Series, kind: str, window: int) -> List[int]:
    """Positions of confirmed swing highs/lows, oldest first.

    A swing needs ``window`` bars on each side, so the newest bars can never
    qualify. On a flat top or bottom only the first bar counts.
    """
    values = prices.to_numpy(dtype=float)
    if kind == "low":
        values = -values
    return [
        i for i in range(window, len(values) - window)
        if values[i] > values[i - window:i].max()
        and values[i] >= values[i + 1:i + window + 1].max()
    ]


def find_divergence(
    df: pd.DataFrame, rsi: pd.Series, kind: str, lookback: int, window: int, max_age: int
) -> Optional[Dict[str, Any]]:
    """Regular divergence between the last two swings in time order.

    kind="high": higher high in price with a lower RSI (bearish).
    kind="low": lower low in price with a higher RSI (bullish).
    Returns None if the latest swing is older than ``max_age`` bars or price
    has already traded beyond it.
    """
    prices = df[kind].astype(float)
    first = len(prices) - lookback
    swings = [
        i for i in swing_points(prices, kind, window)
        if i >= first and not np.isnan(rsi.iloc[i])
    ]
    if len(swings) < 2:
        return None

    prev, last = swings[-2:]
    sign = 1 if kind == "high" else -1
    price_extends = sign * (prices.iloc[last] - prices.iloc[prev]) > 0
    rsi_fades = sign * (rsi.iloc[last] - rsi.iloc[prev]) < 0
    exceeded = (sign * (prices.iloc[last + 1:] - prices.iloc[last]) > 0).any()
    bars_ago = len(prices) - 1 - last
    if not (price_extends and rsi_fades) or exceeded or bars_ago > max_age:
        return None

    def describe(i: int) -> Dict[str, Any]:
        return {
            "price": round(float(prices.iloc[i]), 8),
            "rsi": round(float(rsi.iloc[i]), 2),
            "bars_ago": len(prices) - 1 - i,
        }

    return {"previous_swing": describe(prev), "latest_swing": describe(last)}
