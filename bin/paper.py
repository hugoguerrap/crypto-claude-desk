"""Local V2 paper tools. Screen and backtest need no database or model."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-servers"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    screen = commands.add_parser("screen", help="Screen closed Binance candles")
    screen.add_argument("symbols", nargs="+")
    screen.add_argument("--book", choices=["spot", "futures", "both"], default="both")
    test = commands.add_parser("backtest", help="Run a daily research baseline")
    test.add_argument("symbol")
    test.add_argument("--book", choices=["spot", "futures"], default="spot")
    test.add_argument("--period", choices=["1m", "3m", "6m", "1y"], default="3m")
    test.add_argument("--strategy", choices=["rsi_oversold", "ma_crossover", "macd_crossover"],
                      default="rsi_oversold")
    test.add_argument("--walk-forward", action="store_true")
    test.add_argument("--daily-funding-bps", type=float, default=0)
    commands.add_parser("stats", help="Summarize V2 decisions from the selected SQLite ledger")
    commands.add_parser("monitor", help="Replay paper and shadow positions, writing settlements to SQLite")
    args = parser.parse_args()
    if args.command in ("screen", "backtest"):
        import crypto_technical_analysis as ta
        if args.command == "screen":
            books = ["spot", "futures"] if args.book == "both" else [args.book]
            rows = [{"symbol": symbol, "book": book, **ta.screen_market.fn(symbol, book)}
                    for symbol in args.symbols for book in books]
            print(json.dumps(rows, indent=2, allow_nan=False))
            return int(any("error" in r for r in rows))
        result = ta.backtest_strategy.fn(args.symbol, args.strategy, args.period, book=args.book,
                                         daily_funding_bps=args.daily_funding_bps,
                                         walk_forward=args.walk_forward)
    else:
        import crypto_learning_db as db
        if args.command == "monitor":
            while True:
                result = db.replay_monitor.fn()
                if result["status"] != "success" or not result["more"]:
                    break
                print(json.dumps(result, allow_nan=False))
        else:
            result = db.decision_stats.fn()
    print(json.dumps(result, indent=2, allow_nan=False))
    return int("error" in result or result.get("status") == "partial")


if __name__ == "__main__":
    sys.exit(main())
