"""Causal, daily, single-position baselines for strategy comparison."""
import math

from indicators import wilder_rsi
from paper_engine import POLICIES, direction, fill, net_result, positive, barrier

STRATEGIES = ("rsi_oversold", "macd_crossover", "ma_crossover")


def signals(close):
    rsi = wilder_rsi(close, 14)
    macd = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    series = {"macd_crossover": macd - macd.ewm(span=9, adjust=False).mean(),
              "ma_crossover": close.rolling(20).mean() - close.rolling(50).mean()}
    result = {"rsi_oversold": (rsi < 30).astype(int) - (rsi > 70).astype(int)}
    for name, diff in series.items():
        up = (diff.shift(1) <= 0) & (diff > 0)
        down = (diff.shift(1) >= 0) & (diff < 0)
        result[name] = up.astype(int) - down.astype(int)
    # A signal observed at close t is first actionable at open t+1.
    return {k: v.shift(1, fill_value=0).tolist() for k, v in result.items()}


def simulate(df, votes, start, end, capital, book, daily_funding_bps):
    policy = POLICIES[book]
    fraction, stop_dist, target_dist = (.20, .10, .35) if book == "spot" else (.10, .03, .08)
    side = None
    peak = capital
    drawdown = 0
    trades = []
    for i in range(start, end):
        b = df.iloc[i]
        signal = votes[i]
        hit = None
        if side:
            funding -= direction(side) * size * daily_funding_bps / 10000
            hit = barrier(side, stop, target, b.open, b.open, b.open)
            if not hit and signal == -direction(side):
                hit = b.open, "reverse"
        elif signal == 1 or (book == "futures" and signal == -1):
            side = "long" if signal > 0 else "short"
            entry = fill(b.open, side, opening=True)
            size = capital * fraction
            stop = entry * (1 - signal * stop_dist)
            target = entry * (1 + signal * target_dist)
            funding = 0
            opened = i
        equity = capital
        if side:
            hit = hit or barrier(side, stop, target, b.open, b.high, b.low)
            if not hit and i == end - 1:
                hit = b.close, "window_end"
            price = fill(hit[0] if hit else b.close, side)
            net, fees = net_result(side, entry, price, size, policy.fee_bps, funding)
            equity += net
            if hit:
                trades.append(dict(side=side, entry_bar=opened, exit_bar=i, entry_price=entry,
                                   exit_price=price, reason=hit[1], profit_loss=net, fees=fees,
                                   funding=funding, return_pct=100*net/size))
                capital = equity
                side = None
        peak = max(peak, equity)
        drawdown = max(drawdown, 100 * (peak - equity) / peak)
        if equity <= 0:
            raise ValueError("Insolvent simulation")
    return capital, trades, drawdown


def evaluate(df, strategy, days, initial, book, funding, walk_forward=False):
    positive(initial)
    if book not in POLICIES or not math.isfinite(funding) or (book == "spot" and funding):
        raise ValueError("Use spot with zero funding or futures with signed daily funding bps")
    if strategy not in STRATEGIES or len(df) < 51:
        raise ValueError("Unknown strategy or insufficient history")
    start = max(50, len(df)-days)
    votes = signals(df.close)
    if walk_forward:
        if len(df) < days + 140:
            raise ValueError("Need 50 warmup + 90 training bars before evaluation")
        capital, trades, folds = initial, [], []
        for i in range(start, len(df), 30):
            end = min(i+30, len(df))
            scores = {s: simulate(df, votes[s], i-90, i, initial, book, funding)[0] / initial - 1
                      for s in STRATEGIES}
            best = max(scores, key=scores.get)
            before = capital
            if scores[best] > 0:
                capital, taken, _ = simulate(df, votes[best], i, end, capital, book, funding)
                trades.extend(taken)
            else:
                best = "cash"
            folds.append(dict(test_start=str(df.timestamp.iloc[i]), bars=end-i,
                              strategy=best, train_returns=scores, test_return=capital/before-1))
        return dict(folds=folds, total_return_pct=(capital/initial-1)*100, total_trades=len(trades))
    final, trades, dd = simulate(df, votes[strategy], start, len(df), initial, book, funding)
    returns = [t["return_pct"] for t in trades]
    wins = [r for r in returns if r > 0]
    losses = [r for r in returns if r < 0]
    total = (final/initial - 1)*100
    hold = net_result("long", fill(df.open.iloc[start], "long", True),
                      fill(df.close.iloc[-1], "long"), 1, POLICIES[book].fee_bps,
                      -funding * (len(df)-start-1)/10000)[0]*100
    return dict(initial_capital=initial, final_value=final, total_return_pct=total,
                buy_hold_return_pct=hold, outperformance_pct=total-hold,
                total_trades=len(trades), winning_trades=len(wins), losing_trades=len(losses),
                win_rate_pct=100*len(wins)/len(trades) if trades else None,
                average_win_pct=sum(wins)/len(wins) if wins else None,
                average_loss_pct=sum(losses)/len(losses) if losses else None,
                max_drawdown_pct=dd, trades_sample=trades[:5], evaluated_bars=len(df)-start)
