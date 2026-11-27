"""HF24: audio-repository routing and model-produced tool JSON schema echoes."""
import importlib.util
import json
import struct
import sys
import types
from pathlib import Path
import pytest
from fastapi import HTTPException

BASE=Path(__file__).resolve().parents[1]/'core/aim-os-v05/py'
pkg=sys.modules.setdefault('aim_mesh',types.ModuleType('aim_mesh'))
pkg.__path__=[str(BASE)]

def load(name):
    spec=importlib.util.spec_from_file_location('aim_mesh.'+name,BASE/(name+'.py'))
    mod=importlib.util.module_from_spec(spec)
    sys.modules[spec.name]=mod
    spec.loader.exec_module(mod)
    return mod

audio=load('audio_bridge_v21')
guard=load('tool_call_guard_v23')
TOOL=[{'type':'function','function':{'name':'get_current_timestamp','parameters':{'type':'object','properties':{'skip':{'type':'integer'}}}}}]

def reply(content):
    return {'choices':[{'index':0,'message':{'role':'assistant','content':content},'finish_reason':'stop'}]}

def emit(f, key, kind):
    b=key.encode()
    f.write(struct.pack('<Q',len(b))+b+struct.pack('<I',kind))

def txt(f, value):
    b=value.encode()
    f.write(struct.pack('<Q',len(b))+b)

def test_known_audio_repo_is_never_text_chat():
    assert audio.is_audio_repository_model('audio-cpp/audio.cpp-gguf:Q8_0_V2')
    assert audio.is_audio_repository_model('AUDIO-CPP/AUDIO.CPP-GGUF:Q8_0_V2')
    assert not audio.is_audio_repository_model('bartowski/Qwen2.5-Coder-0.5B-Instruct-abliterated-GGUF:Q8_0')
    assert not audio.is_audio_repository_model('audio-cpp/audio.cpp-gguf-extra:Q8_0')

@pytest.mark.parametrize('content',[ 
    '{"name":"get_current_timestamp","arguments":{"properties":{"skip":{"default":0,"description":"Number of seconds to skip","type":"integer"}}}}',
    '{"function":{"name":"get_current_timestamp","arguments":{"skip":0}}}',
    'get_current_timestamp(properties=)',
])
def test_structured_function_echo_in_content_is_rejected(content):
    with pytest.raises(guard.ToolResponseError,match='AIM_TOOL_FORMAT_INVALID'):
        guard.validate_completion(reply(content),TOOL)

def test_not_errored_if_no_tool_advertised():
    s='{"name":"get_current_timestamp","arguments":{"skip":0}}'
    assert guard.validate_completion(reply(s),[])['choices']

def test_unrelated_json_and_plain_answers_are_allowed():
    for text in ('The date is unknown.',json.dumps({'name':'not_registered','arguments':{}}),json.dumps({'title':'example','arguments':'text'})):
        assert guard.validate_completion(reply(text),TOOL)['choices']

def test_malformed_json_not_executed_or_rewritten():
    s='{"name":"get_current_timestamp","arguments":{"properties":{'
    assert guard.validate_completion(reply(s),TOOL)['choices']

def test_fixed_array_over_four_million_can_be_skipped_without_allocation(tmp_path):
    path=tmp_path/'valid-large-array.gguf'
    with path.open('wb') as f:
        f.write(b'GGUF'+struct.pack('<IQQ',3,0,2))
        emit(f,'tokenizer.large.array',9)
        count=audio.GGUF_ARRAY_LIMIT + 1
        f.write(struct.pack('<IQ',0,count))
        f.seek(count,1)
        emit(f,'general.architecture',8)
        txt(f,'llama')
    assert audio.gguf_metadata(path)['general.architecture']=='llama'
    assert audio.refuse_audio_in_chat(path) is None

def test_string_array_too_big_remains_bounded_and_reports_key(tmp_path):
    path=tmp_path/'bad-array.gguf'
    with path.open('wb') as f:
        f.write(b'GGUF'+struct.pack('<IQQ',3,0,2))
        emit(f,'general.architecture',8)
        txt(f,'llama')
        emit(f,'tokenizer.ggml.tokens',9)
        f.write(struct.pack('<IQ',8,audio.GGUF_ARRAY_LIMIT+1))
    with pytest.raises(HTTPException,match='tokenizer.ggml.tokens') as exc:
        audio.refuse_audio_in_chat(path)
    assert exc.value.status_code==409


def test_valid_native_tool_calls_stay_valid():
    obj=reply('')
    obj['choices'][0]['message']['tool_calls']=[{'id':'call-abc','type':'function','function':{'name':'get_current_timestamp','arguments':'{"skip":0}'}}]
    obj['choices'][0]['finish_reason']='tool_calls'
    assert guard.validate_completion(obj,TOOL) is obj

def test_text_catalog_guard_exists_in_core():
    central=(BASE/'central_services_v05.py').read_text()
    fabric=(BASE/'cluster_fabric_v06.py').read_text()
    assert 'if is_audio_repository_model(source):' in central
    assert 'if is_audio_repository_model(model):' in fabric
    assert central.index('if is_audio_repository_model(source):')<central.index('original_files = [str(x)')
    assert fabric.index('if is_audio_repository_model(model):')<fabric.index('catalog = ollama_models_sync()')
