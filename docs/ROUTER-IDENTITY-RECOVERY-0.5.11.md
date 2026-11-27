# AIM OS 0.5.11 - llama.cpp Router Identity Recovery

llama.cpp router mode routes inference requests by the exact `model` identifier returned by its `/models` API. AIM OS 0.5.10 incorrectly assumed the user-entered Hugging Face source string was always identical to that router identifier. This is not true when llama.cpp selects a quantization implicitly (for example, a source entered as `owner/repo` may be exposed by the router as `owner/repo:Q4_K_M`).

0.5.11 separates the AIM model source identity from the runtime inference identity. It resolves models in this order: exact router ID, persisted router ID, downloaded-file-path match, and finally an unambiguous `source:quant` match. Existing downloads are repaired in place; no re-download is required.

Before chat, AIM OS explicitly loads the resolved router model when necessary. HTTP error bodies from llama.cpp are preserved in the Control Center error detail instead of being collapsed into a generic `400 Bad Request`.
