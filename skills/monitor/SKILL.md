---
name: monitor
description: Autonomous monitoring loop. Checks open trades against SL/TP levels, closes trades that hit targets, evaluates expired predictions, and generates periodic summaries. Run via cron for full autonomy. Usage: /monitor
user-invocable: true
---

# Monitor - Autonomous Learning Loop

Closes the autonomous loop: check trades, close hits, evaluate predictions, generate summaries.

**All agents use `subagent_type: general-purpose`** with explicit `model` to ensure MCP tool access. Include "Do NOT use the Edit tool" in every prompt.

## Workflow

### Step 1. Replay completed minutes
Have portfolio-manager call replay_monitor() from crypto-learning-db. Collect all
items across pages while more=true. It automatically books protective exits and
funding. Report partial results and errors. Leave affected positions unchanged,
including legacy rows without a cursor. Never substitute the latest price.
Separate shadow research outcomes from paper closures. Never promote a shadow
fill to a paper order. Summarize decision_stats() by book.

### Step 2. Review open positions
After successful catch-up, check current Binance quotes for the correct book.
For profitable positions, have risk-specialist review trailing stops. Use
update_trade only with a verified current price, a protective tick-aligned level
on the safe side of the price and an explanation. Never widen or move a breached stop.

### Step 3: Post-Mortem for Closed Trades
For each non-shadow trade closed in Step 1, delegate using Task with `subagent_type: general-purpose`, `model: opus`:

"You are the learning-agent. Read agents/learning-agent.md for your analysis framework.
Trade {trade_id} was just closed ({result}, PnL: {pnl}). Do a full post-mortem:
1. Call query_predictions(trade_id='{trade_id}') from crypto-learning-db to find all predictions
2. For each pending prediction, evaluate: read the original, compare to what happened, write a detailed NL evaluation
3. Call validate_prediction() with your evaluation for each one
4. Call upsert_pattern() if you identify a named pattern
5. Write a post-mortem report to data/reports/
Do NOT use the Edit tool."

### Step 4: Evaluate Expired Predictions
Delegate using Task with `subagent_type: general-purpose`, `model: opus`:

"You are the learning-agent. Call find_expired_predictions() from crypto-learning-db. Fetch historical data for each prediction horizon.
For each expired prediction:
1. Read the original prediction text
2. Compare with data at the deadline or over the stated window for path-dependent predictions. Leave pending if evidence is missing.
3. Write a natural language evaluation explaining how close it was and why
4. Call validate_prediction() with your evaluation
Do NOT use the Edit tool."

### Step 5: Monthly Summary (conditional)
Check if today is the last day of the month (or within 2 days of month end).
If yes, delegate using Task with `subagent_type: general-purpose`, `model: opus`:

"You are the learning-agent. Generate a monthly summary.
Call generate_summary(summary_type='monthly') from crypto-learning-db.
Also check if it's end of quarter — if so, call generate_summary(summary_type='quarterly') too.
Do NOT use the Edit tool."

### Step 6: Report
Present a summary of what happened:
```
## Monitor Report

**Open Trades:** X active
**Trades Closed This Run:** X (list with PnL)
**Predictions Evaluated:** X expired validated
**Summary Generated:** Yes/No

### Next Actions
- [Any trades approaching SL/TP levels]
- [Any concerning patterns noticed]
```
