"""Small per-process cache of completed OHLCV, keyed by market and bar boundary."""
import time
from threading import Lock

import ccxt
import numpy as np
import pandas as pd

_cache = {}
_lock = Lock()


def closed_frame(exchange, pair, timeframe, limit):
    if not 1 <= limit <= 999:
        raise ValueError("Request 1–999 closed bars")
    now = int(time.time() * 1000)
    width = ccxt.Exchange.parse_timeframe(timeframe) * 1000
    key = (exchange, pair, timeframe)
    with _lock:
        saved = _cache.get(key)
        if saved and saved[0] > now and len(saved[1]) >= limit:
            return saved[1].tail(limit).reset_index(drop=True).copy()
    bars = exchange.fetch_ohlcv(pair, timeframe, limit=limit + 1)
    df = pd.DataFrame(bars, columns=["timestamp", "open", "high", "low", "close", "volume"])
    ts = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
    ends = ts + (pd.DateOffset(months=1) if timeframe == "1M" else pd.Timedelta(milliseconds=width))
    mask = ends <= pd.Timestamp(now, unit="ms", tz="UTC")
    df = df.loc[mask].tail(limit).copy()
    if df.empty:
        raise ValueError("No closed candles")
    df["timestamp"] = ts.loc[df.index].dt.tz_localize(None)
    expected = ends.loc[df.index].reset_index(drop=True)
    opened = ts.loc[df.index].reset_index(drop=True)
    if not (opened.iloc[1:].array == expected.iloc[:-1].array).all():
        raise ValueError("Missing or duplicated candles")
    next_close = expected.iloc[-1] + (pd.DateOffset(months=1) if timeframe == "1M"
                                      else pd.Timedelta(milliseconds=width))
    if next_close.timestamp() * 1000 <= now:
        raise ValueError("Stale candles")
    cols = ["open", "high", "low", "close", "volume"]
    df[cols] = df[cols].astype(float)
    if (not np.isfinite(df[cols]).all().all() or (df.volume < 0).any()
            or (df.low <= 0).any() or (df.low > df[["open","close"]].min(axis=1)).any()
            or (df.high < df[["open","close"]].max(axis=1)).any()):
        raise ValueError("Invalid OHLCV")
    df.attrs.update(exchange=exchange.id, market=pair, timeframe=timeframe,
                    closed_at=expected.iloc[-1].isoformat())
    with _lock:
        if len(_cache) >= 128:
            _cache.pop(next(iter(_cache)))
        _cache[key] = min(now + 30000, next_close.timestamp() * 1000), df
    return df.reset_index(drop=True).copy()
