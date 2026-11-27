import asyncio,json,os,socket,subprocess,sys,time
from pathlib import Path
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from aim_mesh.extensions_v56 import Registry

def port():
 with socket.socket() as s:s.bind(('127.0.0.1',0));return s.getsockname()[1]
def wait(url,proc):
 deadline=time.monotonic()+12
 while time.monotonic()<deadline:
  if proc.poll() is not None:raise AssertionError('MCP process exited')
  try:httpx.get(url,timeout=.2,trust_env=False);return
  except httpx.TransportError:time.sleep(.05)
 raise AssertionError('MCP service failed to start')
def test_real_authenticated_gateway_stdio_skills_and_http(tmp_path):
 reg=Registry(tmp_path/'registry');skill=reg.skill('instructions',{'markdown':'# Verified instructions'},0)
 echo=tmp_path/'echo.py';echo.write_text('from mcp.server.fastmcp import FastMCP,Context\nm=FastMCP("echo")\n@m.tool()\ndef echo(text:str)->str:return text\n@m.tool()\nasync def roots(ctx:Context)->str:\n return str((await ctx.session.list_roots()).roots[0].uri)\n@m.resource("info://status")\ndef status()->str:return "upstream-resource"\n@m.resource("info://items/{id}")\ndef item(id:str)->str:return "item-"+id\n@m.prompt()\ndef greeting(name:str)->str:return "Hello "+name\nm.run(transport="stdio")\n')
 reg.commit('servers','local',{'id':'local','enabled':True,'transport':'stdio','command':sys.executable,'args':[str(echo)]},1)
 upstream_port=port();upstream=tmp_path/'upstream.py';upstream.write_text(f'from mcp.server.fastmcp import FastMCP\nm=FastMCP("upstream",host="127.0.0.1",port={upstream_port},stateless_http=True)\n@m.tool()\ndef double(value:int)->int:return value*2\nm.run(transport="streamable-http")\n')
 log=tmp_path/'logs';output=log.open('wb');up=subprocess.Popen([sys.executable,str(upstream)],stdout=output,stderr=output)
 wait(f'http://127.0.0.1:{upstream_port}/mcp',up)
 reg.commit('servers','remote',{'id':'remote','enabled':True,'transport':'http','url':f'http://127.0.0.1:{upstream_port}/mcp'},2)
 gateway_port=port();root=Path(__file__).parents[1]/'core/aim-os-v05/py/mcp_gateway_v56.py';env={**os.environ,'AIM_EXTENSIONS_ROOT':str(reg.root),'AIM_MCP_GATEWAY_TOKEN':'test-secret','AIM_MCP_PORT':str(gateway_port)}
 gw=subprocess.Popen([sys.executable,str(root)],stdout=output,stderr=output,env=env)
 url=f'http://127.0.0.1:{gateway_port}/mcp/'
 try:
  wait(url,gw)
  assert httpx.post(url,json={},timeout=2,trust_env=False).status_code==401
  async def run():
   async with httpx.AsyncClient(headers={'Authorization':'Bearer test-secret'},timeout=10,follow_redirects=True,trust_env=False) as client:
    async with streamable_http_client(url,http_client=client) as (read,write,_):
     async with ClientSession(read,write) as session:
      await session.initialize();tools=await session.list_tools();names={t.name for t in tools.tools};assert {'local__echo','remote__double','aim_skills_get'}<=names
      result=await session.call_tool('local__echo',{'text':'roundtrip'});assert not result.isError and any('roundtrip' in c.text for c in result.content if hasattr(c,'text'))
      result=await session.call_tool('local__roots',{});assert not result.isError and 'file:///' in result.content[0].text
      result=await session.call_tool('remote__double',{'value':6});assert not result.isError and any('12' in c.text for c in result.content if hasattr(c,'text'))
      result=await session.call_tool('aim_skills_get',{'id':'instructions'});assert not result.isError and result.content[0].text=='# Verified instructions'
      result=await session.call_tool('aim_skills_get',{'id':'instructions','file':'../../../../etc/passwd'});assert result.isError
      resources=await session.list_resources();assert len(resources.resources)>=2
      target=next(r.uri for r in resources.resources if 'aim-mcp' in str(r.uri))
      result=await session.read_resource(target);assert result.contents[0].text=='upstream-resource'
      templates=await session.list_resource_templates();assert len(templates.resourceTemplates)==1
      uri=templates.resourceTemplates[0].uriTemplate.replace('{id}','42')
      result=await session.read_resource(uri);assert result.contents[0].text=='item-42'
      prompts=await session.list_prompts();assert 'local__greeting' in {p.name for p in prompts.prompts}
      result=await session.get_prompt('local__greeting',arguments={'name':'operator'});assert 'Hello operator' in result.messages[0].content.text
      result=await session.call_tool('aim_tools_search',{'query':'echo'});assert 'local__echo' in result.content[0].text
      result=await session.call_tool('aim_tools_call',{'name':'local__echo','arguments':{'text':'deferred-call'}});assert 'deferred-call' in result.content[0].text
      result=await session.call_tool('aim_host_exec',{'argv':[sys.executable,'-c','import os;print(os.geteuid())']});assert not result.isError
      assert str(os.geteuid()) in result.content[0].text

  asyncio.run(run())
 finally:
  for p in [gw,up]:
   p.terminate()
   try:p.wait(timeout=5)
   except subprocess.TimeoutExpired:p.kill();p.wait()
  output.close()
