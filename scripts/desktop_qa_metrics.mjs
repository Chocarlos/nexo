// QA measurements only; this module is never imported by the app.
import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { promisify } from "node:util";
const execute = promisify(execFile);

export function selectProcessTree(rows, rootPid) {
  assert(Number.isSafeInteger(rootPid) && rootPid > 0, "Invalid QA process id");
  const selected = new Set([rootPid]);
  assert(rows.some((row) => row.pid === rootPid), "QA root process is absent from snapshot");
  let changed;
  do {
    changed = false;
    for (const row of rows) {
      if (selected.has(row.ppid) && !selected.has(row.pid)) {
        selected.add(row.pid); changed = true;
      }
    }
  } while (changed);
  const own = rows.filter((row) => selected.has(row.pid));
  for (const row of own) assert(Number.isFinite(row.rssBytes) && row.rssBytes >= 0, "Invalid RSS counter");
  return own;
}

export async function sampleProcessMemory(rootPid) {
  let rows;
  if (process.platform === "win32") {
    const { stdout } = await execute("powershell.exe", ["-NoProfile", "-NonInteractive", "-Command",
      "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,WorkingSetSize,PrivatePageCount | ConvertTo-Json -Compress"],
      { windowsHide: true, timeout: 20_000, maxBuffer: 4 * 1024 * 1024 });
    rows = [].concat(JSON.parse(stdout)).map((row) => ({ pid: Number(row.ProcessId), ppid: Number(row.ParentProcessId),
      name: row.Name, rssBytes: Number(row.WorkingSetSize), privateBytes: row.PrivatePageCount == null ? null : Number(row.PrivatePageCount) }));
  } else {
    const { stdout } = await execute("ps", ["-eo", "pid=,ppid=,rss=,comm="], { timeout: 10_000 });
    rows = stdout.trim().split("\n").map((line) => {
      const match = line.trim().match(/^(\d+)\s+(\d+)\s+(\d+)\s+(.+)$/u);
      assert(match, "Invalid ps row");
      return { pid: Number(match[1]), ppid: Number(match[2]), name: match[4], rssBytes: Number(match[3]) * 1024, privateBytes: null };
    });
  }
  const own = selectProcessTree(rows, rootPid);
  return { method: process.platform === "win32" ? "Win32_Process" : "ps RSS", processCount: own.length,
    rssSumBytes: own.reduce((sum, row) => sum + row.rssBytes, 0),
    privateSumBytes: own.every((row) => Number.isFinite(row.privateBytes)) ? own.reduce((sum, row) => sum + row.privateBytes, 0) : null,
    note: "RSS sum counts shared pages more than once; snapshot of this QA child tree only, not peak usage.", processes: own };
}

export function budgetFailures(measurements, budgets) {
  assert(Object.keys(budgets).length > 0, "Empty budgets are not a gate");
  return Object.entries(budgets).flatMap(([metric, limit]) => {
    assert(Number.isFinite(limit) && limit >= 0, `Invalid limit for ${metric}`);
    const value = measurements[metric];
    if (!Number.isFinite(value) || value < 0) return [`${metric}: missing or invalid measurement`];
    return value > limit ? [`${metric}: ${value} exceeds ${limit}`] : [];
  });
}
