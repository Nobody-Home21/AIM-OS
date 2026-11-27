"""Host execution and durable agent memory. No command/path/network allowlists."""
from __future__ import annotations
import asyncio, contextlib, os, signal, sqlite3, stat, tempfile, time
from pathlib import Path

STATE = Path(os.getenv('AIM_AGENT_STATE_ROOT', '/var/lib/aim-os/agent-workbench'))
try:
    from .agent_state_v58 import RunStore, barrier
except ImportError:
    from agent_state_v58 import RunStore, barrier

def tool(name, description, properties, required=()):
    return {'name': name, 'description': description,
            'inputSchema': {'type':'object','properties':properties,'required':list(required)}}

TOOLS = [
 tool('aim_host_exec', 'Execute any host program with argv boundaries; use /bin/bash -lc for shell syntax. Runs with gateway UID (root in trusted-full-access).',
      {'argv':{'type':'array','items':{'type':'string'},'minItems':1},'cwd':{'type':'string'},
       'timeout_seconds':{'type':'number','minimum':1,'maximum':3600},'output_bytes':{'type':'integer','minimum':1024,'maximum':1048576}}, ['argv']),
 tool('aim_host_read', 'Read a UTF-8 host file by absolute path, with byte offset and bounded output.',
      {'path':{'type':'string'},'offset':{'type':'integer','minimum':0},'limit':{'type':'integer','minimum':1,'maximum':1048576}}, ['path']),
 tool('aim_host_write', 'Atomically create or replace a UTF-8 host file at any absolute path.',
      {'path':{'type':'string'},'text':{'type':'string'}}, ['path','text']),
 tool('aim_host_status', 'Report actual UID, access profile and available host execution capabilities.', {}),
 tool('aim_memory_put', 'Persist an agent fact under a namespace and key. Explicit storage only.',
      {'namespace':{'type':'string'},'key':{'type':'string'},'value':{'type':'string'}}, ['namespace','key','value']),
 tool('aim_memory_search', 'Search durable agent memory by literal substring within a namespace.',
      {'namespace':{'type':'string'},'query':{'type':'string'},'limit':{'type':'integer','minimum':1,'maximum':100}}, ['namespace','query'])
]
NAMES = {t['name'] for t in TOOLS}

def number(args, key, default, low, high):
    value = args.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int,float)) or not low <= value <= high:
        raise ValueError(f'{key} must be between {low} and {high}')
    return value

def absolute(value):
    path = Path(value)
    if not path.is_absolute(): raise ValueError('Use an absolute path')
    return path

async def execute(args):
    argv = args.get('argv')
    if not isinstance(argv,list) or not argv or not all(isinstance(a,str) and '\0' not in a for a in argv):
        raise ValueError('argv must be a nonempty string array')
    timeout = number(args,'timeout_seconds',120,1,3600)
    limit = int(number(args,'output_bytes',65536,1024,1048576))
    cwd = str(absolute(args['cwd'])) if args.get('cwd') else None
    store=RunStore(STATE);owner=args.get('_aim_run_id')
    if owner is not None:store.path(owner)  # validate identity before creating a process
    if owner is not None and store.cancelled(owner):
        return {'uid':os.geteuid(),'returncode':None,'cancelled':True,'timed_out':False,'stdout':{'text':'','bytes':0,'truncated':False},'stderr':{'text':'','bytes':0,'truncated':False}}
    proc=await asyncio.create_subprocess_exec(*argv,cwd=cwd,stdout=asyncio.subprocess.PIPE,
                                             stderr=asyncio.subprocess.PIPE,start_new_session=True)
    streams=[{'buffer':bytearray(),'bytes':0},{'buffer':bytearray(),'bytes':0}]
    async def drain(stream,state):
        while True:
            chunk=await stream.read(16384)
            if not chunk:return
            state['bytes']+=len(chunk)
            if len(state['buffer'])<limit:state['buffer'].extend(chunk[:limit-len(state['buffer'])])
    outputs=[asyncio.create_task(drain(proc.stdout,streams[0])),asyncio.create_task(drain(proc.stderr,streams[1]))]
    wait=asyncio.create_task(proc.wait());deadline=time.monotonic()+timeout
    expired=cancelled=False
    try:
        while not (wait.done() and all(t.done() for t in outputs)):
            if owner is not None and store.cancelled(owner):cancelled=True;break
            if time.monotonic()>=deadline:expired=True;break
            await asyncio.sleep(min(.05,max(0,deadline-time.monotonic())))
    finally:
        # Also terminate descendants retaining pipes after their parent exits.
        if not (wait.done() and all(t.done() for t in outputs)):
            try:os.killpg(proc.pid,signal.SIGKILL)
            except ProcessLookupError:pass
        await proc.wait()
        try:await asyncio.wait_for(asyncio.gather(*outputs),1)
        except TimeoutError:
            for task in outputs:task.cancel()
        await asyncio.gather(wait,*outputs,return_exceptions=True)
    values=[{'text':bytes(state['buffer']).decode('utf8','replace'),'truncated':state['bytes']>limit,'bytes':state['bytes']} for state in streams]
    return {'uid':os.geteuid(),'returncode':proc.returncode,'timed_out':expired,'cancelled':cancelled,'stdout':values[0],'stderr':values[1]}

def memory(name,args):
    ns=args['namespace']
    if not isinstance(ns,str) or not 1<=len(ns)<=128: raise ValueError('namespace length must be 1..128')
    with barrier(STATE,blocking=False):
        STATE.mkdir(parents=True,exist_ok=True);STATE.chmod(0o700)
        with contextlib.closing(sqlite3.connect(STATE/'memory.sqlite3',timeout=15)) as db,db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('CREATE TABLE IF NOT EXISTS facts (namespace TEXT,key TEXT,value TEXT,updated REAL,PRIMARY KEY(namespace,key))')
            if name=='aim_memory_put':
                key,value=args['key'],args['value']
                if not isinstance(key,str) or not 1<=len(key)<=256 or not isinstance(value,str) or len(value.encode())>1048576:
                    raise ValueError('Invalid memory key/value')
                db.execute('INSERT INTO facts VALUES(?,?,?,?) ON CONFLICT(namespace,key) DO UPDATE SET value=excluded.value,updated=excluded.updated',(ns,key,value,time.time()))
                return {'stored':True,'namespace':ns,'key':key}
            query=args['query']; limit=int(number(args,'limit',20,1,100))
            if not isinstance(query,str): raise ValueError('query must be text')
            rows=db.execute('SELECT key,value,updated FROM facts WHERE namespace=? AND (instr(key,?)>0 OR instr(value,?)>0) ORDER BY updated DESC LIMIT ?',(ns,query,query,limit))
            return [{'key':r[0],'value':r[1],'updated':r[2]} for r in rows]

async def call(name,args):
    if name=='aim_host_exec': return await execute(args)
    if name=='aim_host_status': return {'uid':os.geteuid(),'profile':os.getenv('AIM_ACCESS_PROFILE','trusted-full-access'),'filesystem_root':'/','network':'unrestricted','root_active':os.geteuid()==0}
    if name=='aim_host_read':
        path=absolute(args['path']);offset=int(number(args,'offset',0,0,2**63-1));limit=int(number(args,'limit',65536,1,1048576))
        def read():
            fd=os.open(path,os.O_RDONLY|os.O_NONBLOCK|os.O_CLOEXEC)
            with os.fdopen(fd,'rb') as f:
                if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):raise ValueError('Use a regular file; stream/device reads belong in the timed command tool')
                f.seek(offset);raw=f.read(limit+1)
            return {'path':str(path),'offset':offset,'text':raw[:limit].decode('utf8','replace'),'has_more':len(raw)>limit,'next_offset':offset+min(len(raw),limit)}
        return await asyncio.to_thread(read)
    if name=='aim_host_write':
        path=absolute(args['path']);content=args['text']
        if not isinstance(content,str) or len(content.encode())>4*1024**2: raise ValueError('text must be UTF-8, at most 4 MiB')
        def write():
            path.parent.mkdir(parents=True,exist_ok=True)
            if path.exists() and not stat.S_ISREG(path.stat().st_mode):raise ValueError('Atomic replacement requires a regular file; use the command tool for devices or streams')
            fd,tmp=tempfile.mkstemp(prefix='.'+path.name+'.',dir=path.parent)
            try:
                with os.fdopen(fd,'w',encoding='utf8') as f: f.write(content);f.flush();os.fsync(f.fileno())
                if path.exists(): os.chmod(tmp,path.stat().st_mode & 0o777)
                os.replace(tmp,path)
            finally:
                Path(tmp).unlink(missing_ok=True)
            return {'written':str(path),'bytes':len(content.encode())}
        return await asyncio.to_thread(write)
    if name in {'aim_memory_put','aim_memory_search'}: return await asyncio.to_thread(memory,name,args)
    raise ValueError('Unknown host tool')
