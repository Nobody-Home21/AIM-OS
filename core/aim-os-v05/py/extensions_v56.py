"""Versioned shared MCP/Skill registry with guarded writes and safe bundles."""
from __future__ import annotations
import asyncio,base64,copy,hashlib,io,json,re,stat,threading,zipfile,contextlib,fcntl,math
from pathlib import Path,PurePosixPath
from urllib.parse import urlparse
from fastapi import Request,HTTPException
from .worker_safety_v56 import atomic
from .privileged_client_v14 import run_helper
ROOT=Path('/var/lib/aim-os/extensions')
def safe_id(value):
 if not isinstance(value,str) or not re.fullmatch('[a-z][a-z0-9-]{0,47}',value):raise ValueError('ID must use 1–48 lowercase letters, numbers or hyphens')
 return value
def server_definition(body):
 d=copy.deepcopy(body);safe_id(d.get('id'));transport=d.get('transport','stdio')
 location=d.get('execution_location','external' if transport=='http' else 'orchestrator')
 if location not in {'orchestrator','collaborator','external'}:raise ValueError('Invalid execution_location')
 if location=='collaborator':
  if transport!='stdio' or not re.fullmatch('[A-Za-z0-9_.:-]{1,128}',str(d.get('node_id',''))):raise ValueError('Collaborator stdio MCP requires an explicit node_id')
 elif d.get('node_id'):raise ValueError('node_id is only valid for Collaborator execution')
 if location=='external' and transport!='http':raise ValueError('External MCP requires HTTP transport')
 d['execution_location']=location
 if transport not in {'stdio','http'}:raise ValueError('transport must be stdio or http')
 if 'enabled' in d and not isinstance(d['enabled'],bool):raise ValueError('enabled must be a boolean')
 d['enabled']=d.get('enabled',True);d['transport']=transport
 if 'timeout_seconds' in d:
  value=d['timeout_seconds']
  if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or not 2<=value<=120:raise ValueError('timeout_seconds must be between 2 and 120')
 if 'cwd' in d and (not isinstance(d['cwd'],str) or not Path(d['cwd']).is_absolute() or any(c in d['cwd'] for c in '\0\r\n')):raise ValueError('cwd must be an absolute path')
 if transport=='stdio':
  if not isinstance(d.get('command'),str) or not d['command'].strip() or any(c in d['command'] for c in '\n\r\0'):raise ValueError('stdio command is required')
  if not isinstance(d.get('args',[]),list) or not all(isinstance(v,str) and '\0' not in v for v in d.get('args',[])):raise ValueError('args must be a string array')
 else:
  p=urlparse(str(d.get('url') or ''))
  if p.scheme not in {'http','https'} or not p.hostname or p.username or p.password or p.fragment:raise ValueError('HTTP endpoint must be an http(s) URL without credentials or fragment')
 for field in ('env_refs','header_env'):
  values=d.get(field) or {}
  if not isinstance(values,dict) or not all(re.fullmatch('[A-Za-z_][A-Za-z0-9_]*',str(v)) for v in values.values()):raise ValueError(field+' must reference environment variable names')
 install=d.get('install')
 if install:
  if not isinstance(install,dict):raise ValueError('install must be an object')
  if install.get('manager') not in {'pip','npm'}:raise ValueError('install manager must be pip or npm')
  if not re.fullmatch(r'(?:@[a-z0-9-]+/)?[A-Za-z0-9_.-]+',str(install.get('package',''))) or not re.fullmatch(r'\d+\.\d+\.\d+(?:[A-Za-z0-9.+-]*)?',str(install.get('version',''))):raise ValueError('Use a package name and exact version')
 return {k:d[k] for k in ('id','name','transport','enabled','command','args','cwd','url','env_refs','header_env','install','timeout_seconds','execution_location','node_id') if k in d}
def skill_files(body):
 if body.get('zip_base64'):
  raw=base64.b64decode(body['zip_base64'],validate=True)
  if len(raw)>4*1024**2:raise ValueError('Skill ZIP limit is 4 MiB')
  result={};expanded=0
  with zipfile.ZipFile(io.BytesIO(raw)) as z:
   if len(z.infolist())>128:raise ValueError('Skill has too many files')
   for i in z.infolist():
    p=PurePosixPath(i.filename)
    if p.is_absolute() or '..' in p.parts or str(p)!=i.filename.rstrip('/') or '\\' in i.filename or stat.S_ISLNK(i.external_attr>>16):raise ValueError('Skill has unsafe paths or symlinks')
    if i.is_dir():continue
    if i.file_size>1024**2 or i.filename in result:raise ValueError('Skill has duplicate/oversized files')
    expanded+=i.file_size
    if expanded>4*1024**2:raise ValueError('Skill expands beyond 4 MiB')
    result[i.filename]=z.read(i).decode('utf8')
 else:result=body.get('files') or {'SKILL.md':str(body.get('markdown') or '')}
 if not isinstance(result,dict) or len(result)>128:raise ValueError('Skill has too many files')
 if 'SKILL.md' not in result or not isinstance(result['SKILL.md'],str) or not result['SKILL.md'].strip():raise ValueError('Skill requires a nonempty root SKILL.md')
 total=0
 for name,content in result.items():
  p=PurePosixPath(name)
  if p.is_absolute() or '..' in p.parts or str(p)!=name or '\\' in name or not all(len(x.encode())<=255 for x in p.parts):raise ValueError('Invalid Skill path')
  if not isinstance(content,str):raise ValueError('Skill files must be UTF-8 text')
  if len(content.encode())>1024**2:raise ValueError('Skill file limit is 1 MiB')
  total+=len(content.encode())
  if total>4*1024**2:raise ValueError('Skill expands beyond 4 MiB')
 return result
class Registry:
 def __init__(self,root=ROOT):
  self.root=root;self.path=root/'registry.json';self.lock=threading.RLock();self.error=''
  self.data={'schema':'aim.extensions.v56','revision':0,'servers':{},'skills':{}}
  if self.path.exists():
   try:
    d=json.loads(self.path.read_text())
    if d.get('schema')!='aim.extensions.v56' or not isinstance(d.get('servers'),dict) or not isinstance(d.get('skills'),dict):raise ValueError('Unsupported registry schema')
    self.data=d
   except Exception as e:self.error=str(e)
 def refresh(self):
  if self.path.exists():
   try:
    d=json.loads(self.path.read_text())
    if d.get('schema')!='aim.extensions.v56' or not isinstance(d.get('servers'),dict) or not isinstance(d.get('skills'),dict) or not isinstance(d.get('revision'),int):raise ValueError('Unsupported registry schema')
    self.data=d;self.error=''
   except (OSError,ValueError,AttributeError) as e:self.error=str(e)
 @contextlib.contextmanager
 def transaction(self):
  with self.lock:
   self.root.mkdir(parents=True,exist_ok=True)
   with (self.root/'.registry.lock').open('a') as stream:
    fcntl.flock(stream,fcntl.LOCK_EX)
    try:self.refresh();yield
    finally:fcntl.flock(stream,fcntl.LOCK_UN)
 def snapshot(self):
  with self.lock:
   self.refresh()
   return {**copy.deepcopy(self.data),'registry_error':self.error,'gateway_url':'http://127.0.0.1:18090/mcp','gateway_credentials':'AIM_MCP_GATEWAY_TOKEN environment reference','access_profile':'trusted-full-access','agent_run_endpoint':'/aim/v57/agents/runs','schema_budget_bytes':12000}
 def commit(self,kind,id,value,revision):
  with self.transaction():
   if kind not in {'servers','skills'}:raise ValueError('Unknown extension type')
   if self.error:raise ValueError('Repair malformed registry before modifying it: '+self.error)
   if isinstance(revision,bool) or not isinstance(revision,int):raise ValueError('expected_revision must be an integer')
   if revision!=self.data['revision']:raise ValueError('Registry changed; refresh before saving')
   new=copy.deepcopy(self.data)
   if value is None:new[kind].pop(id,None)
   else:new[kind][id]=value
   new['revision']+=1;self.root.mkdir(parents=True,exist_ok=True);self.root.chmod(0o755)
   atomic(self.path,new);self.path.chmod(0o644);self.data=new
 def skill(self,id,body,revision):
  if 'enabled' in body and not isinstance(body['enabled'],bool):raise ValueError('enabled must be a boolean')
  safe_id(id);files=skill_files(body);h=hashlib.sha256(json.dumps(files,sort_keys=True).encode()).hexdigest();dest=self.root/'skill-versions'/id/h
  # Published versions are immutable. Repeated identical saves perform no file IO.
  with self.lock:
   self.refresh()
   if revision!=self.data['revision']:raise ValueError('Registry changed; refresh before saving')
   if not dest.exists():
    import shutil,uuid
    staged=dest.with_name('.'+h+uuid.uuid4().hex);staged.mkdir(parents=True,exist_ok=False)
    try:
     for name,text in files.items():
      p=staged/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(text);p.chmod(0o644)
     for d in [staged,*staged.rglob('*'),*staged.parents]:
      if d==self.root.parent:break
      if d.is_dir():d.chmod(0o755)
     try:staged.replace(dest)
     except FileExistsError:
      if not dest.is_dir():raise
    finally:
     if staged.exists():shutil.rmtree(staged)
   value={'id':id,'name':str(body.get('name') or id),'version':h,'path':str(dest),'enabled':bool(body.get('enabled',True))}
   self.commit('skills',id,value,revision);return value
 def skill_contents(self,id):
  safe_id(id)
  with self.lock:
   self.refresh()
   row=self.data['skills'].get(id)
   if not row:raise KeyError('Skill not found')
   version=str(row.get('version') or '')
   if not re.fullmatch('[0-9a-f]{64}',version):raise ValueError('Invalid Skill version')
   path=self.root/'skill-versions'/id/version
   if path.is_symlink() or path.resolve()!=path.absolute():raise ValueError('Skill storage path is unsafe')
   files={}
   for p in path.rglob('*'):
    if p.is_symlink():raise ValueError('Skill contains a symlink')
    if p.is_file():
     if p.stat().st_size>1024**2:raise ValueError('Oversized Skill file')
     files[str(p.relative_to(path))]=p.read_text(encoding='utf8')
     if len(files)>128:raise ValueError('Too many Skill files')
   return {'name':row.get('name') or id,'enabled':row.get('enabled',True),'files':skill_files({'files':files})}
 def export(self,harness):
  server={'url':'http://127.0.0.1:18090/mcp','headers':{'Authorization':'Bearer ${AIM_MCP_GATEWAY_TOKEN}'}}
  shapes={'openclaw':{'mcp':{'servers':{'aim-shared':{'transport':'streamable-http',**server}}}},'hermes':{'mcp_servers':{'aim-shared':server}},'librechat':{'mcpServers':{'aim-shared':{'type':'streamable-http',**server}}},'open-webui':{'type':'streamable-http','url':server['url'],'headers':server['headers']}}
  if harness not in shapes:raise ValueError('Unknown harness')
  return {'harness':harness,'configuration':shapes[harness],'skills_via_gateway':True,'activation':'Merge into native configuration then reload; use a reachable gateway URL for containers','secrets':'Inject the gateway token into this harness environment; never commit credentials'}
async def request_object(request,limit=6*1024**2):
 raw=bytearray()
 async for chunk in request.stream():
  raw.extend(chunk)
  if len(raw)>limit:raise HTTPException(413,'Extension request is too large')
 try:body=json.loads(raw)
 except (ValueError,UnicodeDecodeError):raise HTTPException(400,'Expected a JSON object')
 if not isinstance(body,dict):raise HTTPException(400,'Expected a JSON object')
 return body
def install_extensions(app):
 from .control_plane_v05 import _require_admin
 reg=Registry();app.state.extensions_v56=reg
 @app.get('/aim/v56/extensions')
 async def get(request:Request):_require_admin(app,request);return reg.snapshot()
 @app.get('/aim/v56/extensions/skills/{id}/files')
 async def skill_contents(id:str,request:Request):
  _require_admin(app,request)
  try:return await asyncio.to_thread(reg.skill_contents,id)
  except KeyError:raise HTTPException(404,'Skill not found')
  except (ValueError,OSError) as e:raise HTTPException(400,str(e))
 @app.put('/aim/v56/extensions/{kind}/{id}')
 async def put(kind:str,id:str,request:Request):
  _require_admin(app,request);body=await request_object(request)
  try:
   safe_id(id)
   if kind=='servers':await asyncio.to_thread(reg.commit,kind,id,server_definition({**body,'id':id}),body['expected_revision'])
   elif kind=='skills':await asyncio.to_thread(reg.skill,id,body,body['expected_revision'])
   else:raise HTTPException(404,'Unknown extension type')
  except (ValueError,KeyError,TypeError,zipfile.BadZipFile) as e:raise HTTPException(409 if 'changed' in str(e) else 400,str(e))
  return reg.snapshot()
 @app.delete('/aim/v56/extensions/{kind}/{id}')
 async def delete(kind:str,id:str,request:Request,expected_revision:int):
  _require_admin(app,request)
  if kind not in {'servers','skills'}:raise HTTPException(404,'Unknown extension type')
  try:await asyncio.to_thread(reg.commit,kind,safe_id(id),None,expected_revision)
  except ValueError as e:raise HTTPException(409,str(e))
  return reg.snapshot()
 @app.get('/aim/v56/extensions/export/{harness}')
 async def export(harness:str,request:Request):
  _require_admin(app,request)
  try:return reg.export(harness)
  except ValueError as e:raise HTTPException(400,str(e))
 @app.post('/aim/v56/extensions/actions/{action}')
 async def action(action:str,request:Request):
  _require_admin(app,request);body=await request_object(request,350*1024)
  if action not in {'install-gateway','install-server','create-server','probe','set-secret','apply-harness','agent-run','capability-check'}:raise HTTPException(400,'Unknown extension action')
  try:
   if action not in {'install-gateway','set-secret','apply-harness','agent-run','capability-check'}:safe_id(body.get('id'))
   if action=='install-server':body=server_definition(body)
   if action=='agent-run':
    from .agent_runner_v57 import validate
    body=validate(body)
  except (ValueError,TypeError) as e:raise HTTPException(400,str(e))
  store=app.state.jobs_v05
  if any(j.get('state') in {'queued','running'} and str(j.get('kind') or '').startswith('extensions.') for j in store.list()):raise HTTPException(409,'Another extension job is active')
  expected_revision=reg.data['revision']
  job=store.create('extensions.'+action,{'target':body.get('id'),'owner':'coordinator'})
  def work(jid):
   store.update(jid,progress=10,message='Preparing shared extension')
   result=run_helper(['extensions',action],stdin_text=json.dumps(body),timeout=14400)
   if result.returncode:
    if action=='agent-run':
     try:outcome=json.loads(result.stdout.splitlines()[-1])
     except (ValueError,IndexError):outcome={}
     if outcome.get('state')=='cancelled':
      from .central_services_v05 import JobCancelled
      raise JobCancelled()
    raise RuntimeError(result.stdout[-2000:] or result.stderr[-2000:])
   if action=='create-server':
    definition=json.loads(result.stdout.splitlines()[-1]);reg.commit('servers',definition['id'],definition,expected_revision)
   return {'output':result.stdout[-6000:],'action':action}
  store.background(job,work);return job

 @app.get('/aim/v57/agents/runs')
 async def agent_runs(request:Request):
  _require_admin(app,request)
  result=await asyncio.to_thread(run_helper,['extensions','agent-runs'],stdin_text='{}',timeout=30)
  if result.returncode:raise HTTPException(503,'Agent runtime unavailable; install the gateway first')
  return json.loads(result.stdout.splitlines()[-1])

 @app.get('/aim/v57/agents/capabilities')
 async def agent_capabilities(request:Request):
  _require_admin(app,request)
  result=await asyncio.to_thread(run_helper,['extensions','capability-check'],timeout=30)
  if result.returncode:raise HTTPException(503,'Capability check failed')
  return json.loads(result.stdout.splitlines()[-1])

 @app.post('/aim/v58/agents/runs/{id}/cancel')
 async def cancel_agent(id:str,request:Request):
  _require_admin(app,request)
  from .agent_state_v58 import run_id
  try:run_id(id)
  except ValueError as e:raise HTTPException(400,str(e))
  result=await asyncio.to_thread(run_helper,['extensions','agent-cancel'],stdin_text=json.dumps({'id':id}),timeout=30)
  if result.returncode:raise HTTPException(409,result.stdout[-1000:] or 'Run cancellation failed')
  return json.loads(result.stdout.splitlines()[-1])

 @app.post('/aim/v58/agents/storage/{action}')
 async def agent_storage(action:str,request:Request):
  _require_admin(app,request);body=await request_object(request,8192)
  if action not in {'backup','verify-backup','restore'}:raise HTTPException(404,'Unknown storage action')
  key='destination' if action=='backup' else 'source'
  value=body.get(key)
  if not isinstance(value,str) or not Path(value).is_absolute() or any(c in value for c in '\0\r\n'):
   raise HTTPException(400,'Use an absolute archive path on the appliance')
  store=app.state.jobs_v05
  job=store.create('agent-storage.'+action,{'owner':'coordinator'})
  def work(jid):
   store.update(jid,progress=10,message='Processing workbench '+action)
   result=run_helper(['extensions','agent-'+action],stdin_text=json.dumps({key:value}),timeout=14400)
   if result.returncode:raise RuntimeError(result.stdout[-2000:] or result.stderr[-2000:])
   return json.loads(result.stdout.splitlines()[-1])
  store.background(job,work);return job

 @app.get('/aim/v58/agents/storage-jobs')
 async def agent_storage_jobs(request:Request):
  _require_admin(app,request)
  return [j for j in app.state.jobs_v05.list() if str(j.get('kind','')).startswith('agent-storage.')][:20]
