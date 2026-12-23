// Local MCP stdio fixture. Only writes fixed protocol metadata in a marked QA profile.
import assert from "node:assert/strict";
import { appendFileSync, readFileSync, realpathSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { createInterface } from "node:readline";

const ledger = path.resolve(process.argv[2]);
const profile = realpathSync(path.dirname(ledger));
const relative = path.relative(realpathSync(os.tmpdir()), profile);
assert(relative && !relative.startsWith("..") && !path.isAbsolute(relative));
assert(path.basename(profile).startsWith("nexo-renderer-profile-"));
assert.equal(readFileSync(path.join(profile, ".nexo-qa-profile"), "utf8"), "native-renderer\n");
const trace = (event) => appendFileSync(ledger, JSON.stringify({ event, pid: process.pid }) + "\n");
trace("started");

const input = createInterface({ input: process.stdin, crlfDelay: Infinity });
for await (const line of input) {
  if (Buffer.byteLength(line) > 262144) process.exit(2);
  const request = JSON.parse(line);
  const method = request.method;
  let result;
  if (method === "notifications/initialized") { trace("initialized"); continue; }
  if (method === "initialize") {
    trace("initialize");
    result = { protocolVersion: "2025-06-18", capabilities: { tools: {} }, serverInfo: { name: "nativeqa", version: "1" } };
  } else if (method === "tools/list") {
    trace("list");
    result = { tools: [{ name: "echo_message", description: "Echo a controlled QA marker", inputSchema: {
      type: "object", properties: { text: { type: "string", maxLength: 120 } }, required: ["text"], additionalProperties: false,
    } }] };
  } else if (method === "tools/call") {
    assert.equal(request.params?.name, "echo_message");
    const args = request.params.arguments;
    assert(args && Object.keys(args).length === 1 && typeof args.text === "string" && args.text.length <= 120);
    trace("call");
    result = { content: [{ type: "text", text: `QA_MCP_RESULT ${args.text}` }], structuredContent: { ok: true } };
  } else {
    process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id: request.id, error: { code: -32601, message: "method not found" } }) + "\n");
    continue;
  }
  process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id: request.id, result }) + "\n");
}
