# AIM OS 0.5.9 - llama.cpp TLS and GGUF recovery

0.5.8 could build llama.cpp without HTTPS because the builder did not install the OpenSSL development package. A cached CMake tree could also retain a previous no-TLS configuration.

0.5.9 installs the platform OpenSSL development package, forces `LLAMA_OPENSSL=ON` for the coordinator client build, recreates the llama.cpp build directory, verifies the resulting unified binary is linked to OpenSSL, and writes `/opt/llama.cpp/.aim-os-https-enabled`.

If an existing coordinator already has llama.cpp but no marker, Windows and Linux repair/provision flows rebuild it automatically.

The llama.cpp model path accepts only GGUF-compatible Hugging Face repositories. AIM OS performs a Hub metadata preflight when available and rejects repositories that publish no `.gguf` files with a clear error.
