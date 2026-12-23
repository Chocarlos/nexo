# Text tools

🌐 [Español](text-tools.md) · **English**

Chat turns and the subagent tool phase support JSON text transport alongside native calls. Mission protocols stay unchanged.

The default (`NEXO_TOOL_TRANSPORT=auto`, or unset) keeps native calls for providers advertising tools and selects text otherwise. Ollama remembers HTTP 400 “does not support tools” rejections per provider instance/model and retries the same request through text. Rebuilding the provider clears this memory. Other servers advertising tools then rejecting them do not have automatic rejection detection.

Set `NEXO_TOOL_TRANSPORT=text` in the Nexo process environment before starting CLI, HTTP or Desktop to force text. No model download or modification is required.

The manifest comes from registry definitions selected by mode (turn) or allowlist (subagent), with full schemas, compact JSON and descriptions capped at 160 characters. Ollama receives a JSON Schema in `format`. Other providers receive JSON instructions. A fenced JSON object is accepted; calls are never extracted from arbitrary prose. The envelope contains `content` and `tool_calls`; calls contain `name` and object `arguments`. Invalid output executes nothing. Limits: 64,000 characters and eight calls per response in the parser; Ollama requests one call per step with complete argument schemas, plus existing loop budgets and bounded retry. Redacted, bounded observations become text data with their assistant antecedent.

Arguments remain untrusted: control keys are removed and execution passes through `AgentToolRegistry.execute`. Models cannot grant themselves `approved`. Effects may stop the turn with approval required; this transport grants no permission and adds no approval resumption. Subagents retain blocked results as evidence.

Prompt estimates include the manifest and protocol overhead (character approximation, not a tokenizer). Positive profile `max_context_tokens` sets Ollama `num_ctx`; explicit `advanced.num_ctx` or `advanced.options.num_ctx` wins. Existing mode/allowlist selection limits exposure, but small windows may still be insufficient. Progressive discovery is not implemented. Valid JSON does not imply correct reasoning.

Manual probe, without downloads or effect approvals:

```powershell
$env:PYTHONPATH = (Get-Location).Path
python scripts/benchmark_text_tools.py --model qwen3:4b --output C:/path/evidence.json
```

It creates a temporary project outside the checkout, uses the production ModelCaller, turn seam and subagent mini-loop, and saves ledger records. It measures successful caller envelopes and total per-call latency (including loading/retries), not statistical accuracy or successful execution of blocked tests. It is not a comparative benchmark. DeepSeek Coder remains untested because the user cancelled its download and postponed those tests. See delivery evidence for Qwen measurements; these establish neither all-model reliability nor graphical surface acceptance.

The probe limits its fixture manifest to `read_file`, `search_repo` and `run_tests`; it does not measure the full BUILD manifest cost.

[Ollama: structured outputs](https://docs.ollama.com/capabilities/structured-outputs).

The registry translates supported `list[T]` hints into arrays with typed items; `run_tests.paths` is advertised as a string array.

Local measurement on 2026-10-30: one Qwen2.5:7b CPU run with context 8192 and a three-tool manifest completed reading, searching and one unittest in both the turn and subagent mini-loop (6/6 successful executions; two ledger run_tests records with outcome=pass). This is not a population reliability estimate. Qwen3:4b produced valid JSON but repeated reads and did not complete the workflow. DeepSeek remains untested. Latencies observed while sharing the machine with other checks are not an isolated baseline; delivery evidence preserves both failed and successful runs.

In that run, the four model requests took 26.370 / 151.736 / 20.269 / 72.611 seconds; 4/4 caller responses were valid. Initial loading and other checks can affect these timings.

The delivery was reconciled with the Ola 8 native loop and subagent continuity. Read deduplication now reads the actual tuple of registry specs, and the mini-loop avoids reexecuting unchanged identical reads. The one-call-per-step adjustment still needs real-model measurement; the numbers above describe the initial version. DeepSeek tests were postponed at the user’s request.
