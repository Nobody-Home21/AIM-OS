# AIM OS HF23 — Native Tool-Call Error Integrity

This is a **fail-closed compatibility and diagnostics update**, NOT a model
trainer, tool-call synthesizer, or binary fix for llama.cpp PEG-native parsing.

Affected symptoms:

- `get_current_timestamp(properties=)` displayed as model prose instead of
  an OpenAI `tool_calls` object.
- `The model produced output that does not match the expected peg-native format`.

Implemented:

1. Reject plain-text function-call-looking output for tools advertised in that
   request; never execute or transform the text into an invocation.
2. Validate structured tool names, IDs, arguments and JSON object shape before
   calling the request successful.
3. Surface PEG-native parse errors as explicit HTTP 422 or SSE error with
   `AIM_TOOL_FORMAT_INVALID` (or `AIM_CHAT_FORMAT_INVALID` when no tools).
4. Correctly detect error chunks in llama.cpp worker SSE streams. Failed streams
   are not recorded as success and worker resource-release cleanup executes.
5. Do not forward tool grammar if `tool_choice` is `none` or no tools are present.

**Limits:** These fixes do not make a model genuinely competent at native tool
calling and cannot patch llama.cpp C++ parsing bugs. Use a compatible and
verified tool-capable model/template. A 0.5B coding model can emit malformed
function syntax. Never silently execute raw model-generated function text.

## Live installation

Install on coordinator and worker, one role at a time; drain inference first.
`--check` does not modify the system:

```
sudo bash Apply-HF23-Tools.sh --check --coordinator
sudo bash Apply-HF23-Tools.sh --apply --coordinator
sudo bash Apply-HF23-Tools.sh --check --worker
sudo bash Apply-HF23-Tools.sh --apply --worker
```

The script requires an exact known HF22 source hash for each existing module.
If a site has different source versions, it refuses and prints the digest
instead of replacing a potentially customized installation. Backups are kept
under `/var/lib/aim-os/hf23-tool-backups/`; use:

```
sudo bash Apply-HF23-Tools.sh --rollback /var/lib/aim-os/hf23-tool-backups/<backup-directory>
```

Install both roles because worker SSE error checks and coordinator streaming
error propagation both use `tool_call_guard_v23.py`.

## Diagnostic test

Compare plain chat versus a tool-advertising request through the existing
OpenAI-compatible endpoint. The probe does not execute the advertised tool.
Run `python3 Probe-HF23-Native-Tools.py --help` and supply the coordinator API
base URL, model and bearer credential via the `OPENAI_API_KEY` environment
variable. Prefer a dedicated low-privilege token, and do not paste it into logs.

Tool-enabled success means a valid `choices[0].message.tool_calls` structure,
not free-form text saying `get_current_timestamp(properties=)`.

## Tests

```
python3 -m pytest -q test_hf23_tool_calls.py
```

No production runtime tests have been performed here; worker-side validation
is required after installation.
