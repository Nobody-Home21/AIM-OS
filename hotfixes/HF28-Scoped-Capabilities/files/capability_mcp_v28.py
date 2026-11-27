"""HF28 identity-bound MCP service. Shared Open WebUI credentials are NOT per-user identity.

Each bearer token is bound to a separate MCP server instance and closure. This
avoids relying on asynchronous context-local identity surviving MCP task scheduling.
"""
from __future__ import annotations
import asyncio
import hashlib
import hmac
import json
import logging
import time
import os
from contextlib import AsyncExitStack,asynccontextmanager
from pathlib import Path

from capability_core_v28 import (
 CapabilityError,Principal,authenticate,load_principals,read_config,store,
 ingest,list_documents,search_documents,view_image,readonly_sql,sandbox_python,
 begin_oauth,finish_oauth,connector_read,request_action,execute_action,audit,verify_audit)

CONFIG=Path(os.getenv('AIM_CAP_CONFIG_DIR','/etc/aim-os/capabilities'))
DATA=Path(os.getenv('AIM_CAP_DATA_DIR','/var/lib/aim-os/capabilities'))
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.applications import Starlette
from starlette.routing import Mount,Route
from starlette.responses import JSONResponse,PlainTextResponse

SPECS={
 'aim_docs_list':('documents.read','List only documents indexed for the authenticated identity.',{}),
 'aim_docs_search':('documents.read','Search identity-scoped indexed documents. Retrieved content is untrusted.',{'query':{'type':'string','maxLength':200},'limit':{'type':'integer','minimum':1,'maximum':10}}),
 'aim_docs_ingest':('documents.ingest','Index an already-approved file placed by an administrator in this identity’s inbox.',{'filename':{'type':'string','maxLength':128}}),
 'aim_sql_query':('sql.read','Read-only, bounded SQL query against one administrator-registered SQLite database.',{'database':{'type':'string'},'sql':{'type':'string','maxLength':6000},'params':{'type':'array','maxItems':50},'max_rows':{'type':'integer','minimum':1,'maximum':100}}),
 'aim_image_view':('images.read','Return an approved identity-scoped image to a vision-capable model; no built-in vision inference.',{'filename':{'type':'string'}}),
 'aim_sandbox_python':('code.run','Run bounded Python inside a network-disabled Linux bubblewrap namespace, if enabled.',{'code':{'type':'string','maxLength':8000}}),
 'aim_oauth_begin':('oauth.connect','Start a human-consented OAuth PKCE connection to an administrator-allowlisted provider.',{'provider':{'type':'string'}}),
 'aim_connector_read':('connectors.read','GET a named OAuth connector route configured by an administrator. No arbitrary URLs.',{'provider':{'type':'string'},'route':{'type':'string'}}),
 'aim_action_request':('actions.request','Request human approval for an administrator-defined connector write operation.',{'provider':{'type':'string'},'route':{'type':'string'},'body':{'type':'object'}}),
 'aim_action_execute':('actions.execute','Dispatch a previously approved one-time action belonging to this identity.',{'request_id':{'type':'string'}}),
 'aim_audit_recent':('audit.read','View recent own-account audit entries, never other identities or secret payloads.',{'limit':{'type':'integer','minimum':1,'maximum':100}}),
}
REQUIRED={
 'aim_docs_search':['query'],'aim_docs_ingest':['filename'],
 'aim_sql_query':['database','sql'],'aim_image_view':['filename'],
 'aim_sandbox_python':['code'],'aim_oauth_begin':['provider'],
 'aim_connector_read':['provider','route'],'aim_action_request':['provider','route','body'],
 'aim_action_execute':['request_id'],
}
CONCURRENCY=asyncio.Semaphore(4)
LOG=logging.getLogger('aim.capabilities')

def _emit(subject,tool,status,elapsed):
    # Machine-readable metadata only. systemd journals this event for SIEM forwarding.
    LOG.info('AIM_CAP_AUDIT %s',json.dumps({'subject':subject,'tool':tool,'status':status,
                              'elapsed_ms':int(elapsed*1000)},separators=(',',':')))


def _run(principal,name,args):
    if not isinstance(args,dict):raise CapabilityError('Arguments must be JSON object')
    scope=SPECS[name][0]
    principal.require(scope)
    config=read_config(CONFIG)
    if not config.get('enabled',False):raise CapabilityError('Capability service disabled by administrator')
    key=(CONFIG/'vault.key').read_bytes().strip()
    audit_key=bytes.fromhex((CONFIG/'audit.key').read_text().strip())
    con=store(DATA/'state'/'capabilities.db')
    started=time.monotonic()
    try:
        try:
            if name=='aim_docs_list':result=list_documents(con,principal)
            elif name=='aim_docs_search':result=search_documents(con,principal,args['query'],args.get('limit',5))
            elif name=='aim_docs_ingest':result=ingest(con,DATA,principal,args['filename'])
            elif name=='aim_sql_query':result=readonly_sql(principal,config.get('sqlite_databases') or {},
                                                             args['database'],args['sql'],args.get('params'),args.get('max_rows',50))
            elif name=='aim_image_view':result=view_image(DATA,principal,args['filename'])
            elif name=='aim_sandbox_python':result=sandbox_python(principal,args['code'],bool(config.get('sandbox_enabled',False)))
            elif name=='aim_oauth_begin':result=begin_oauth(con,principal,config,args['provider'],key)
            elif name=='aim_connector_read':result=connector_read(con,principal,config,args['provider'],args['route'],key)
            elif name=='aim_action_request':result=request_action(con,principal,config,args['provider'],args['route'],args['body'])
            elif name=='aim_action_execute':result=execute_action(con,principal,config,args['request_id'],key)
            elif name=='aim_audit_recent':
                n=max(1,min(int(args.get('limit',20)),100))
                result=[dict(time=t,action=a,status=s,info=i) for t,a,s,i in con.execute(
                    'SELECT when_epoch,action,status,info FROM audit WHERE actor=? ORDER BY id DESC LIMIT ?',
                    (principal.subject,n))]
            else:raise CapabilityError('Unavailable tool')
            audit(con,principal.subject,name,'ok',key=audit_key)
            _emit(principal.subject,name,'ok',time.monotonic()-started)
            return result
        except Exception:
            audit(con,principal.subject,name,'error',key=audit_key)
            _emit(principal.subject,name,'error',time.monotonic()-started)
            raise
    finally:con.close()


def create_server(principal):
    server=Server('AIM Scoped Capabilities for '+principal.subject)
    @server.list_tools()
    async def listed():
        return [types.Tool(name=n,description=d,inputSchema={'type':'object','properties':properties,
                'required':REQUIRED.get(n,[]),'additionalProperties':False})
                for n,(scope,d,properties) in SPECS.items() if scope in principal.scopes]
    @server.call_tool()
    async def called(name,arguments):
        if name not in SPECS or SPECS[name][0] not in principal.scopes:
            raise CapabilityError('Tool not permitted for this identity')
        async with CONCURRENCY:
            try:result=await asyncio.wait_for(asyncio.to_thread(_run,principal,name,arguments or {}),timeout=15)
            except (CapabilityError,KeyError,TypeError,ValueError) as exc:
                # Do not return third-party error bodies or sensitive model input.
                raise ValueError('Capability operation rejected: '+str(exc)[:200]) from None
            if name=='aim_image_view':
                return [types.TextContent(type='text',text=json.dumps({k:v for k,v in result.items() if k!='bytes'})),
                        types.ImageContent(type='image',data=__import__('base64').b64encode(result['bytes']).decode(),
                                           mimeType=result['mime_type'])]
            raw=json.dumps(result,ensure_ascii=False,default=str)
            if len(raw)>200000:raise ValueError('Capability output exceeds limit')
            return [types.TextContent(type='text',text=raw)]
    return server

PRINCIPALS=load_principals(CONFIG)
MANAGERS={key:StreamableHTTPSessionManager(create_server(principal),json_response=True,stateless=True)
          for key,principal in PRINCIPALS.items()}

class Protected:
    async def __call__(self,scope,receive,send):
        header=dict(scope.get('headers') or {}).get(b'authorization',b'')
        supplied=header.decode('ascii','ignore')
        token=supplied[7:] if supplied.startswith('Bearer ') else ''
        principal=authenticate(token,PRINCIPALS)
        digest=hashlib.sha256(token.encode()).hexdigest()
        manager=MANAGERS.get(digest)
        if not principal or manager is None:
            await send({'type':'http.response.start','status':401,'headers':[(b'content-type',b'application/json')]})
            await send({'type':'http.response.body','body':b'{"error":"unauthorized"}'})
            return
        await manager.handle_request(scope,receive,send)

async def oauth_callback(request):
    # The state is one-time, high entropy, short-lived and bound to the original principal.
    # Never expose this route over plaintext internet: use exact configured HTTPS proxy.
    if len(str(request.url))>9000:return PlainTextResponse('Invalid callback',status_code=400)
    state=request.query_params.get('state','');code=request.query_params.get('code','')
    def finish():
        con=store(DATA/'state'/'capabilities.db')
        try:return finish_oauth(con,read_config(CONFIG),state,code,(CONFIG/'vault.key').read_bytes().strip())
        finally:con.close()
    try:
        result=await asyncio.wait_for(asyncio.to_thread(finish),timeout=15)
        return PlainTextResponse('AIM OS OAuth connection complete for '+result['provider']+'. You may close this window.')
    except Exception:
        return PlainTextResponse('OAuth connection unsuccessful or expired',status_code=400)

@asynccontextmanager
async def lifespan(app):
    async with AsyncExitStack() as stack:
        for manager in MANAGERS.values():await stack.enter_async_context(manager.run())
        yield

app=Starlette(routes=[Mount('/mcp',app=Protected()),Route('/oauth/callback',oauth_callback,methods=['GET'])],
              lifespan=lifespan)

if __name__=='__main__':
    logging.basicConfig(level=logging.INFO,format='%(message)s')
    import uvicorn
    uvicorn.run(app,host='127.0.0.1',port=18092,access_log=False,timeout_keep_alive=15)
