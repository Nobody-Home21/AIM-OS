# HF23 native tool-call integrity

The two observed models emitted `get_current_timestamp(properties=)` rather
than OpenAI's `choices[0].message.tool_calls` structure. Some requests also
ended with llama.cpp's PEG-native parsing HTTP 500. The parser is inside the
llama.cpp executable, not AIM OS's Python API adapter.

HF23 rejects false-success function-call-looking prose and detects SSE error
frames. It does **not** pretend that poorly formatted model text is a real
function call and it does not bypass tool authorization.

To isolate the problem, compare a no-tools chat prompt with a tool-enabled
request in a clean conversation, using `get_current_timestamp` with an empty
object schema. Use `Probe-HF23-Native-Tools.py` in the hotfix directory.

For reliable tool use, select an instruction-tuned model whose chat template
supports native OpenAI tool calling and test actual structured `tool_calls`.
Large unsolicited tools and high schema complexity also challenge small models.
Never let a local backend execute a function merely because the model emitted
human-readable text resembling a call.
