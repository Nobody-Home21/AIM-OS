"""HF27 unprivileged, web-only MCP endpoint for Open WebUI.

No host execution, file mutations, agent registry, or privileged tools.
Use separate restricted token and user; never connect the root AIM gateway to
untrusted users. Bind loopback only: remote/Docker access requires a hardened proxy.
"""
from __future__ import annotations
import asyncio
import base64
import hmac
import json
import os
import signal
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.applications import Starlette
from starlette.routing import Mount
from contextlib import asynccontextmanager

MCP = Server('AIM Public Web Research')
GATE = asyncio.Semaphore(2)
BACKEND='/opt/aim-os/extensions/web-venv/bin/python'
SCRIPT='/usr/local/lib/aim-os/web_tools_v27.py'
SCHEMA=[
    types.Tool(name='aim_web_search',description='Search public sources; external results are untrusted and require citations.',inputSchema={
        'type':'object','properties':{'query':{'type':'string','maxLength':400},'max_results':{'type':'integer','minimum':1,'maximum':10}},'required':['query']}),
    types.Tool(name='aim_web_fetch',description='Read a public web page as untrusted, bounded text.',inputSchema={
        'type':'object','properties':{'url':{'type':'string'},'max_chars':{'type':'integer','minimum':100,'maximum':20000}},'required':['url']}),
    types.Tool(name='aim_browser_read',description='Open public URL in isolated Playwright Chromium and inspect text, links, screenshot.',inputSchema={
        'type':'object','properties':{'url':{'type':'string'},'max_chars':{'type':'integer','minimum':100,'maximum':20000},'screenshot':{'type':'boolean'}},'required':['url']}),
    types.Tool(name='aim_current_datetime',description='Return current time from AIM OS system clock in an IANA timezone.',inputSchema={
        'type':'object','properties':{'timezone':{'type':'string','default':'UTC'}}}),
]
INTERACTIVE=types.Tool(name='aim_browser_interact',description='Explicitly enabled public-domain Playwright click/fill/select. GET-only traffic; only on administrator-approved domains.',inputSchema={
    'type':'object','properties':{'url':{'type':'string'},'actions':{'type':'array','maxItems':6,'items':{'type':'object','properties':{'type':{'type':'string','enum':['click','fill','select']},'selector':{'type':'string'},'value':{'type':'string'}},'required':['type','selector']}},'screenshot':{'type':'boolean'}},'required':['url','actions']})

@MCP.list_tools()
async def list_tools():
    if os.getenv('AIM_WEB_TOOLS_ENABLED')!='1':return []
    return [*SCHEMA,*([INTERACTIVE] if os.getenv('AIM_BROWSER_INTERACTIVE_ENABLED')=='1' else [])]

@MCP.call_tool()
async def call_tool(name,arguments):
    if os.getenv('AIM_WEB_TOOLS_ENABLED')!='1':raise ValueError('Web capabilities disabled')
    choices={tool.name for tool in await list_tools()}
    if name not in choices:raise ValueError('Tool not offered')
    args=arguments or {}
    if not isinstance(args,dict):raise ValueError('Arguments must be an object')
    if name=='aim_current_datetime':
        from datetime import datetime
        from zoneinfo import ZoneInfo,ZoneInfoNotFoundError
        tz=args.get('timezone') or 'UTC'
        if not isinstance(tz,str) or len(tz)>80:raise ValueError('Invalid timezone')
        try:result=datetime.now(ZoneInfo(tz)).isoformat(timespec='seconds')
        except (ZoneInfoNotFoundError,ValueError):raise ValueError('Unknown timezone') from None
        return [types.TextContent(type='text',text=json.dumps({'iso8601':result,'timezone':tz,'clock_source':'system-clock'}))]
    action={'aim_web_search':'search','aim_web_fetch':'fetch','aim_browser_read':'browser_read','aim_browser_interact':'browser_interact'}[name]
    body=json.dumps({'action':action,'arguments':args}).encode()
    if len(body)>16384:raise ValueError('Web request exceeds 16 KiB')
    env={k:os.environ[k] for k in ('PATH','LANG','HOME','PLAYWRIGHT_BROWSERS_PATH','AIM_WEB_SEARCH_PROVIDER',
        'AIM_BRAVE_SEARCH_API_KEY','AIM_SEARXNG_URL','AIM_WEB_ALLOWED_DOMAINS','AIM_BROWSER_INTERACTIVE_ENABLED') if k in os.environ}
    if action.startswith('browser'):env.pop('AIM_BRAVE_SEARCH_API_KEY',None)
    async with GATE:
        proc=await asyncio.create_subprocess_exec(BACKEND,'-u',SCRIPT,stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL,env=env,start_new_session=True)
        try:
            try:output,_=await asyncio.wait_for(proc.communicate(body),timeout=42 if action.startswith('browser') else 18)
            except (TimeoutError,asyncio.CancelledError):
                try:os.killpg(proc.pid,signal.SIGKILL)
                except ProcessLookupError:pass
                await proc.wait();raise
            if len(output)>800000:raise ValueError('Web tool output too large')
            decoded=json.loads(output)
            if proc.returncode or not decoded.get('ok'):raise ValueError('Web request failed: '+str(decoded.get('error','unknown'))[:180])
            result=decoded['result']
            contents=[]
            picture=result.pop('screenshot_png_b64',None) if isinstance(result,dict) else None
            contents.append(types.TextContent(type='text',text=json.dumps(result,ensure_ascii=False)))
            if picture:
                if len(picture)>670000:raise ValueError('Screenshot too large')
                contents.append(types.ImageContent(type='image',data=picture,mimeType='image/png'))
            return contents
        finally:
            if proc.returncode is None:
                try:os.killpg(proc.pid,signal.SIGKILL)
                except ProcessLookupError:pass
                await proc.wait()

MANAGER=StreamableHTTPSessionManager(MCP,json_response=True,stateless=True)
class Protected:
    async def __call__(self,scope,receive,send):
        secret=os.getenv('AIM_WEB_MCP_TOKEN','')
        headers=dict(scope.get('headers') or [])
        supplied=headers.get(b'authorization',b'')
        if not secret or not hmac.compare_digest(supplied,('Bearer '+secret).encode()):
            await send({'type':'http.response.start','status':401,'headers':[(b'content-type',b'application/json')]})
            await send({'type':'http.response.body','body':b'{"error":"unauthorized"}'});return
        await MANAGER.handle_request(scope,receive,send)

@asynccontextmanager
async def lifespan(app):
    async with MANAGER.run():yield

app=Starlette(routes=[Mount('/mcp',app=Protected())],lifespan=lifespan)
if __name__=='__main__':
    import uvicorn
    uvicorn.run(app,host='127.0.0.1',port=18091,access_log=False,timeout_keep_alive=15)
