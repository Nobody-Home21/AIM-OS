# AIM OS 0.5.8 Runtime Recovery

## Fixed failures

### Open WebUI native service

0.5.7 installed Python 3.11 through `uv` as root without pinning the managed Python
installation directory. A virtual environment could therefore reference an interpreter
under root-private storage while systemd launched Open WebUI as `aimwebui`.

0.5.8 installs the managed interpreter under `/opt/aim-os/python`, launches Open WebUI
through the venv Python module, waits for port 8080 to become healthy, and emits
`systemctl`/`journalctl` diagnostics into the AIM OS job log if startup fails.

### Model pull connection refused

0.5.7's model API always called Ollama on `127.0.0.1:11434`, even when llama.cpp was the
installed primary runtime. 0.5.8 adds two explicit sources:

- `llama_cpp`: Hugging Face GGUF repo syntax `owner/repo[:quant]`
- `ollama`: Ollama Library syntax such as `qwen3:4b`

Ollama pulls are preflighted and return a clear HTTP 409 if Ollama is absent/unhealthy.
llama.cpp pulls use the upstream `llama download -hf` command with AIM OS's central cache.

## Coordinator services

- llama.cpp router: `aim-os-llama.service`, `127.0.0.1:8081`
- Ollama (optional): `ollama.service`, `127.0.0.1:11434`
- Open WebUI native: `aim-os-open-webui.service`, external port 8080
