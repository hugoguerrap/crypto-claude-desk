"""Regression tests for the shared indicator maths and the tools built on it."""

import sys
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "mcp-servers"))
from helpers import call_tool

import crypto_advanced_indicators as advanced
import crypto_exchange_ccxt_ultra as exchange
import crypto_technical_analysis as technical
from indicators import find_divergence, swing_points, wilder_adx, wilder_rsi


def _frame(close, spread=1.0):
    close = np.asarray(close, dtype=float)
    return pd.DataFrame({
        "timestamp": pd.date_range("2026-01-01", periods=len(close), freq="1D"),
        "open": close, "high": close + spread, "low": close - spread,
        "close": close, "volume": np.full(len(close), 100.0),
    })


class TestWilderRSI:
    def test_matches_published_reference(self):
        # Widely published 14-period worked example.
        close = pd.Series([
            44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08,
            45.89, 46.03, 45.61, 46.28, 46.28, 46.00, 46.03, 46.41, 46.22, 45.64,
        ])
        rsi = wilder_rsi(close, 14)
        assert rsi.iloc[:14].isna().all()
        assert rsi.iloc[14:].tolist() == pytest.approx(
            [70.46, 66.25, 66.48, 69.35, 66.29, 57.91], abs=0.1)

    def test_edge_cases(self):
        assert wilder_rsi(pd.Series(range(1, 40)), 14).iloc[-1] == 100
        assert wilder_rsi(pd.Series([5.0] * 40), 14).iloc[-1] == 50
        assert wilder_rsi(pd.Series([1.0, 2.0]), 14).isna().all()


class TestWilderADX:
    def test_steady_uptrend(self):
        last = wilder_adx(_frame(np.arange(100, 200)), 14).iloc[-1]
        assert last["adx"] == pytest.approx(100)
        assert last["plus_di"] == pytest.approx(50)  # +DM 1 / TR 2
        assert last["minus_di"] == 0

    def test_equal_di_is_neutral(self):
        adx = pd.DataFrame({"adx": [35.0], "plus_di": [23.7], "minus_di": [23.8]})
        with patch.object(advanced, "_fetch_ohlcv", return_value=_frame(range(100, 200))), \
                patch.object(advanced, "wilder_adx", return_value=adx):
            assert call_tool(advanced.calculate_adx)["trend_direction"] == "NEUTRAL"

    def test_insufficient_data_is_an_error(self):
        with patch.object(advanced, "_fetch_ohlcv", return_value=_frame(range(100, 110))):
            assert call_tool(advanced.calculate_adx)["success"] is False


class TestMFI:
    def test_latest_candle_is_included(self):
        # 40 rising candles, then one falling: money flow must react at once.
        df = _frame(list(range(100, 140)) + [120])
        with patch.object(advanced, "_fetch_ohlcv", return_value=df):
            assert call_tool(advanced.calculate_mfi)["current_mfi"] < 100


class TestDivergence:
    @staticmethod
    def _run(swings, rsi_at, tail, kind="high"):
        """Swings at bars 10 and 20, followed by ``tail``."""
        base = 100.0
        prices = np.full(21, base)
        prices[10], prices[20] = swings
        prices = np.concatenate([prices, tail])
        rsi = pd.Series(np.full(len(prices), 50.0))
        rsi[10], rsi[20] = rsi_at
        return find_divergence(pd.DataFrame({kind: prices}), rsi, kind, 50, 3, 10)

    def test_bearish(self):
        found = self._run((110, 115), (70, 60), [100] * 4)
        assert found["previous_swing"]["price"] == 110
        assert found["latest_swing"] == {"price": 115, "rsi": 60, "bars_ago": 4}

    def test_bullish(self):
        assert self._run((90, 85), (30, 40), [100] * 4, "low")

    def test_needs_price_and_rsi_to_disagree(self):
        assert self._run((110, 115), (60, 70), [100] * 4) is None

    def test_lower_high_is_not_bearish(self):
        # Swings are compared in time order, not by size.
        assert self._run((115, 110), (60, 70), [100] * 4) is None

    def test_stale_or_exceeded_swing_ignored(self):
        assert self._run((110, 115), (70, 60), [100] * 11) is None
        assert self._run((110, 115), (70, 60), [100, 100, 100, 120]) is None

    def test_flat_top_counts_once(self):
        assert swing_points(pd.Series([1, 1, 1, 5, 5, 1, 1, 1, 1]), "high", 3) == [3]


class TestSupportResistance:
    @staticmethod
    def _levels(anchors):
        x = np.arange(len(anchors)) * 10
        close = np.interp(np.arange(x[-1] + 1), x, anchors)
        with patch.object(technical, "safe_fetch_ohlcv_data", return_value=_frame(close, 0.1)):
            return call_tool(technical.get_support_resistance)

    def test_levels_are_on_the_right_side_of_price(self):
        # Old lows near 200, then a crash: they are now resistance.
        r = self._levels([250, 200, 250, 200, 250, 100, 130, 100, 130, 115])
        assert r["support_levels"] and r["resistance_levels"]
        assert all(s["price"] < r["current_price"] for s in r["support_levels"])
        assert all(s["price"] > r["current_price"] for s in r["resistance_levels"])
        assert r["next_support"]["price"] == pytest.approx(99.9)
        assert r["next_resistance"]["price"] == pytest.approx(130.1)

    def test_near_single_swing_beats_distant_cluster(self):
        r = self._levels([150, 250, 200, 250, 100, 130, 115])
        assert [x["price"] for x in r["resistance_levels"]] == [250.1]
        assert r["next_resistance"] == {"price": 130.1, "strength": 1, "touches": 1}

    def test_falls_back_to_single_swing(self):
        r = self._levels([250, 100, 150, 130])
        assert r["support_levels"] == []
        assert r["next_support"] == {"price": 99.9, "strength": 1, "touches": 1}


class TestBitfinexTicker:
    PAIR = ["49451", "10.86", "49468", "7.29", "934", "0.0192379", "49484",
            "3617.35", "50667", "48413"]

    @staticmethod
    def _parse(row):
        market = {"id": "tBTCUST", "symbol": "BTC/USDT"}
        bitfinex = exchange.PatchedBitfinex()
        with patch.object(bitfinex, "safe_market", return_value=market), \
                patch.object(bitfinex, "safe_symbol", return_value="BTC/USDT"):
            return bitfinex.parse_ticker(row, market)

    @pytest.mark.parametrize("row", [
        PAIR,                                   # documented layout
        PAIR + ["1552298737974"],               # with the extra field
        ["tBTCUST"] + PAIR,                     # list row
        ["tBTCUST"] + PAIR + ["1552298737974"],
    ])
    def test_fields_line_up(self, row):
        t = self._parse(row)
        assert (t["bid"], t["ask"], t["last"]) == (49451, 49468, 49484)
        assert (t["high"], t["low"], t["baseVolume"]) == (50667, 48413, 3617.35)
        assert t["percentage"] == pytest.approx(1.92379)

    def test_server_uses_the_fix(self):
        assert isinstance(exchange.EXCHANGES["bitfinex"], exchange.PatchedBitfinex)

    @pytest.mark.parametrize("since,sort", [(None, -1), (1740000000000, None)])
    def test_candles_default_to_newest(self, since, sort):
        with patch.object(exchange.ccxt.bitfinex, "fetch_ohlcv", return_value=[]) as fetch:
            exchange.PatchedBitfinex().fetch_ohlcv("BTC/USDT", "1d", since, 5)
        assert fetch.call_args.args[-1].get("sort") == sort
