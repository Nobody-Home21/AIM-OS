"""Root tool/MCP execution on an explicitly named Collaborator over signed mTLS."""
from __future__ import annotations
import asyncio, hashlib, json, os
from pathlib import Path
import httpx
try:from . import role_policy_v59 as policy
except ImportError:import role_policy_v59 as policy

def encoded(body):return json.dumps(body,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()

async def local_request(path,body):
    env=policy.read_env();token=env.get('AIM_ADMIN_KEY','')
    if not token:raise ValueError('Orchestrator administrator credential is unavailable to the root gateway')
    async with httpx.AsyncClient(timeout=150,trust_env=False) as client:
        result=await client.post('http://127.0.0.1:'+env.get('AIM_COORDINATOR_PORT','7800')+path,
                                 headers={'Authorization':'Bearer '+token},json=body)
        result.raise_for_status();return result.json()

class RemoteMCP:
    """Matches the SDK interface used by the shared gateway. Each call is scoped.

    Long-lived upstream interactive sessions are not retained across requests,
    matching the existing gateway's reconnect-per-tool-call lifecycle.
    """
    def __init__(self,row):self.row=row;self._aim_capabilities=None
    async def operation(self,method,params=None):
        return await local_request('/aim/v59/cluster/workers/'+self.row['node_id']+'/tools',
            {'kind':'mcp','server_id':self.row['id'],'method':method,'params':params or {},'resolved_env':{k:os.environ[v] for k,v in (self.row.get('env_refs') or {}).items() if v in os.environ}})
    async def initialize(self):
        from mcp import types
        result=types.InitializeResult.model_validate(await self.operation('initialize'))
        self._aim_capabilities=result.capabilities;return result
    async def list_tools(self,cursor=None):
        from mcp import types
        return types.ListToolsResult.model_validate(await self.operation('list_tools',{'cursor':cursor}))
    async def list_resources(self,cursor=None):
        from mcp import types
        return types.ListResourcesResult.model_validate(await self.operation('list_resources',{'cursor':cursor}))
    async def list_prompts(self,cursor=None):
        from mcp import types
        return types.ListPromptsResult.model_validate(await self.operation('list_prompts',{'cursor':cursor}))
    async def list_resource_templates(self,cursor=None):
        from mcp import types
        return types.ListResourceTemplatesResult.model_validate(await self.operation('list_resource_templates',{'cursor':cursor}))
    async def call_tool(self,name,arguments=None,**kwargs):
        from mcp import types
        return types.CallToolResult.model_validate(await self.operation('call_tool',{'name':name,'arguments':arguments or {}}))
    async def read_resource(self,uri):
        from mcp import types
        return types.ReadResourceResult.model_validate(await self.operation('read_resource',{'uri':str(uri)}))
    async def get_prompt(self,name,arguments=None):
        from mcp import types
        return types.GetPromptResult.model_validate(await self.operation('get_prompt',{'name':name,'arguments':arguments or {}}))

async def execute_local(body):
    if body.get('kind')=='host':
        try:from .host_tools_v57 import call
        except ImportError:from host_tools_v57 import call
        if body.get('tool') not in {'aim_host_exec','aim_host_read','aim_host_write','aim_host_status'}:
            raise ValueError('Unsupported worker host tool')
        return await call(body['tool'],body.get('arguments') or {})
    if body.get('kind')!='mcp':raise ValueError('Unsupported worker tool operation')
    # Import only at execution time; workers install the SDK without a gateway or UI.
    from mcp import ClientSession,StdioServerParameters,types
    from mcp.client.stdio import stdio_client
    row=body['server'];method=body['method'];params=body.get('params') or {}
    methods={'list_tools','list_resources','list_resource_templates','list_prompts','call_tool','read_resource','get_prompt','initialize'}
    if method not in methods:raise ValueError('Unsupported MCP method')
    if row.get('transport')!='stdio':raise ValueError('Collaborator MCP servers must use stdio; use external for HTTP servers')
    async def roots(_):return types.ListRootsResult(roots=[types.Root(uri=types.AnyUrl('file:///'),name='AIM Collaborator filesystem')])
    env={k:os.environ[k] for k in ('PATH','HOME','LANG') if k in os.environ};env.update(row.get('resolved_env') or {})
    settings=StdioServerParameters(command=row['command'],args=row.get('args',[]),cwd=row.get('cwd'),env=env)
    async with asyncio.timeout(min(120,float(row.get('timeout_seconds',30)))):
        async with stdio_client(settings) as (read,write):
            async with ClientSession(read,write,list_roots_callback=roots) as client:
                initialized=await client.initialize()
                if method=='initialize':return initialized.model_dump(mode='json',exclude_none=True)
                # Paginated cursors can be session-bound. Collect the whole catalog
                # inside this session and return one bounded response to the gateway.
                if method.startswith('list_'):
                    if params.get('cursor'):raise ValueError('Remote catalogs do not accept a detached session cursor')
                    field={'list_tools':'tools','list_resources':'resources','list_resource_templates':'resourceTemplates','list_prompts':'prompts'}[method]
                    values=[];cursor=None;seen=set()
                    for _ in range(256):
                        result=await getattr(client,method)(cursor=cursor)
                        values.extend(v.model_dump(mode='json',exclude_none=True) for v in getattr(result,field))
                        cursor=result.nextCursor
                        if not cursor:return {field:values}
                        if cursor in seen:raise ValueError('Repeated upstream catalog cursor')
                        seen.add(cursor)
                    raise ValueError('Remote catalog exceeds pagination limit')
                result=await getattr(client,method)(**params)
                return result.model_dump(mode='json',exclude_none=True)

def main():
    import sys
    raw=sys.stdin.buffer.read(384*1024+1)
    if len(raw)>384*1024:raise ValueError('Worker tool request exceeds limit')
    body=json.loads(raw);policy.check_dispatch()
    result=asyncio.run(execute_local(body));raw=json.dumps(result,ensure_ascii=False)
    if len(raw.encode())>16*1024**2:raise ValueError('Worker tool response exceeds 16 MiB; retrieve a smaller result')
    print(raw)

if __name__=='__main__':
    import sys
    try:main()
    except Exception as exc:
        # Do not echo request arguments, environment values or credentials.
        print(json.dumps({'isError':True,'error':type(exc).__name__+': '+str(exc)[:400]}));raise SystemExit(2)
