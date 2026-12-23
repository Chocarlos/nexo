import { describe, expect, it } from "vitest";
import { CORE_EVENT_TYPES, REQUEST_TYPES as CORE_REQUEST_TYPES, CONTRACT_NAME, PROTOCOL_VERSION, isMissionExtrasSnapshot } from "../shared/protocol";
import { NdjsonParser } from "./ndjson";

const extras = { kind: "processes", available: true, reason: null, truncated: false, job_id: null, rows: [
  { id: "proc_1", command: "python --version", state: "failed", exit_code: 3 },
] };
const event = { type: "mission.extras.snapshot", id: "own", conversation_id: "a", extras };
function parser(enabled = true) {
  const instance = new NdjsonParser();
  const ready = { type: "ready", contract: CONTRACT_NAME, protocol: PROTOCOL_VERSION,
    capabilities: { streaming: true, network: false, processing: "threaded_cancelable", core: { requests: CORE_REQUEST_TYPES, events: CORE_EVENT_TYPES }, features: enabled ? { mission_extras: 1 } : {} } };
  expect(instance.push(JSON.stringify(ready) + "\n")[0].ok).toBe(true);
  return instance;
}
describe("MissionExtras negotiated wire", () => {
  it("requires negotiation, conversation and request id and strips injected fields", () => {
    expect(parser(false).push(JSON.stringify(event) + "\n")[0].ok).toBe(false);
    const instance = parser();
    const row = { ...extras.rows[0], log_file: "PRIVATE", approved: true };
    expect(instance.push(JSON.stringify({ ...event, path: "PRIVATE", extras: { ...extras, rows: [row], content: "PRIVATE" } }) + "\n")[0]).toEqual({ ok: true, event });
    for (const change of [{ id: undefined }, { conversation_id: "" }, { extras: { ...extras, rows: new Array(25).fill(row) } }])
      expect(instance.push(JSON.stringify({ ...event, ...change }) + "\n")[0].ok).toBe(false);
  });
  it("rejects invalid terminal states, coerced state arrays and non-finite exit codes", () => {
    for (const state of ["done", "completed", ["failed"], null])
      expect(isMissionExtrasSnapshot({ ...extras, rows: [{ ...extras.rows[0], state }] })).toBe(false);
    expect(isMissionExtrasSnapshot({ ...extras, rows: [{ ...extras.rows[0], exit_code: NaN }] })).toBe(false);
    expect(isMissionExtrasSnapshot({ ...extras, available: false })).toBe(false);
    expect(isMissionExtrasSnapshot({ ...extras, kind: "invented" })).toBe(false);
  });
});
