"""Regression tests: open interest units, funding labels, market impact."""

import sys
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "mcp-servers"))
from helpers import call_tool

import crypto_exchange_ccxt_ultra as exchange
import crypto_futures_data as futures
import crypto_market_microstructure as micro


def _futures(rate=0.0001, interval="8h", amount=100.0, value=None, contract_size=1.0):
    ex = MagicMock()
    ex.fetch_funding_rate.return_value = {
        "fundingRate": rate, "fundingTimestamp": 1798243200000, "interval": interval}
    ex.fetch_funding_interval.side_effect = Exception("not supported")
    ex.fetch_open_interest.return_value = {
        "openInterestAmount": amount, "openInterestValue": value, "timestamp": 1}
    ex.fetch_ticker.return_value = {"last": 50000.0}
    ex.market.return_value = {"contractSize": contract_size}
    return ex


def _call(tool, ex, *args):
    with patch.object(futures, "_get_exchange", side_effect=ex if callable(ex) and not
                      isinstance(ex, MagicMock) else lambda name: ex):
        return call_tool(tool, *args)


class TestOpenInterest:
    def test_amount_is_coins_not_usd(self):
        r = _call(futures.get_open_interest, _futures(amount=115_000.0))
        assert r["open_interest_base"] == 115_000
        assert r["open_interest_usd"] == 115_000 * 50_000
        assert r["base_currency"] == "BTC"
        assert "Low" not in r["interpretation"]

    def test_contract_size_and_reported_usd(self):
        ex = _futures(amount=3_500_000.0, value=1.7e9, contract_size=0.01)
        r = _call(futures.get_open_interest, ex, "BTC", "okx")
        assert r["open_interest_contracts"] == 3_500_000
        assert r["open_interest_base"] == pytest.approx(35_000)
        assert r["open_interest_usd"] == 1.7e9


class TestFunding:
    @pytest.mark.parametrize("rate,label", [
        (0.0001, "NEUTRAL"),           # normal baseline, 10.95% a year
        (0.0, "NEUTRAL"),
        (0.0002, "BULLISH"),
        (0.0005, "BULLISH_EXTREME"),
        (-0.0001, "BEARISH"),
        (-0.0005, "BEARISH_EXTREME"),
    ])
    def test_labels(self, rate, label):
        assert _call(futures.get_funding_rate, _futures(rate))["market_bias"] == label

    def test_interval_is_used(self):
        r = _call(futures.get_funding_rate, _futures(0.0001, "4h"))
        assert r["annual_rate_percentage"] == 21.9
        assert r["funding_interval_assumed"] is False

    def test_unknown_interval_is_flagged(self):
        r = _call(futures.get_funding_rate, _futures(0.0001, None))
        assert r["funding_interval_hours"] == 8
        assert r["funding_interval_assumed"] is True

    def test_next_funding_time_is_utc(self):
        r = _call(futures.get_funding_rate, _futures())
        assert r["next_funding_time"] == "2026-12-26T00:00:00+00:00"

    def test_history_uses_payment_spacing(self):
        ex = _futures()
        ex.fetch_funding_rate_history.return_value = [
            {"fundingRate": 0.0001, "timestamp": i * 4 * 3_600_000} for i in range(6)]
        r = _call(futures.get_funding_rate_history, ex)
        assert (r["funding_interval_hours"], r["annual_rate_avg"]) == (4, 21.9)

    def test_comparison_accounts_for_interval(self):
        # Same annual cost, different schedules: not an arbitrage.
        by_name = {"binance": _futures(0.0004, "8h"), "bybit": _futures(0.0002, "4h")}
        r = _call(futures.compare_funding_rates, lambda n: by_name[n], "BTC", list(by_name))
        assert r["spread_annual_percentage"] == 0
        assert r["arbitrage_opportunity"] is False


class TestMarketImpact:
    @staticmethod
    def _run(tool, bids, asks, usd):
        ex = MagicMock()
        ex.fetch_order_book.return_value = {"bids": bids, "asks": asks}
        with patch.object(micro, "_get_exchange", return_value=ex):
            return call_tool(tool, "BTC", "binance", usd)

    def test_zero_impact_is_minimal(self):
        r = self._run(micro.calculate_market_impact, [[99.99, 1e4]], [[100.0, 1e4]], 1000)
        assert r["impact_classification"] == "MINIMAL"
        assert r["buy_order_impact"]["price_impact_percentage"] == 0
        assert r["sell_order_impact"]["price_impact_percentage"] == 0

    def test_worse_side_decides(self):
        r = self._run(micro.calculate_market_impact, [[99, 1], [90, 1e4]], [[100, 1e4]], 1000)
        assert r["impact_classification"] == "VERY_HIGH"

    def test_order_larger_than_book(self):
        r = self._run(micro.calculate_market_impact, [[99, 1]], [[100, 1]], 1000)
        assert r["impact_classification"] == "INSUFFICIENT_LIQUIDITY"
        assert r["buy_order_impact"]["price_impact_percentage"] is None

    def test_zero_slippage_is_reported(self):
        r = self._run(micro.calculate_spread_metrics, [[99.99, 1e4]], [[100.0, 1e4]], 1000)
        assert r["slippage_estimate"]["buy_slippage_percentage"] == 0
        assert r["slippage_estimate"]["sell_slippage_percentage"] == 0


class TestSingleCountedOpenInterest:
    def test_bybit_uses_single_figure(self):
        ex = _futures(amount=70_000.0)
        ex.fetch_open_interest.return_value["info"] = {"singleOpenInterest": "35000"}
        r = _call(futures.get_open_interest, ex, "BTC", "bybit")
        assert r["open_interest_base"] == 35_000
        assert r["open_interest_usd"] == 35_000 * 50_000


class TestLiquidationLevels:
    def test_maintenance_margin_brings_liquidation_closer(self):
        # Bybit's worked example: 70,000 entry, 10x, 0.5% -> 63,350.
        r = _call(futures.calculate_liquidation_levels, _futures(), "BTC", "binance", 70_000.0)
        assert r["liquidation_levels"]["longs"]["10x"] == 63_350
        assert r["liquidation_levels"]["shorts"]["10x"] == 76_650


class TestOrderBookSizes:
    @pytest.mark.parametrize("name,limit,requested", [
        ("kucoin", 10, 20), ("kucoin", 50, 100), ("kucoin", 500, 100),
        ("bitfinex", 10, 25), ("binance", 10, 10),
    ])
    def test_request_is_accepted_and_trimmed(self, name, limit, requested):
        ex = MagicMock(id=name)
        ex.fetch_order_book.side_effect = lambda s, n: {"bids": [[1, 1]] * n, "asks": [[2, 1]] * n}
        book = exchange.fetch_orderbook(ex, "BTC/USDT", limit)
        assert ex.fetch_order_book.call_args.args[1] == requested
        assert len(book["bids"]) == min(limit, requested)


class TestCandles:
    @staticmethod
    def _run(**kwargs):
        now = time.time() * 1000
        rows = [[now - h * 3_600_000, 1, 1, 1, 100 - h, 1] for h in range(99, -1, -1)]
        ex = MagicMock()
        ex.fetch_ohlcv.side_effect = lambda s, tf, since, limit: rows[-limit:]
        with patch.dict(exchange.EXCHANGES, {"binance": ex}):
            return call_tool(exchange.fetch_ohlcv_data, "1h", **kwargs)

    def test_default_is_not_limited_to_24h(self):
        assert self._run()["summary"]["total_candles"] == 100

    def test_cutoff_and_newest_candles(self):
        assert self._run(since_hours_ago=10)["summary"]["total_candles"] == 10
        # The window holds more than the limit: keep the newest.
        r = self._run(since_hours_ago=90, limit=5)
        assert r["summary"]["total_candles"] == 5
        assert r["summary"]["current_price"] == 100
