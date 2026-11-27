"""Regression tests for HF22 streaming GGUF metadata guard."""
import importlib.util
import struct
import sys
import types
from pathlib import Path

import pytest
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[1]
if 'aim_mesh' not in sys.modules:
    pkg = types.ModuleType('aim_mesh')
    pkg.__path__ = []
    sys.modules['aim_mesh'] = pkg
spec = importlib.util.spec_from_file_location('aim_mesh.audio_bridge_v21', ROOT / 'core/aim-os-v05/py/audio_bridge_v21.py')
mod = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = mod
spec.loader.exec_module(mod)


def key(f, name, kind):
    data = name.encode()
    f.write(struct.pack('<Q', len(data)))
    f.write(data)
    f.write(struct.pack('<I', kind))


def string(f, value):
    data = value.encode()
    f.write(struct.pack('<Q', len(data)))
    f.write(data)


def header(f, count):
    f.write(b'GGUF' + struct.pack('<IQQ', 3, 0, count))


def test_realistic_large_tokenizer_array(tmp_path):
    """151936-element Qwen-like tokenizer is valid, not a 100k-element violation."""
    path = tmp_path / 'qwen-large-vocab.gguf'
    with path.open('wb') as f:
        header(f, 3)
        key(f, 'general.architecture', 8)
        string(f, 'qwen2')
        key(f, 'tokenizer.ggml.tokens', 9)
        f.write(struct.pack('<IQ', 8, 151936))
        for i in range(151936):
            string(f, 'token_' + str(i))
        key(f, 'general.name', 8)
        string(f, 'test')
    assert mod.gguf_metadata(path)['general.architecture'] == 'qwen2'
    mod.refuse_audio_in_chat(path)


def test_metadata_larger_than_16_mib(tmp_path):
    path = tmp_path / 'large-gguf-metadata.gguf'
    with path.open('wb') as f:
        header(f, 2)
        key(f, 'tokenizer.ggml.unknown_padding', 8)
        f.write(struct.pack('<Q', 17 * 1024 * 1024))
        f.write(b'x' * (17 * 1024 * 1024))
        key(f, 'general.architecture', 8)
        string(f, 'llama')
    assert mod.gguf_metadata(path)['general.architecture'] == 'llama'
    mod.refuse_audio_in_chat(path)


def test_audio_architecture_still_denied(tmp_path):
    path = tmp_path / 'audio.gguf'
    with path.open('wb') as f:
        header(f, 1)
        key(f, 'general.architecture', 8)
        string(f, 'audiocpp')
    with pytest.raises(HTTPException, match='audio.cpp') as exc:
        mod.refuse_audio_in_chat(path)
    assert exc.value.status_code == 409


def test_no_architecture_still_denied(tmp_path):
    path = tmp_path / 'missing-arch.gguf'
    with path.open('wb') as f:
        header(f, 1)
        key(f, 'general.name', 8)
        string(f, 'nameless')
    with pytest.raises(HTTPException, match='general.architecture'):
        mod.refuse_audio_in_chat(path)


def test_truncated_array_is_not_accepted(tmp_path):
    path = tmp_path / 'truncated.gguf'
    with path.open('wb') as f:
        header(f, 2)
        key(f, 'general.architecture', 8)
        string(f, 'llama')
        key(f, 'tokenizer.ggml.tokens', 9)
        f.write(struct.pack('<IQ', 8, 151936))
        string(f, 'only-one')
    with pytest.raises(HTTPException, match='Truncated'):
        mod.refuse_audio_in_chat(path)


def test_duplicate_architecture_rejected(tmp_path):
    path = tmp_path / 'ambiguous.gguf'
    with path.open('wb') as f:
        header(f, 2)
        key(f, 'general.architecture', 8)
        string(f, 'llama')
        key(f, 'general.architecture', 8)
        string(f, 'audiocpp')
    with pytest.raises(HTTPException, match='Duplicate'):
        mod.refuse_audio_in_chat(path)


def test_unsupported_array_element_type_rejected(tmp_path):
    path = tmp_path / 'invalid-array.gguf'
    with path.open('wb') as f:
        header(f, 2)
        key(f, 'general.architecture', 8)
        string(f, 'llama')
        key(f, 'tokenizer.ggml.tokens', 9)
        f.write(struct.pack('<IQ', 9, 1))
    with pytest.raises(HTTPException, match='Unsupported'):
        mod.refuse_audio_in_chat(path)


def test_absurd_array_count_rejected(tmp_path):
    path = tmp_path / 'oversized-array.gguf'
    with path.open('wb') as f:
        header(f, 2)
        key(f, 'general.architecture', 8)
        string(f, 'llama')
        key(f, 'tokenizer.ggml.tokens', 9)
        f.write(struct.pack('<IQ', 8, mod.GGUF_ARRAY_LIMIT + 1))
    with pytest.raises(HTTPException, match='safety limit'):
        mod.refuse_audio_in_chat(path)


def test_truncated_magic_version(tmp_path):
    path = tmp_path / 'bad.gguf'
    path.write_bytes(b'GGUF' + struct.pack('<IQQ', 99, 0, 0))
    with pytest.raises(HTTPException, match='Unsupported GGUF metadata version'):
        mod.refuse_audio_in_chat(path)
    path.write_bytes(b'NOTG' + struct.pack('<IQQ', 3, 0, 0))
    with pytest.raises(HTTPException, match='Missing GGUF magic'):
        mod.refuse_audio_in_chat(path)
