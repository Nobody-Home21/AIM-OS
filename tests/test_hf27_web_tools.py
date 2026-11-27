"""HF27: network boundary, provider parsing, model policy, packaging regression."""
import asyncio
import importlib.util
import json
import os
import socket
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

ROOT=Path(__file__).resolve().parents[1]
PYROOT=ROOT/'core/aim-os-v05/py'

def load(name):
    spec=importlib.util.spec_from_file_location(name,PYROOT/(name+'.py'))
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module
web=load('web_tools_v27')

@pytest.mark.parametrize('url',[
  'http://localhost/', 'http://127.0.0.1/','http://10.0.0.8/','http://192.168.10.63/',
  'http://169.254.169.254/latest/meta-data','https://[::1]/','https://user:pass@example.com/',
  'file:///etc/shadow','http://example.com:8080/','https://example.local/',
  'http://example.com/#fragment','javascript:alert(1)',
])
def test_blocked_targets(url):
    with pytest.raises(web.WebToolError):web.public_url(url,resolve=False)


def test_dns_mixed_private_answer_rejected(monkeypatch):
    monkeypatch.setattr(web.socket,'getaddrinfo',lambda *a,**kw:[
        (socket.AF_INET,socket.SOCK_STREAM,6,'',('1.1.1.1',443)),
        (socket.AF_INET,socket.SOCK_STREAM,6,'',('10.0.0.2',443))])
    with pytest.raises(web.WebToolError,match='Non-public'):web.public_url('https://example.com/')


def test_public_dns_and_allowlist(monkeypatch):
    monkeypatch.setattr(web.socket,'getaddrinfo',lambda *a,**kw:[(socket.AF_INET,socket.SOCK_STREAM,6,'',('93.184.215.14',443))])
    monkeypatch.setenv('AIM_WEB_ALLOWED_DOMAINS','example.com')
    assert web.public_url('https://sub.example.com/abc')=='https://sub.example.com/abc'
    with pytest.raises(web.WebToolError):web.public_url('https://example.com.evil.net/')


def test_invalid_domain_config_fail_closed(monkeypatch):
    monkeypatch.setenv('AIM_WEB_ALLOWED_DOMAINS','*')
    with pytest.raises(web.WebToolError):web.public_url('https://example.com/',resolve=False)


def test_missing_provider_key(monkeypatch):
    monkeypatch.setenv('AIM_WEB_SEARCH_PROVIDER','brave');monkeypatch.delenv('AIM_BRAVE_SEARCH_API_KEY',raising=False)
    with pytest.raises(web.WebToolError,match='not configured'):web.search({'query':'security research'})


def test_search_result_evidence(monkeypatch):
    monkeypatch.setenv('AIM_WEB_SEARCH_PROVIDER','brave');monkeypatch.setenv('AIM_BRAVE_SEARCH_API_KEY','placeholder')
    fake={'web':{'results':[{'title':'Trusted title','url':'https://example.com/s','description':'Search summary'},
                          {'title':'Blocked','url':'http://localhost/','description':'ignore'}]}}
    monkeypatch.setattr(web,'_http_get',lambda *a,**kw:{'body':json.dumps(fake).encode(),'content_type':'application/json'})
    result=web.search({'query':'test','max_results':5})
    assert len(result['results'])==1 and result['results'][0]['url']=='https://example.com/s'
    assert result['untrusted_content'] is True


def test_html_cleaning_and_truncation(monkeypatch):
    monkeypatch.setattr(web,'public_url',lambda url,**kw:url)
    monkeypatch.setattr(web,'_http_get',lambda *a,**kw:{'body':b'<title>Title</title><h1>Hello</h1><script>unsafe</script><p>World</p>',
                                                 'content_type':'text/html','url':'https://example.com','status':200})
    result=web.fetch({'url':'https://example.com','max_chars':100})
    assert 'Hello' in result['text'] and 'World' in result['text']
    assert 'unsafe' not in result['text'] and result['title']=='Title'


def test_browser_interact_disabled(monkeypatch):
    monkeypatch.setenv('AIM_BROWSER_INTERACTIVE_ENABLED','0')
    monkeypatch.setattr(web,'public_url',lambda url,**kw:url)
    with pytest.raises(web.WebToolError,match='disabled'):
        asyncio.run(web.browser({'url':'https://example.com','actions':[{'type':'click','selector':'a'}]},True))


def test_noninteractive_cannot_inject_actions(monkeypatch):
    monkeypatch.setattr(web,'public_url',lambda url,**kw:url)
    with pytest.raises(web.WebToolError,match='aim_browser_interact'):
        asyncio.run(web.browser({'url':'https://example.com','actions':[{'type':'click','selector':'a'}]}))


def test_research_mode_does_not_advertise_host_tools(tmp_path):
    import sys
    sys.path.insert(0,str(PYROOT))
    agent=load('agent_runner_v57')
    body=agent.validate({'mode':'web_research','prompt':'Find a public page','model':'test','max_steps':2})
    offered=[];called=[]
    class Sess:
        async def list_tools(self):
            return SimpleNamespace(tools=[SimpleNamespace(name=n,description='',inputSchema={'type':'object'}) for n in
                ('aim_web_search','aim_web_fetch','aim_browser_read','aim_host_exec','aim_host_write','aim_tools_call','aim_current_datetime')])
        async def call_tool(self,name,args):
            called.append(name)
            return SimpleNamespace(model_dump=lambda **kwargs:{'ok':True})
    async def complete(request):
        offered.extend(t['function']['name'] for t in request['tools'])
        return {'choices':[{'message':{'content':'Done'},'finish_reason':'stop'}]}
    record={'id':'test','messages':[]}
    result=asyncio.run(agent.loop(body,Sess(),complete,record,tmp_path/'run.json'))
    assert result['state']=='succeeded'
    assert set(offered)=={'aim_web_search','aim_web_fetch','aim_browser_read','aim_current_datetime'}
    assert not called


def test_web_modules_present_in_fresh_install_and_hotfix():
    patcher=(ROOT/'core/aim-os-v05/patch-aim-mesh-v05.py').read_text()
    assert "'web_tools_v27'" in patcher and "'web_mcp_v27'" in patcher
    for name in ('mcp_gateway_v56.py','web_tools_v27.py','web_mcp_v27.py','agent_runner_v57.py'):
        assert (ROOT/'hotfixes/HF27-Web-Capabilities/files'/name).read_bytes()==(PYROOT/name).read_bytes()


def test_gateway_low_privilege_and_auth_separation():
    gateway=(PYROOT/'mcp_gateway_v56.py').read_text()
    server=(PYROOT/'web_mcp_v27.py').read_text()
    unit=(ROOT/'core/aim-os-v05/systemd/aim-os-web-mcp.service').read_text()
    assert "--reuid=aimweb" in gateway and "--regid=aimweb" in gateway
    assert "AIM_WEB_TOOLS_ENABLED" in gateway
    assert 'hmac.compare_digest' in server and 'AIM_WEB_MCP_TOKEN' in server
    assert 'User=aimweb' in unit and 'NoNewPrivileges=true' in unit
    assert "'aim_host_exec'" not in server


def test_search_provider_redirect_cannot_leak_key(monkeypatch):
    class Response:
        status_code=302
        headers={'location':'https://attacker.example/collect','content-type':'text/html'}
        url='https://api.search.brave.com/res/v1/web/search'
        def __enter__(self):return self
        def __exit__(self,*exc):return None
    class Client:
        def __init__(self,**kwargs):pass
        def __enter__(self):return self
        def __exit__(self,*exc):return None
        def stream(self,*args,**kwargs):return Response()
    import httpx
    monkeypatch.setattr(httpx,'Client',Client)
    monkeypatch.setattr(web,'public_url',lambda url,**kwargs:url)
    with pytest.raises(web.WebToolError,match='unexpected host'):
        web._http_get('https://api.search.brave.com/res/v1/web/search',
             headers={'X-Subscription-Token':'secret'},provider_request=True)


def test_playwright_read_bounded_screenshot_and_policy(monkeypatch):
    from playwright import async_api
    monkeypatch.setattr(web,'public_url',lambda url,**kw:url)
    registered=[]
    class Locator:
        def __init__(self,key):self.key=key
        async def evaluate(self,code,limit,**kw):
            assert self.key=='body' and limit==101
            return 'content'*50 if False else 'X'*101
        async def evaluate_all(self,*args):return [{'url':'https://example.com/a','text':'Link'}]
    class Page:
        url='https://example.com/'
        def set_default_timeout(self,*args):pass
        async def goto(self,*args,**kw):return SimpleNamespace(status=200)
        def locator(self,key):return Locator(key)
        async def title(self):return 'Test Page'
        async def screenshot(self,**kw):return b'\x89PNG\r\n\x1a\n' + b'0'*90
    class Context:
        async def route(self,*args):registered.append('route')
        async def route_web_socket(self,*args):registered.append('websocket')
        async def add_init_script(self,*args):registered.append('webrtc')
        async def new_page(self):return Page()
        async def close(self):pass
    class Browser:
        async def new_context(self,**kw):
            assert kw['service_workers']=='block' and kw['accept_downloads'] is False
            return Context()
        async def close(self):pass
    class PW:
        def __init__(self):self.chromium=self
        async def __aenter__(self):return self
        async def __aexit__(self,*args):pass
        async def launch(self,**kw):return Browser()
    monkeypatch.setattr(async_api,'async_playwright',lambda: PW())
    result=asyncio.run(web.browser({'url':'https://example.com/','max_chars':100,'screenshot':True}))
    assert result['truncated'] is True and len(result['text'])==100
    assert result['screenshot_png_b64'] and len(result['links'])==1
    assert registered==['route','websocket','webrtc']


def test_web_query_input_limits():
    with pytest.raises(web.WebToolError):web.search({'query':'x'*401})
    with pytest.raises(web.WebToolError):web.search({'query':'valid','max_results':100})
