"""Binance public market data and deterministic closed-minute replay."""
from datetime import datetime, timezone
from math import isfinite

import requests
import paper_engine as engine

MINUTE = 60000


def timestamp_ms(iso):
    dt = datetime.fromisoformat(iso)
    if dt.tzinfo is None:
        raise ValueError("Expected timestamp with UTC offset")
    return int(dt.timestamp() * 1000)


def next_minute(iso):
    return (timestamp_ms(iso) // MINUTE + 1) * MINUTE


def iso_time(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat()


def fetch_window(symbol, book, start, end):
    """One [start, end) window of at most 1000 minutes."""
    spot = book == "spot"
    root = "https://api.binance.com/api/v3" if spot else "https://fapi.binance.com/fapi/v1"
    params = dict(symbol=engine.pair(symbol).replace("/", ""), startTime=start,
                  endTime=end - 1, limit=1000)

    def read(path, **extra):
        response = requests.get(root + path, params={**params, **extra}, timeout=12)
        response.raise_for_status()
        return response.json()

    bars = read("/klines", interval="1m")
    funding = {}  # cost of one long base unit, negative when longs receive
    if not spot:
        for item in read("/fundingRate"):
            minute = int(item["fundingTime"]) // MINUTE * MINUTE
            mark = float(item["markPrice"])
            engine.positive(mark)
            cost = float(item["fundingRate"]) * mark
            if not isfinite(cost) or minute in funding or not start <= minute < end:
                raise ValueError("Invalid funding settlement")
            funding[minute] = cost
    return bars, funding


def replay(row, bars, funding, end, shadow):
    """Mutate a private snapshot. Only a successfully replayed prefix can be committed."""
    side = row["side"]
    d = engine.direction(side)
    if shadow:
        entry, stop, target = row["entry"], row["stop"], row["target"]
        notional = 1.0  # unit notional, no paper capital
        fee = engine.POLICIES[row["book"]].fee_bps
    else:
        entry, stop, target = row["entry_price"], row["stop_loss"], row["take_profit"]
        notional = row["usd_amount"] * row["leverage"]
        fee = row["fee_bps"]
    accrued = row["funding" if shadow else "funding_usd"]
    outcome = None
    for bar in bars:
        ms = int(bar[0])
        if ms != row["cursor_ms"] or ms >= end:
            raise ValueError("Gap, duplicate or out-of-window candle")
        o, h, low, c = map(float, bar[1:5])
        engine.positive(o, h, low, c)
        if not low <= min(o, c) <= max(o, c) <= h:
            raise ValueError("Invalid candle")
        row["cursor_ms"] += MINUTE
        just_filled = False
        if shadow and row["filled_ms"] is None:
            # A resting limit only fills if touched. Never infer a fill from a close.
            touched = low <= entry if d == 1 else h >= entry
            if not touched:
                continue
            row.update(filled_ms=ms, state="filled")
            just_filled = True
        if not just_filled:
            accrued -= d * funding.get(ms, 0) * notional / entry
        hit = engine.barrier(side, stop, target, entry if just_filled else o, h, low)
        if just_filled and d * (o - stop) <= 0:
            hit = o, "gap_stop"
        # The high (low for short) may predate a limit fill. Only trust a target
        # on the fill bar if the open filled the order or the close proves it.
        if just_filled and hit and hit[1] == "target" and d*(o-entry) > 0 and d*(c-target) < 0:
            hit = None
        if not hit and shadow and row["cursor_ms"] == row["expires_ms"]:
            hit = c, "timeout"
        if hit:
            price, reason = hit
            exit_price = engine.fill(price, side)
            outcome = dict(exit_price=exit_price, reason=reason, exit_ms=row["cursor_ms"])
            if shadow:
                net = engine.net_result(side, entry, exit_price, 1, fee, accrued)[0]
                risk = engine.expected_payoffs(side, entry, stop, target, 1, fee)[0]
                row.update(state="closed", net_r=net / risk, exit_price=exit_price,
                           outcome=reason, exit_ms=row["cursor_ms"])
            break
    if not outcome and row["cursor_ms"] != end:
        raise ValueError("Incomplete candle history")
    row["funding" if shadow else "funding_usd"] = accrued
    if shadow and not outcome and end == row["expires_ms"]:
        row.update(state="expired", outcome="unfilled")
    return outcome
