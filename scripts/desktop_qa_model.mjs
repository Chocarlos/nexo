// Deterministic loopback Ollama-wire fixture. No model inference or external API.
import { createServer } from "node:http";
import { performance } from "node:perf_hooks";

export async function startQaModel({ tools = false, models = ["qa-local:latest"] } = {}) {
  const stats = { requests: [], streamRequests: 0, react: { calls: [], observationCounts: [], verified: false } };
  const text = "QA_STREAM_BEGIN respuesta local controlada.";
  const server = createServer(async (request, response) => {
    try {
      let body = "";
      for await (const chunk of request) {
        body += chunk;
        if (body.length > 1024 * 1024) { response.writeHead(413); response.end(); return; }
      }
      const payload = body ? JSON.parse(body) : {};
      stats.requests.push({ path: request.url, model: typeof payload.model === "string" ? payload.model : undefined, stream: payload.stream === true,
        toolsCount: Array.isArray(payload.tools) ? payload.tools.length : 0,
        markerSeen: JSON.stringify(payload.messages ?? []).includes("QA_VISIBLE_REACT"),
        lastUserMarkerSeen: JSON.stringify(payload.messages?.filter((m) => m.role === "user").at(-1) ?? {}).includes("QA_VISIBLE_REACT"),
        correctedAttachmentSeen: JSON.stringify(payload.messages ?? []).includes("QA_CORRECTED_NOTE") });
      response.setHeader("Content-Type", "application/json");
      if (request.url === "/api/tags") {
        response.end(JSON.stringify({ models: models.map(model => ({ name: model, model, size: 1 })) }));
      } else if (request.url === "/api/show") {
        response.end(JSON.stringify({ capabilities: tools ? ["completion", "tools"] : ["completion"], details: { family: "qa" }, model_info: { "qa.context_length": 8192 } }));
      } else if (request.url === "/api/pull") {
        response.setHeader("Content-Type", "application/x-ndjson");
        response.end(`${JSON.stringify({ status: "success" })}\n`);
      } else if (request.url === "/api/chat") {
        if (payload.tools !== undefined && (!Array.isArray(payload.tools) || payload.tools.some((tool) =>
          tool?.type !== "function" || typeof tool.function?.name !== "string"
          || !tool.function.parameters || typeof tool.function.parameters !== "object"))) {
          response.writeHead(400); response.end(JSON.stringify({ error: "Invalid native tool definitions" })); return;
        }
        const pendingCalls = [];
        for (const message of payload.messages ?? []) {
          if (message.role === "assistant") pendingCalls.push(...(message.tool_calls ?? []).map((call) => call.function?.name));
          if (message.role === "tool" && (!pendingCalls.length || message.tool_name !== pendingCalls.shift())) {
            response.writeHead(400); response.end(JSON.stringify({ error: "Orphan or mismatched tool observation" })); return;
          }
        }
        const react = tools && Array.isArray(payload.tools) && payload.tools.length > 0
          && String(payload.messages?.filter((m) => m.role === "user").at(-1)?.content).includes("QA_VISIBLE_REACT");
        if (react) {
          const observations = payload.messages.filter((m) => m.role === "tool");
          stats.react.observationCounts.push(observations.length);
          if (observations.length >= 2 && String(observations.at(-1).content).includes("QA_REACT_ANSWER = 42")) {
            stats.react.verified = true;
            response.end(JSON.stringify({ message: { role: "assistant", content: "QA_VISIBLE_REACT_DONE: la respuesta del archivo es 42." }, done: true }));
          } else {
            const read = observations.length === 1 && String(observations[0].content).includes("QA_VISIBLE_REACT_TARGET");
            if (observations.length > 0 && !read) {
              response.end(JSON.stringify({ message: { role: "assistant", content: "QA_VISIBLE_REACT_INVALID_OBSERVATION" }, done: true }));
              return;
            }
            const name = read ? "read_file" : "search_repo";
            const arguments_ = read ? { path: "QA_REACT_CONTEXT.py" } : { query: "QA_VISIBLE_REACT_TARGET" };
            stats.react.calls.push(name);
            response.end(JSON.stringify({ message: { role: "assistant", content: "", tool_calls: [{ function: { name, arguments: arguments_ } }] }, done: true }));
          }
          return;
        }
        if (payload.stream) {
          stats.streamRequests += 1;
          stats.firstStreamSentAt = performance.now();
          response.setHeader("Content-Type", "application/x-ndjson");
          // A full line exceeds requests.iter_lines' default receive buffer.
          response.write(`${JSON.stringify({ message: { role: "assistant", content: "QA_STREAM_BEGIN" }, done: false })}\n${"\n".repeat(1024)}`);
          const timer = setTimeout(() => {
            stats.streamCompletedAt = performance.now();
            response.end(`${JSON.stringify({ message: { role: "assistant", content: " respuesta local controlada." }, done: true })}\n`);
          }, stats.responseDelayMs ?? 1000);
          response.once("close", () => clearTimeout(timer));
        } else {
          const timer = setTimeout(() => response.end(JSON.stringify({ message: { role: "assistant", content: text }, done: true })), stats.responseDelayMs ?? 0);
          response.once("close", () => clearTimeout(timer));
        }
      } else { response.writeHead(404); response.end(JSON.stringify({ error: "Unsupported QA endpoint" })); }
    } catch { response.writeHead(400); response.end(JSON.stringify({ error: "Invalid QA request" })); }
  });
  await new Promise((resolve, reject) => { server.once("error", reject); server.listen(0, "127.0.0.1", resolve); });
  return { baseUrl: `http://127.0.0.1:${server.address().port}`, stats,
    // Corta las peticiones abiertas sin cerrar el servidor: un modelo que se cae a mitad de respuesta.
    abortOpenRequests: () => server.closeAllConnections(),
    close: async () => { server.closeAllConnections(); await new Promise((resolve) => server.close(resolve)); } };
}
