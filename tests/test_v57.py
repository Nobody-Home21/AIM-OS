import asyncio, base64, io, json, os, sys, zipfile
from types import SimpleNamespace as NS
from pathlib import Path
import pytest
from mcp import types
from aim_mesh import extensions_v56 as ext, host_tools_v57 as host, access_policy_v57 as policy
from aim_mesh import agent_runner_v57 as runner, mcp_gateway_v56 as gateway


def test_registry_cross_instance_revision_and_refresh(tmp_path):
    a=ext.Registry(tmp_path);b=ext.Registry(tmp_path)
    a.commit('servers','one',{'id':'one'},0)
    assert b.snapshot()['revision']==1
    with pytest.raises(ValueError,match='changed'):b.commit('servers','two',{'id':'two'},0)
    b.commit('servers','two',{'id':'two'},1)
    assert set(a.snapshot()['servers'])=={'one','two'}

@pytest.mark.parametrize('value',[True,0,-2,121,float('inf'),float('nan'),'30'])
def test_server_timeout_validation(value):
    with pytest.raises(ValueError):ext.server_definition({'id':'one','command':'any','timeout_seconds':value})

def test_bad_skill_body_and_zip_expansion():
    with pytest.raises(ValueError):ext.skill_files({'files':{'SKILL.md':123}})
    b=io.BytesIO()
    with zipfile.ZipFile(b,'w',zipfile.ZIP_DEFLATED) as z:
        z.writestr('SKILL.md','# skill')
        for i in range(5):z.writestr(str(i)+'.txt','x'*1024**2)
    with pytest.raises(ValueError,match='expands'):ext.skill_files({'zip_base64':base64.b64encode(b.getvalue()).decode()})


def test_root_policy_is_idempotent_and_resets_units(tmp_path):
    first=policy.apply(tmp_path);policy.apply(tmp_path)
    assert first['profile']=='trusted-full-access'
    for unit in policy.UNITS:
        text=(tmp_path/'etc/systemd/system'/(unit+'.d')/'90-aim-full-access.conf').read_text()
        assert 'User=root' in text and 'NoNewPrivileges=false' in text and 'CapabilityBoundingSet=~' in text


def test_real_host_exec_argv_output_and_exit():
    async def run():
        value='literal $(false); `false`'
        result=await host.call('aim_host_exec',{'argv':[sys.executable,'-c','import sys;print(sys.argv[1]);sys.exit(7)',value]})
        assert result['returncode']==7 and value in result['stdout']['text']
        output=await host.call('aim_host_exec',{'argv':[sys.executable,'-c','print("x"*100000)'],'output_bytes':1024})
        assert len(output['stdout']['text'])==1024 and output['stdout']['truncated']
    asyncio.run(run())


def test_host_exec_timeout_kills_process_group():
    result=asyncio.run(host.call('aim_host_exec',{'argv':[sys.executable,'-c','import time;time.sleep(20)'],'timeout_seconds':1}))
    assert result['timed_out'] and result['returncode']!=0


def test_host_files_and_durable_memory(tmp_path,monkeypatch):
    monkeypatch.setattr(host,'STATE',tmp_path/'state')
    async def run():
        path=str(tmp_path/'file.txt')
        await host.call('aim_host_write',{'path':path,'text':'abcdef'})
        value=await host.call('aim_host_read',{'path':path,'offset':1,'limit':3})
        assert value['text']=='bcd' and value['next_offset']==4 and value['has_more']
        await host.call('aim_memory_put',{'namespace':'one','key':'host','value':'working'})
        assert len(await host.call('aim_memory_search',{'namespace':'one','query':'work'}))==1
        assert await host.call('aim_memory_search',{'namespace':'two','query':'work'})==[]
    asyncio.run(run())


def test_deferred_schema_budget_preserves_searchability():
    tools={f'server__t{i}':('server',types.Tool(name=f't{i}',description='x'*50000,inputSchema={'type':'object'})) for i in range(20)}
    result=gateway.visible_tools(tools,12000)
    assert 'aim_tools_search' in {t.name for t in result}
    assert 'aim_tools_call' in {t.name for t in result}
    assert sum(len(t.model_dump_json().encode()) for t in result)<12000
    assert not any(t.name.startswith('server__') for t in result)
    assert len(gateway.visible_tools(tools,0))==len(result)+20


def test_pagination_detects_loop():
    class Client:
        async def list_tools(self,cursor=None):return NS(tools=[],nextCursor='same')
    with pytest.raises(ValueError,match='repeated'):asyncio.run(gateway.pages(Client(),'list_tools','tools'))


def test_name_normalization_collision_and_length():
    a=gateway.namespaced('server','a.b');b=gateway.namespaced('server','a/b')
    assert a!=b and len(gateway.namespaced('server','x'*200))<=64


def test_gateway_corrupt_registry_visible(tmp_path,monkeypatch):
    monkeypatch.setattr(gateway,'ROOT',tmp_path);(tmp_path/'registry.json').write_text('{bad')
    with pytest.raises(ValueError):gateway.registry()


def test_agent_model_tool_model_roundtrip_and_export(tmp_path,monkeypatch):
    body=runner.validate({'model':'local-test','prompt':'Find the current UID'})
    record={};path=tmp_path/'runs'/('a'*32+'.json');payloads=[]
    class Session:
        async def list_tools(self):return NS(tools=[types.Tool(**host.TOOLS[3])])
        async def call_tool(self,name,args):
            assert name=='aim_host_status'
            result=await host.call(name,args)
            return types.CallToolResult(content=[types.TextContent(type='text',text=json.dumps(result))])
    async def complete(payload):
        payloads.append(payload)
        if len(payloads)==1:return {'choices':[{'message':{'tool_calls':[{'id':'uid1','type':'function','function':{'name':'aim_host_status','arguments':'{}'}}]},'finish_reason':'tool_calls'}]}
        assert payload['messages'][-1]['role']=='tool'
        assert 'uid' in payload['messages'][-1]['content']
        return {'choices':[{'message':{'content':'Verified the UID from host evidence.'},'finish_reason':'stop'}]}
    asyncio.run(runner.loop(body,Session(),complete,record,path))
    assert record['state']=='succeeded' and record['steps']==2
    assert list((tmp_path/'runs').glob('*step*'))
    monkeypatch.setattr(runner,'STATE',tmp_path)
    record.update(prompt=body['prompt']);runner.save(path,record)
    dest=tmp_path/'corpus.jsonl';result=runner.export_training(['a'*32,'a'*32],str(dest))
    assert result['examples']==1 and len(result['sha256'])==64
    assert len(json.loads(dest.read_text())['messages'])==2
    with pytest.raises(FileExistsError):runner.export_training(['a'*32],str(dest))


def test_context_compaction_keeps_tool_rounds_valid():
    first=[{'role':'system','content':'s'},{'role':'user','content':'task'}]
    round=[{'role':'assistant','content':'x'*5000,'tool_calls':[{}]},{'role':'tool','content':'y'*5000}]
    messages=runner.budget_messages(first+round+round,[],8192,1024)
    assert messages[:2]==first
    assert not any(m['role']=='tool' for m in messages[2:])

@pytest.mark.parametrize('body',[{}, {'model':'x','prompt':'p','max_steps':0},{'model':'x','prompt':'p','max_steps':True},{'model':'x','prompt':'p','max_tokens':30000}])
def test_agent_request_validation(body):
    with pytest.raises(ValueError):runner.validate(body)


def test_privileged_broker_preserves_long_json_output(tmp_path,monkeypatch):
    import importlib.machinery,importlib.util,socket,threading
    source=Path(__file__).parents[1]/'core/aim-os-v05/bin/aim-os-privileged-broker-v14'
    loader=importlib.machinery.SourceFileLoader('broker_v57_test',str(source))
    spec=importlib.util.spec_from_loader(loader.name,loader);broker=importlib.util.module_from_spec(spec);loader.exec_module(broker)
    helper=tmp_path/'helper';helper.write_text('#!/usr/bin/python3\nimport json\nprint(json.dumps({"output":"x"*24000}))\n');helper.chmod(0o755)
    monkeypatch.setattr(broker,'HELPER',str(helper))
    a,b=socket.socketpair();thread=threading.Thread(target=broker._handle,args=(a,os.geteuid()),daemon=True);thread.start()
    try:
        b.sendall(json.dumps({'argv':['runtime','status'],'timeout':5}).encode()+b'\n')
        output=[]
        with b.makefile('r') as stream:
            for line in stream:
                event=json.loads(line)
                if event['type']=='output':output.append(event['line'])
                if event['type']=='exit':
                    assert event['returncode']==0;break
        assert json.loads(''.join(output))['output']=='x'*24000
        assert all(len(line)<=8192 for line in output)
    finally:b.close();a.close();thread.join(timeout=5)

@pytest.mark.parametrize('raw',[b'[]',b'{bad',b'null'])
def test_extension_json_body_validation(raw):
    from fastapi import HTTPException
    class Request:
        async def stream(self):yield raw
    with pytest.raises(HTTPException) as result:asyncio.run(ext.request_object(Request()))
    assert result.value.status_code==400

def test_extension_body_size_limit():
    from fastapi import HTTPException
    class Request:
        async def stream(self):yield b'123456'
    with pytest.raises(HTTPException) as result:asyncio.run(ext.request_object(Request(),5))
    assert result.value.status_code==413
