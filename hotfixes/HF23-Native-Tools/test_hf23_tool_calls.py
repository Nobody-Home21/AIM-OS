"""HF23 regression coverage: native-tool response validation and PEG SSE errors."""
import asyncio
import importlib.util
import sys
import types
from pathlib import Path
import pytest

HERE=Path(__file__).resolve().parents[1]/'core'/'aim-os-v05'/'py'
spec=importlib.util.spec_from_file_location('tool_call_guard_v23',HERE/'tool_call_guard_v23.py')
guard=importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

TOOL=[{'type':'function','function':{'name':'get_current_timestamp','parameters':{'type':'object','properties':{}}}}]


def completion(content='',calls=None,finish='stop'):
    msg={'role':'assistant','content':content}
    if calls is not None:msg['tool_calls']=calls
    return {'choices':[{'index':0,'message':msg,'finish_reason':finish}]}


def test_native_tool_call_succeeds():
    call={'id':'call_01','type':'function','function':{'name':'get_current_timestamp','arguments':'{}'}}
    assert guard.validate_completion(completion(calls=[call],finish='tool_calls'),TOOL)['choices']


@pytest.mark.parametrize('bad',[
    completion('get_current_timestamp(properties='),
    completion('get_current_timestamp(properties={})'),
    completion('',finish='tool_calls'),
    completion('',calls=[{'id':'c','type':'function','function':{'name':'other_tool','arguments':'{}'}}],finish='tool_calls'),
    completion('',calls=[{'id':'c','type':'function','function':{'name':'get_current_timestamp','arguments':'{invalid'}}],finish='tool_calls'),
    completion('',calls=[{'id':'c','type':'function','function':{'name':'get_current_timestamp','arguments':'[]'}}],finish='tool_calls'),
    completion('',calls=[{'id':'c','type':'function','function':{'name':'get_current_timestamp','arguments':{}}}],finish='tool_calls'),
    completion('',calls=[{'id':'c','type':'function','function':{'name':'get_current_timestamp','arguments':'{}'}},{'id':'c','type':'function','function':{'name':'get_current_timestamp','arguments':'{}'}}],finish='tool_calls'),
])
def test_malformed_tool_call_is_not_success(bad):
    with pytest.raises(guard.ToolResponseError,match='AIM_TOOL_FORMAT_INVALID'):
        guard.validate_completion(bad,TOOL)


def test_plain_text_may_refer_to_tools_when_no_tools_are_offered():
    assert guard.validate_completion(completion('get_current_timestamp(properties='),[])['choices']
    assert guard.validate_completion(completion('get_current_timestamp is a tool'),TOOL)['choices']


def test_disabled_tools_no_schema_forwarding():
    options={'tools':TOOL,'tool_choice':'none','parallel_tool_calls':False,'temperature':0.2}
    assert guard.options_for_backend(options)=={'temperature':0.2}
    assert 'tools' in options
    assert guard.options_for_backend({'tool_choice':'auto','parallel_tool_calls':False})=={}
    assert guard.options_for_backend({'tools':TOOL,'tool_choice':'auto'})['tools']==TOOL


def test_only_real_peg_errors_are_classified():
    code,detail=guard.upstream_error(500,'{"message":"The model produced output that does not match the expected peg-native format"}',TOOL)
    assert code==422 and 'AIM_TOOL_FORMAT_INVALID' in detail and 'did not execute' in detail
    code,detail=guard.upstream_error(500,'The model produced output that does not match the expected peg-native format',None)
    assert code==422 and 'AIM_CHAT_FORMAT_INVALID' in detail
    code,detail=guard.upstream_error(500,'Out of memory',TOOL)
    assert code==500 and detail=='Out of memory'


def test_known_worker_tool_error_preserves_422():
    code,detail=guard.upstream_error(502,'AIM_TOOL_FORMAT_INVALID: malformed tool call',TOOL)
    assert code==422 and detail=='AIM_TOOL_FORMAT_INVALID: malformed tool call'


def test_no_tool_names_or_prompts_leaked_from_peg_error():
    code,detail=guard.upstream_error(500,'The model produced output that does not match the expected peg-native format; TOP_SECRET',TOOL)
    assert code==422 and 'TOP_SECRET' not in detail


@pytest.mark.asyncio
async def test_worker_stream_propagates_peg_error_as_failure():
    from fastapi import HTTPException
    # Dynamically load relative modules as members of a minimal mock package.
    package=sys.modules.setdefault('aim_mesh',types.ModuleType('aim_mesh'))
    package.__path__=[str(HERE)]
    sys.modules['aim_mesh.tool_call_guard_v23']=guard
    stream_spec=importlib.util.spec_from_file_location('aim_mesh.streaming_v56',HERE/'streaming_v56.py')
    streaming=importlib.util.module_from_spec(stream_spec)
    sys.modules[stream_spec.name]=streaming
    stream_spec.loader.exec_module(streaming)

    class Response:
        is_success=True
        async def aiter_lines(self):
            yield 'data: {"error":{"code":500,"message":"The model produced output that does not match the expected peg-native format"}}'
            yield 'data: [DONE]'
        async def __aenter__(self):return self
        async def __aexit__(self,*args):return False
    class Client:
        def stream(self,*args,**kwargs):return Response()
    seen=[]
    async def emit(x):seen.append(x)
    with pytest.raises(HTTPException) as exc:
        await streaming.stream_worker(Client(),'https://example.invalid',{}, {'tools':TOOL},emit)
    assert exc.value.status_code==422
    assert 'AIM_TOOL_FORMAT_INVALID' in str(exc.value.detail)
    assert not seen
