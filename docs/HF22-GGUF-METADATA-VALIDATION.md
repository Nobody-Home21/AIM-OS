# HF22 GGUF metadata correction — audit and validation

## Reproduced cause

HF21's `gguf_metadata()` rejected *any* GGUF metadata array with more than
100,000 elements and stopped scanning after 16 MiB. GGUF tokenizers in modern
large-vocabulary language models can legitimately exceed either limit. Because
`_artifact_for_model()` called `refuse_audio_in_chat()` before reservation, the
user saw `Invalid or unreadable GGUF metadata; model execution denied before
worker reservation` without the worker attempting to load the model.

## Corrections

- GGUF v2/v3 metadata streaming inspection and bounded field validation;
- skip unnecessary tokenizer values without allocating large Python arrays;
- support up to 4,000,000 array elements and 512 MiB of parsed metadata, with
  hard checks against actual file boundaries;
- reject malformed, truncated, unsupported, ambiguous, and missing routing
  metadata, including duplicate `general.architecture` keys;
- preserve explicit `audiocpp` refusal on the text-chat execution path;
- preserve worker lease/reservation and existing admission logic;
- provide an exact-hash, rollback-capable coordinator/worker hotfix.

## Executed tests

- `test_hf22_gguf_metadata.py` + `test_hf21_audio.py` +
  `test_cumulative_package_hf22.py`: **20 passed**.
- `test_admission_hf20.py`: **6 passed** with the released v56 module.
- Isolated hotfix installer check/apply/already-applied/rollback/refuse-conflict:
  **passed for coordinator and worker**.
- Linux and Windows sealed shared-core byte equality: passed.
- Nested application payload preflight and release checksums: passed.
- ISO builder r49 self-test: passed.

Full-suite qualification is incomplete in the execution environment:
`mcp` is not installed, browser test binaries are absent, and historical HF19
fixture monkeypatches are incompatible with the current Python environment's
`dir_fd` calls. A larger attempted suite also exceeded the execution limit.
These limitations are not represented as passing tests.

## Live checks still required

The actual GGUF that triggered this error was not supplied. The corrected
parser must be run on that file and the model must be loaded by the correct
worker runtime. This fix does not make audio.cpp architectures compatible
with llama.cpp, and it does not bundle or install audio.cpp binaries.
