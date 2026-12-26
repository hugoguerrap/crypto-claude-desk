"""Versioned paper execution assumptions. Monetary amounts are in USDT."""
from dataclasses import dataclass
from decimal import Decimal
from math import isfinite
import re

VERSION = "2.0"
SLIPPAGE_BPS = 2  # adverse per fill, only when simulating fills from reference prices


@dataclass(frozen=True)
class Policy:
    min_stop: float
    max_stop: float
    min_rr: int
    leverage: int
    positions: int
    allocation: float
    per_position: float
    fee_bps: int


POLICIES = {
    "spot": Policy(.08, .15, 3, 1, 5, .8, .25, 10),
    "futures": Policy(.02, .04, 2, 10, 3, .3, .10, 5),
}


def pair(symbol):
    base = symbol.upper().removesuffix(":USDT").removesuffix("/USDT")
    if not re.fullmatch("[A-Z0-9]{1,30}", base):
        raise ValueError("Expected a Binance base symbol or BASE/USDT")
    return base + "/USDT"


def positive(*values):
    if not all(isfinite(x) and x > 0 for x in values):
        raise ValueError("Expected positive finite prices, amount, leverage and tick size")


def direction(side):
    if side not in ("long", "short"):
        raise ValueError("Invalid direction")
    return 1 if side == "long" else -1


def check_levels(side, entry, stop, target, tick):
    positive(entry, stop, target, tick)
    if any(Decimal(str(p)) % Decimal(str(tick)) for p in (entry, stop, target)):
        raise ValueError("Price is off the market tick grid")
    d = direction(side)
    if d * (entry - stop) <= 0 or d * (target - entry) <= 0:
        raise ValueError("Invalid entry, stop and target ordering")


def net_result(side, entry, exit_price, notional, fee_bps, funding=0):
    """Actual fills already reflect slippage. Funding is positive when received."""
    positive(entry, exit_price, notional)
    gross = direction(side) * notional * (exit_price - entry) / entry
    fees = notional * (1 + exit_price / entry) * fee_bps / 10000
    net = gross - fees + funding
    if not all(isfinite(x) for x in (funding, gross, fees, net)):
        raise ValueError("Non-finite settlement")
    return net, fees


def fill(price, side, opening=False):
    return price * (1 + direction(side) * (1 if opening else -1) * SLIPPAGE_BPS / 10000)


def validate_open(conn, book, side, entry, stop, target, margin, leverage, tick):
    policy = POLICIES[book]
    check_levels(side, entry, stop, target, tick)
    positive(margin, leverage)
    if book == "spot" and side != "long":
        raise ValueError("Cash spot requires long")
    if not 1 <= leverage <= policy.leverage:
        raise ValueError("Invalid leverage for book")
    distance = abs(entry - stop) / entry
    if not policy.min_stop - 1e-12 <= distance <= policy.max_stop + 1e-12:
        raise ValueError("SL outside book limits")
    risk, reward = expected_payoffs(side, entry, stop, target, margin * leverage, policy.fee_bps)
    if reward < policy.min_rr * risk:
        raise ValueError("Insufficient net reward/risk after fees and exit slippage")
    available = conn.execute(f"SELECT {book}_balance FROM portfolio_state WHERE id=1").fetchone()[0]
    count, allocated, at_risk = conn.execute(
        """SELECT COUNT(*), COALESCE(SUM(usd_amount),0),
           COALESCE(SUM(COALESCE(initial_risk,usd_amount)),0)
           FROM trades WHERE portfolio_type=? AND status='open'""", (book,)
    ).fetchone()
    equity = allocated + available
    if count >= policy.positions or margin > available or margin > equity * policy.per_position:
        raise ValueError("Book slots, available balance or per-position limit exceeded")
    if allocated + margin > equity * policy.allocation or at_risk + risk > .05 * equity:
        raise ValueError("Allocation or combined 5% stop risk exceeded")
    return risk


def expected_payoffs(side, entry, stop, target, notional, fee):
    loss = -net_result(side, entry, fill(stop, side), notional, fee)[0]
    gain = net_result(side, entry, fill(target, side), notional, fee)[0]
    return loss, gain


def barrier(side, stop, target, o, h, low):
    """Stop first on ambiguous bars. Gaps use open, targets never improve."""
    long = direction(side) == 1
    if (o <= stop if long else o >= stop):
        return o, "gap_stop"
    if (o >= target if long else o <= target):
        return target, "target"
    stopped = low <= stop if long else h >= stop
    reached = h >= target if long else low <= target
    if stopped:
        return stop, "ambiguous_stop_first" if reached else "stop"
    if reached:
        return target, "target"
    return None
