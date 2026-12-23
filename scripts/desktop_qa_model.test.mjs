import assert from "node:assert/strict";
import test from "node:test";
import { startQaModel } from "./desktop_qa_model.mjs";

test("loopback fixture streams a partial answer before completion and retains no prompt text", async () => {
  const fixture = await startQaModel();
  try {
    const response = await fetch(`${fixture.baseUrl}/api/chat`, { method: "POST", body: JSON.stringify({ stream: true,
      messages: [{ role: "user", content: "QA_CORRECTED_NOTE private-fixture-message" }] }) });
    const reader = response.body.getReader();
    const first = await reader.read();
    assert.match(new TextDecoder().decode(first.value), /QA_STREAM_BEGIN/u);
    assert.equal(fixture.stats.streamCompletedAt, undefined);
    while (!(await reader.read()).done) { /* Drain the real response. */ }
    assert(fixture.stats.streamCompletedAt > fixture.stats.firstStreamSentAt);
    assert.equal(fixture.stats.requests[0].correctedAttachmentSeen, true);
    assert(!JSON.stringify(fixture.stats).includes("private-fixture-message"));
  } finally { await fixture.close(); }
});

test("loopback fixture can drop a held stream without closing the server", async () => {
  const fixture = await startQaModel();
  try {
    fixture.stats.responseDelayMs = 60_000;
    const response = await fetch(`${fixture.baseUrl}/api/chat`, { method: "POST", body: JSON.stringify({ stream: true, messages: [] }) });
    const reader = response.body.getReader();
    assert.match(new TextDecoder().decode((await reader.read()).value), /QA_STREAM_BEGIN/u);
    fixture.abortOpenRequests();
    await assert.rejects(async () => { for (;;) { if ((await reader.read()).done) throw new Error("stream ended cleanly"); } });
    assert.equal(fixture.stats.streamCompletedAt, undefined);
    assert.equal((await fetch(`${fixture.baseUrl}/api/tags`)).status, 200);
  } finally { await fixture.close(); }
});

test("loopback fixture rejects malformed and unsupported requests", async () => {
  const fixture = await startQaModel();
  try {
    assert.equal((await fetch(`${fixture.baseUrl}/unavailable`)).status, 404);
    assert.equal((await fetch(`${fixture.baseUrl}/api/chat`, { method: "POST", body: "{" })).status, 400);
    assert.equal((await fetch(`${fixture.baseUrl}/api/chat`, { method: "POST", body: "x".repeat(1024 * 1024 + 1) })).status, 413);
  } finally { await fixture.close(); }
});

test("tool fixture requires actual tool observations before emitting a verified final answer", async () => {
  const fixture = await startQaModel({ tools: true });
  const user = { role: "user", content: "QA_VISIBLE_REACT" };
  const definitions = ["search_repo", "read_file"].map((name) => ({ type: "function", function: { name, parameters: { type: "object" } } }));
  const paired = (name, content) => [{ role: "assistant", content: "", tool_calls: [{ function: { name, arguments: {} } }] },
    { role: "tool", tool_name: name, content }];
  const query = async (observations) => (await fetch(`${fixture.baseUrl}/api/chat`, { method: "POST",
    body: JSON.stringify({ tools: definitions, messages: [user, ...observations] }) })).json();
  try {
    assert.equal((await query([])).message.tool_calls[0].function.name, "search_repo");
    assert.equal((await query(paired("search_repo", "wrong observation"))).message.content, "QA_VISIBLE_REACT_INVALID_OBSERVATION");
    assert.equal(fixture.stats.react.verified, false);
    assert.equal((await query(paired("search_repo", "QA_VISIBLE_REACT_TARGET"))).message.tool_calls[0].function.name, "read_file");
    const final = await query([...paired("search_repo", "QA_VISIBLE_REACT_TARGET"), ...paired("read_file", "QA_REACT_ANSWER = 42")]);
    assert.match(final.message.content, /QA_VISIBLE_REACT_DONE/u);
    assert.equal(fixture.stats.react.verified, true);
  } finally { await fixture.close(); }
});

test("tool fixture rejects flat definitions and observations without the native antecedent", async () => {
  const fixture = await startQaModel({ tools: true });
  const send = (payload) => fetch(`${fixture.baseUrl}/api/chat`, { method: "POST", body: JSON.stringify(payload) });
  try {
    assert.equal((await send({ tools: [{ name: "read_file", parameters: {} }], messages: [] })).status, 400);
    assert.equal((await send({ messages: [{ role: "tool", tool_name: "read_file", content: "42" }] })).status, 400);
    assert.equal((await send({ messages: [
      { role: "assistant", content: "", tool_calls: [{ function: { name: "read_file", arguments: {} } }] },
      { role: "tool", tool_name: "search_repo", content: "42" },
    ] })).status, 400);
    assert.equal(fixture.stats.react.verified, false);
  } finally { await fixture.close(); }
});
