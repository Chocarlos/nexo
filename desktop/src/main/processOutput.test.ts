import { expect, it } from "vitest";
import { CORE_EVENT_TYPES, REQUEST_TYPES, CONTRACT_NAME, PROTOCOL_VERSION } from "../shared/protocol";
import { NdjsonParser } from "./ndjson";

function parser(enabled = true) {
  const instance = new NdjsonParser();
  expect(instance.push(JSON.stringify({ type: "ready", contract: CONTRACT_NAME, protocol: PROTOCOL_VERSION,
    capabilities: { streaming: true, network: false, processing: "threaded_cancelable", core: { requests: REQUEST_TYPES, events: CORE_EVENT_TYPES }, features: enabled ? { process_output: 1 } : {} } }) + "\n")[0].ok).toBe(true);
  return instance;
}
const output = { type: "proc.output", conversation_id: "a", stream_id: "stream-a", proc_id: "proc_1", sequence: 1, lines: ["first\n"], dropped: 0, state: "running", exit_code: null };
const push = (instance: NdjsonParser, event: unknown) => instance.push(JSON.stringify(event) + "\n")[0];
it("requires negotiation and strips authority and local paths from process events", () => {
  expect(push(parser(false), output).ok).toBe(false);
  expect(push(parser(), { ...output, approved: true, path: "PRIVATE", log_file: "PRIVATE" })).toEqual({ ok: true, event: output });
  const status = { type: "proc.stream.status", conversation_id: "a", id: "request", stream_id: "stream-a", active: true };
  expect(push(parser(), { ...status, token: "PRIVATE" })).toEqual({ ok: true, event: status });
  expect(push(parser(false), status).ok).toBe(false);
});
it("rejects unbounded lines, invalid states, sequences and missing owners", () => {
  const instance = parser();
  for (const change of [
    { conversation_id: undefined }, { stream_id: "../" }, { proc_id: "" }, { sequence: 0 }, { sequence: 1.5 },
    { dropped: -1 }, { lines: Array(33).fill("x") }, { lines: ["x".repeat(1001)] }, { lines: Array(5).fill("x".repeat(1000)) },
    { state: ["running"] }, { state: "completed" }, { exit_code: 0.5 },
  ]) expect(push(instance, { ...output, ...change }).ok).toBe(false);
  for (const state of ["exited", "failed", "cancelled", "unknown"]) expect(push(instance, { ...output, state, exit_code: 3 }).ok).toBe(true);
});
