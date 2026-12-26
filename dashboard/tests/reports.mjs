import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import Database from "better-sqlite3";

test("V2 SQLite and legacy Markdown reports share one ordered archive", async (t) => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "v2-reports-"));
  const cwd = process.cwd();
  t.after(() => {
    process.chdir(cwd);
    fs.rmSync(root, { recursive: true });
  });
  fs.mkdirSync(path.join(root, "dashboard"));
  process.chdir(path.join(root, "dashboard"));
  process.env.CRYPTO_DB_DIR = root;
  const db = new Database(path.join(root, "learning.db"));
  db.exec(`CREATE TABLE decisions(run_id,book,decided_at,verdict,net_r,state,probability,ai_cost);
    INSERT INTO decisions VALUES ('2026-12-26-BTC-run3','spot','2026-12-26T13:00:00Z','REJECT',-1,'closed',0.25,NULL)`);
  db.close();
  for (const [slug, text] of [
    ["ZEC", "## Decision: REJECT"],
    ["BTC-run2", "| **FUTURES** | **WAIT** |"],
    ["BTC-run3", "new format"],
    ["ETH-run3", null],
  ]) {
    const folder = path.join(root, "data/reports", "2026-12-26-" + slug);
    fs.mkdirSync(folder, { recursive: true });
    if (!text) continue;
    const file = path.join(folder, "decision.md");
    fs.writeFileSync(file, text);
    fs.utimesSync(file, 1, 1);
  }
  const reports = await import("../src/lib/db.ts");
  assert.equal(reports.getLatestDecision().symbol, "BTC");
  assert.equal(reports.getLatestDecision().verdict, "REJECT");
  assert.equal(reports.getReportContent("2026-12-26-BTC-run2").verdict, "WAIT");
  assert.equal(reports.getReportContent("2026-12-26-ZEC").verdict, "REJECT");
  assert.equal(reports.getReportContent("2026-12-26-ETH-run3").verdict, null);
  assert.equal(reports.getDecisionMetrics()[0].brier, .0625);
  assert.equal(reports.getDecisionMetrics()[0].meanR, -1);
});
