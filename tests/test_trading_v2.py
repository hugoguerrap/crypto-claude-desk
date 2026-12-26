"""Offline regression tests for the V2 paper ledger and replay."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import Mock

import numpy as np
import pandas as pd
import pytest

import closed_bars
import crypto_technical_analysis as ta
import paper_engine as engine
import paper_replay
import research
from helpers import call_tool


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    import crypto_learning_db as db
    monkeypatch.setattr(db, "DB_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db, "_now_iso", lambda: "2026-01-01T00:00:15+00:00")
    return db


def ticket(db, **changes):
    data = dict(trade_id="a", symbol="BTC/USDT", side="long", portfolio_type="futures",
                entry_price=100, usd_amount=1000, leverage=3, stop_loss=97,
                take_profit=108, tick_size=.01)
    return call_tool(db.record_trade, **{**data, **changes})


@pytest.mark.parametrize("changes", [
    {"usd_amount": 11000}, {"usd_amount": -10}, {"entry_price": 0}, {"leverage": 20},
    {"stop_loss": 0}, {"stop_loss": 103}, {"take_profit": 106}, {"take_profit": 99},
    {"entry_price": 100.001}, {"entry_price": float("nan")}, {"take_profit": float("inf")},
    {"tick_size": 0}, {"leverage": 5, "portfolio_type": "spot", "stop_loss": 90, "take_profit": 135},
    {"portfolio_type": "spot", "side": "short", "leverage": 1, "stop_loss": 110, "take_profit": 65},
])
def test_risk_rejections_are_atomic(ledger, changes):
    assert ticket(ledger, **changes)["status"] == "error"
    state = ledger._get_portfolio_state()
    assert state["portfolio"]["futures_balance"] == state["portfolio"]["spot_balance"] == 10000
    assert state["open_trades_count"] == 0
    assert not call_tool(ledger.decision_stats)["groups"]


def test_risk_budget_and_no_widening(ledger):
    assert ticket(ledger, leverage=10)["status"] == "success"
    assert ticket(ledger, trade_id="b", leverage=10)["status"] == "error"
    assert ledger._update_trade("a", stop_loss=96)["status"] == "error"
    assert ledger._update_trade("a", take_profit=101)["status"] == "error"
    assert ledger._update_trade("a", stop_loss=98)["status"] == "success"


def test_concurrent_settlement_once(ledger):
    assert ticket(ledger)["status"] == "success"
    gate = Barrier(2, timeout=5)

    def close(_):
        gate.wait()
        return ledger._close_trade("a", 110, funding_usd=-1)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(close, range(2)))
    assert sorted(r["status"] for r in results) == ["error", "success"]
    state = ledger._get_portfolio_state()["portfolio"]
    assert state["wins"] == 1
    assert state["futures_balance"] == pytest.approx(10000 + 300 - 3.15 - 1)


def test_net_zero_is_flat(ledger):
    ticket(ledger)
    answer = ledger._close_trade("a", 100, funding_usd=3)
    assert answer["result"] == "breakeven"
    state = ledger._get_portfolio_state()["portfolio"]
    assert state["wins"] == state["losses"] == 0


def test_atomic_run_and_book(ledger):
    call_tool(ledger.record_decision, "r", "BTC", "futures", "WAIT", "test")
    assert ticket(ledger, run_id="r")["status"] == "error"
    assert ledger._get_portfolio_state()["open_trades_count"] == 0
    assert call_tool(ledger.record_decision, "r", "BTC", "spot", "REJECT", "test")["status"] == "success"


def replay(db, monkeypatch, candles, funding=None):
    def get(symbol, book, start, end):
        return ([[start+i*60000, *bar] for i, bar in enumerate(candles)], funding or {})
    monkeypatch.setattr(paper_replay, "fetch_window", get)
    monkeypatch.setattr(db, "_now_iso", lambda: "2026-01-01T00:03:00+00:00")
    return call_tool(db.replay_monitor)


def test_replay_recovers_intra_interval_stop_and_funding(ledger, monkeypatch):
    ticket(ledger)
    ms = paper_replay.timestamp_ms("2026-01-01T00:01:00Z")
    result = replay(ledger, monkeypatch, [[100,102,96,101], [101,102,100,101]], {ms: .01})
    item = result["items"][0]
    assert item["reason"] == "stop"
    assert item["funding_usd"] == pytest.approx(-.30)
    assert item["exit_price"] == pytest.approx(97*.9998)
    assert not call_tool(ledger.replay_monitor)["items"]
    assert call_tool(ledger.decision_stats)["groups"][0]["evaluated"] == 1


def test_incomplete_history_preserves_cursor(ledger, monkeypatch):
    ticket(ledger)
    before = ledger._get_portfolio_state()
    result = replay(ledger, monkeypatch, [[100,102,99,101]])
    assert result["status"] == "partial"
    assert ledger._get_portfolio_state() == before


@pytest.mark.parametrize("side,o,high,low,reason,price", [
    ("long", 100, 110, 90, "ambiguous_stop_first", 97),
    ("short", 100, 110, 90, "ambiguous_stop_first", 103),
    ("long", 95, 101, 94, "gap_stop", 95),
    ("short", 105, 106, 94, "gap_stop", 105),
])
def test_barrier(side, o, high, low, reason, price):
    levels = (97,108) if side == "long" else (103,92)
    assert engine.barrier(side, *levels, o, high, low) == (price, reason)


@pytest.mark.parametrize("bars,state", [
    ([[105,107,101,106], [106,107,104,105]], "expired"),
    ([[101,109,99,101], [101,110,100,109]], "target"),
    ([[101,109,99,101], [101,102,100,101]], "timeout"),
    ([[101,102,96,101]], "stop"),
])
def test_shadow_is_separate(ledger, monkeypatch, bars, state):
    result = call_tool(ledger.record_decision, "r", "BTC", "futures", "REJECT", "test",
                       side="long", entry=100, stop=97, target=108, tick_size=.01,
                       minutes=2, probability=.8)
    assert result["status"] == "success"
    item = replay(ledger, monkeypatch, bars)["items"][0]
    assert item.get("reason", item.get("state")) == state
    assert ledger._get_portfolio_state()["portfolio"]["futures_balance"] == 10000
    stats = call_tool(ledger.decision_stats)["groups"][0]
    if state == "expired":
        assert stats["mean_net_r"] is None and stats["unfilled"] == 1
    else:
        assert stats["evaluated"] == 1
        assert stats["brier"] == pytest.approx(.64 if state == "stop" else .04)


def test_closed_candles_and_cache(monkeypatch):
    now = 1700000000
    monkeypatch.setattr(closed_bars.time, "time", lambda: now)
    venue = Mock(id="mock")
    start = now//60 * 60000
    venue.fetch_ohlcv.return_value = [[start-i*60000,1,2,.8,1.5,8] for i in [2,1,0]]
    frame = closed_bars.closed_frame(venue, "BTC/USDT", "1m", 2)
    assert len(frame) == 2
    assert frame.timestamp.iloc[-1] == pd.Timestamp(start-60000, unit="ms")
    frame.iloc[0, 1] = 200
    assert closed_bars.closed_frame(venue, "BTC/USDT", "1m", 2).open.iloc[0] == 1
    venue.fetch_ohlcv.assert_called_once()
    venue.fetch_ohlcv.return_value[0][0] -= 60000
    with pytest.raises(ValueError, match="Missing"):
        closed_bars.closed_frame(venue, "ETH/USDT", "1m", 2)


def test_subcent_signals(monkeypatch):
    close = np.linspace(.01, .00742, 150)
    frame = pd.DataFrame(dict(close=close, open=close, high=close+.00001, low=close-.00001, volume=1))
    monkeypatch.setattr(ta, "safe_fetch_ohlcv_data", lambda *a: frame)
    levels = call_tool(ta.generate_trading_signals, "HOME", "rsi")["entry_recommendations"]
    assert levels["stop_loss"] < levels["entry_price"] == .00742 < levels["take_profit"]
    bands = call_tool(ta.calculate_bollinger_bands, "HOME")
    assert bands["lower_band"] < bands["middle_band"] < bands["upper_band"]


def test_short_next_open_costs():
    df = pd.DataFrame(dict(open=[100,101,100], high=[101,102,101], low=[98,100,99], close=[99,101,100]))
    _, trades, _ = research.simulate(df, [0,-1,0], 0, 3, 10000, "futures", 1)
    assert trades[0]["entry_price"] == pytest.approx(101*.9998)
    assert trades[0]["fees"] > 0 and trades[0]["funding"] > 0
    assert trades[0]["side"] == "short"


def test_walk_forward_training_does_not_see_future(monkeypatch):
    prices = np.linspace(90, 120, 240)
    frame = pd.DataFrame(dict(timestamp=pd.date_range("2024-01-01", periods=240),
                              close=prices,open=prices,high=prices+1,low=prices-1))
    monkeypatch.setattr(ta, "safe_fetch_ohlcv_data", lambda *a: frame)
    def evaluate():
        return call_tool(ta.backtest_strategy, "BTC", period="1m", walk_forward=True)["folds"][0]
    before = evaluate()
    frame.loc[210:, ["open","high","low","close"]] *= 2
    assert before["train_returns"] == evaluate()["train_returns"]
    assert call_tool(ta.backtest_strategy, "BTC", period="1m")["evaluated_bars"] == 30


def test_paginated_replay_and_query_by_id(ledger, monkeypatch):
    ticket(ledger)
    trade = call_tool(ledger.query_trades, trade_id="a")["trades"][0]
    start = trade["cursor_ms"]
    monkeypatch.setattr(ledger, "_now_iso", lambda: paper_replay.iso_time(start + 1001*60000))
    assert ledger._close_trade("a", 101)["status"] == "error"
    assert ledger._update_trade("a", stop_loss=98)["status"] == "error"

    def get(symbol, book, begin, end):
        bars = [[ms, 100, 102, 99, 101] for ms in range(begin,end,60000)]
        if begin > start:
            bars[-1][2] = 109
        return bars, {begin: .001}

    monkeypatch.setattr(paper_replay, "fetch_window", get)
    assert call_tool(ledger.replay_monitor)["more"] is True
    page = call_tool(ledger.replay_monitor)
    assert not page["more"]
    assert page["items"][0]["funding_usd"] == pytest.approx(-.06)
    assert call_tool(ledger.decision_stats, run_id="a")["decisions"][0]["outcome"] == "target"


def test_live_portfolio_cannot_be_overwritten_by_legacy_import(ledger):
    ticket(ledger)
    before = ledger._get_portfolio_state()
    assert ledger._migrate_from_json()["status"] == "error"
    assert ledger._get_portfolio_state() == before


def test_agent_score_excludes_unvalidated(ledger):
    ticket(ledger)
    for key in ("1","2"):
        ledger._record_prediction(key, "a", "BTC/USDT", "analyst", "price", "up", confidence=.9)
    ledger._validate_prediction("1", "up", True)
    agents = call_tool(ledger.decision_stats, symbol="BTC")["agents"]
    assert len(agents) == 1 and agents[0]["samples"] == 1
    assert agents[0]["brier"] == pytest.approx(.01)


def test_concurrent_slot_and_balance_check(ledger):
    ticket(ledger, trade_id="one")
    ticket(ledger, trade_id="two")
    gate = Barrier(2, timeout=5)

    def attempt(name):
        gate.wait()
        return ticket(ledger, trade_id=name)["status"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, ["three","four"])) == ["error","success"]
    assert ledger._get_portfolio_state()["portfolio"]["futures_balance"] == 7000
