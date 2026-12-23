import assert from "node:assert/strict";
import test from "node:test";
import { budgetFailures, selectProcessTree } from "./desktop_qa_metrics.mjs";

test("memory includes all descendants regardless of ordering, excludes other apps", () => {
  const rows = [{ pid: 4, ppid: 3, rssBytes: 40 }, { pid: 2, ppid: 1, rssBytes: 20 },
    { pid: 9, ppid: 8, rssBytes: 900 }, { pid: 3, ppid: 2, rssBytes: 30 }];
  assert.deepEqual(selectProcessTree(rows, 2).map((row) => row.pid).sort(), [2, 3, 4]);
});
test("memory fails closed if the app exited or a counter is invalid", () => {
  assert.throws(() => selectProcessTree([], 3), /absent/u);
  assert.throws(() => selectProcessTree([{ pid: 3, ppid: 0, rssBytes: NaN }], 3), /RSS/u);
  assert.throws(() => selectProcessTree([], "3"), /process id/u);
});
test("fixed budgets reject missing or excessive metrics; equality is allowed", () => {
  assert.deepEqual(budgetFailures({ startup: 30 }, { startup: 30 }), []);
  assert.deepEqual(budgetFailures({ retries: 0 }, { retries: 0 }), []);
  assert.match(budgetFailures({ retries: 1 }, { retries: 0 })[0], /exceeds/u);
  assert.match(budgetFailures({ startup: 31 }, { startup: 30 })[0], /exceeds/u);
  for (const value of [undefined, null, NaN, -1]) assert.match(budgetFailures({ startup: value }, { startup: 30 })[0], /invalid/u);
  assert.throws(() => budgetFailures({}, { startup: -1 }), /Invalid limit/u);
  assert.throws(() => budgetFailures({}, {}), /Empty/u);
});
