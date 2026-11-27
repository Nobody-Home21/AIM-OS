"""HF28 security-focused tests without live provider or MCP SDK requirements."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'core/aim-os-v05/py'))
import capability_core_v28 as c

@pytest.fixture
def identity():return c.Principal('alice',frozenset(c.ALL_SCOPES))

@pytest.fixture
def database(tmp_path):
 db=c.store(tmp_path/'data.sqlite');yield db;db.close()

def test_identity_registry_authentication(tmp_path):
 secret='H'*64
 (tmp_path/'principals.json').write_text(json.dumps({hashlib.sha256(secret.encode()).hexdigest():
 {'subject':'alice','scopes':['documents.read']}}))
 p=c.load_principals(tmp_path)
 assert c.authenticate(secret,p).subject=='alice'
 assert c.authenticate('something-else-totally-unknown',p) is None
 with pytest.raises(c.CapabilityError):p[next(iter(p))].require('documents.ingest')

def test_identity_names_block_traversal():
 for bad in ('../bob','/root','..','a/b','a\\b','','a'*130):
  with pytest.raises(c.CapabilityError):c.check_name(bad)

def test_document_ingest_scoped_search(database,tmp_path,identity):
 d=tmp_path/'inbox'/'alice';d.mkdir(parents=True)
 (d/'manual.txt').write_text('AIM WebUI stabilization and inference pipeline protections')
 result=c.ingest(database,tmp_path,identity,'manual.txt')
 assert result['chunks']==1
 assert c.search_documents(database,identity,'stabilization')[0]['document_id']==result['document_id']
 assert len(c.list_documents(database,identity))==1
 bob=c.Principal('bob',frozenset({'documents.read'}))
 assert c.search_documents(database,bob,'stabilization')==[]
 assert c.list_documents(database,bob)==[]

def test_doc_path_symlink_denied(database,tmp_path,identity):
 d=tmp_path/'inbox'/'alice';d.mkdir(parents=True)
 outside=tmp_path/'secret.txt';outside.write_text('private')
 (d/'secret.txt').symlink_to(outside)
 with pytest.raises(c.CapabilityError):c.ingest(database,tmp_path,identity,'secret.txt')

def test_doc_parent_traversal_denied(database,tmp_path,identity):
 with pytest.raises(c.CapabilityError):c.ingest(database,tmp_path,identity,'../../etc/passwd')

def test_unscannable_document_rejected(database,tmp_path,identity):
 d=tmp_path/'inbox'/'alice';d.mkdir(parents=True)
 (d/'empty.txt').write_text('  \n')
 with pytest.raises(c.CapabilityError,match='no extractable text'):
  c.ingest(database,tmp_path,identity,'empty.txt')

def test_docx_expansion_guard(tmp_path):
 import zipfile
 path=tmp_path/'f.docx'
 with zipfile.ZipFile(path,'w',compression=zipfile.ZIP_DEFLATED) as z:
  z.writestr('word/document.xml','A'*11_000_000)
 with pytest.raises(c.CapabilityError):c.extract_document(path)

def test_sql_readonly(database,tmp_path,identity):
 path=tmp_path/'report.sqlite';con=sqlite3.connect(path)
 con.execute('CREATE TABLE events(name TEXT, amount INTEGER)');con.executemany('INSERT INTO events VALUES(?,?)',[('a',3),('b',4)])
 con.commit();con.close()
 config={'reporting':str(path)}
 result=c.readonly_sql(identity,config,'reporting','SELECT name,amount FROM events ORDER BY amount DESC')
 assert result['rows']==[['b',4],['a',3]]
 assert c.readonly_sql(identity,config,'reporting','SELECT COUNT(*) FROM events')['rows']==[[2]]
 with pytest.raises(c.CapabilityError):c.readonly_sql(identity,config,'reporting','DELETE FROM events')
 with pytest.raises(c.CapabilityError):c.readonly_sql(identity,config,'reporting','SELECT load_extension("x")')
 with pytest.raises(c.CapabilityError):c.readonly_sql(identity,config,'reporting','SELECT * FROM events; DROP TABLE events')
 with pytest.raises(c.CapabilityError):c.readonly_sql(identity,config,'missing','SELECT 1')
 assert sqlite3.connect(path).execute('SELECT COUNT(*) FROM events').fetchone()[0]==2

def test_sql_scope_required(tmp_path):
 with pytest.raises(c.CapabilityError):
  c.readonly_sql(c.Principal('alice',frozenset()),{},'x','SELECT 1')

def test_audit_tamper_evidence(database):
 key=b'k'*32
 c.audit(database,'alice','docs-search','ok',key=key)
 c.audit(database,'alice','sql-query','error',key=key)
 assert c.verify_audit(database,key)
 database.execute("UPDATE audit SET action='changed' WHERE id=1");database.commit()
 assert not c.verify_audit(database,key)

def test_audit_does_not_log_secret(database):
 c.audit(database,'alice','oauth','ok','authorization: Bearer pass word',key=b'k'*32)
 assert ' ' not in database.execute('SELECT info FROM audit').fetchone()[0]

def test_human_approval_and_one_time_dispatch(database,identity,monkeypatch):
 config={'oauth_providers':{'provider':{'enabled':True,'authorize_url':'https://provider.example/authorize',
 'token_url':'https://provider.example/token','api_base':'https://provider.example/api','redirect_uri':'https://app.example/oauth/callback',
 'client_id':'a','routes':{'create':{'method':'POST','path':'/create','allowed_fields':['message'],'approval_required':True}}}}}
 request=c.request_action(database,identity,config,'provider','create',{'message':'hello'})
 with pytest.raises(c.CapabilityError):c.execute_action(database,identity,config,request['request_id'],b'x'*44)
 with pytest.raises(c.CapabilityError):c.approve_action(database,request['request_id'],'alice','approve')
 c.approve_action(database,request['request_id'],'operator','approve')
 monkeypatch.setattr(c,'_connector_call',lambda *a,**k:{'status':'succeeded'})
 result=c.execute_action(database,identity,config,request['request_id'],b'x'*44)
 assert result['status']=='completed'
 with pytest.raises(c.CapabilityError):c.execute_action(database,identity,config,request['request_id'],b'x'*44)

def test_action_denial(database,identity):
 config={'oauth_providers':{'p':{'enabled':True,'authorize_url':'https://p.example/auth','token_url':'https://p.example/token',
  'api_base':'https://p.example/api','redirect_uri':'https://app.example/callback','client_id':'x',
  'routes':{'write':{'method':'POST','path':'/write','allowed_fields':['x'],'approval_required':True}}}}}
 req=c.request_action(database,identity,config,'p','write',{'x':'yes'})
 c.approve_action(database,req['request_id'],'reviewer','deny')
 with pytest.raises(c.CapabilityError):c.execute_action(database,identity,config,req['request_id'],b'a'*44)
 with pytest.raises(c.CapabilityError):c.request_action(database,identity,config,'p','write',{'unlisted':'no'})

def test_oauth_pkce_server_side(database,identity):
 from cryptography.fernet import Fernet
 config={'oauth_providers':{'p':{'enabled':True,'authorize_url':'https://p.example/auth','token_url':'https://p.example/token',
  'api_base':'https://p.example/api','redirect_uri':'https://app.example/callback','client_id':'client',
  'routes':{},'scopes':['read:thing']}}}
 key=Fernet.generate_key()
 result=c.begin_oauth(database,identity,config,'p',key)
 assert 'code_challenge_method=S256' in result['authorization_url']
 assert 'access_token' not in result
 assert database.execute('SELECT COUNT(*) FROM oauth_pending').fetchone()[0]==1

def test_sandbox_disabled_fail_closed(identity):
 with pytest.raises(c.CapabilityError,match='disabled'):
  c.sandbox_python(identity,'print(1)')
 with pytest.raises(c.CapabilityError,match='unavailable'):
  c.sandbox_python(identity,'print(1)',enabled=True,bwrap='/tmp/something')

def test_image_without_scope(tmp_path):
 with pytest.raises(c.CapabilityError):c.view_image(tmp_path,c.Principal('bob',frozenset()),'image.png')

def test_image_preview_exif_and_size(tmp_path,identity):
 from PIL import Image
 d=tmp_path/'inbox'/'alice';d.mkdir(parents=True)
 im=Image.new('RGB',(20,20));im.save(d/'img.png')
 result=c.view_image(tmp_path,identity,'img.png')
 assert result['mime_type']=='image/png' and len(result['bytes'])<MAX_IMAGE_BYTES
MAX_IMAGE_BYTES=2_000_000

def test_approval_expired(database,identity):
 config={'oauth_providers':{'p':{'enabled':True,'authorize_url':'https://p.example/auth','token_url':'https://p.example/token',
  'api_base':'https://p.example/api','redirect_uri':'https://app.example/callback','client_id':'x',
  'routes':{'write':{'method':'POST','path':'/write','allowed_fields':['x'],'approval_required':True}}}}}
 req=c.request_action(database,identity,config,'p','write',{'x':1})
 database.execute('UPDATE approvals SET expires=? WHERE id=?',(int(time.time())-1,req['request_id']));database.commit()
 with pytest.raises(c.CapabilityError):c.approve_action(database,req['request_id'],'reviewer','approve')



def test_sql_prevents_pragma_and_attach(tmp_path,identity):
 path=tmp_path/'db.sqlite';sqlite3.connect(path).close()
 for sql in ('PRAGMA database_list','ATTACH DATABASE ":memory:" AS evil','WITH x AS (DELETE FROM sqlite_master) SELECT * FROM x'):
  with pytest.raises(c.CapabilityError):c.readonly_sql(identity,{'db':str(path)},'db',sql)

def test_oauth_consent_is_single_use_and_encrypted(database,identity,monkeypatch):
 from cryptography.fernet import Fernet
 from urllib.parse import parse_qs,urlsplit
 key=Fernet.generate_key()
 config={'oauth_providers':{'p':{'enabled':True,'authorize_url':'https://auth.example/authorize',
         'token_url':'https://auth.example/token','api_base':'https://api.example/api',
         'redirect_uri':'https://app.example/oauth/callback','client_id':'x',
         'scopes':['reports.read'],'routes':{}}}}
 result=c.begin_oauth(database,identity,config,'p',key)
 state=parse_qs(urlsplit(result['authorization_url']).query)['state'][0]
 payloads=[]
 class Response:
  status_code=200
  content=b'{"access_token":"server-secret"}'
  def json(self):return json.loads(self.content)
 class Client:
  def __init__(self,**kwargs):assert kwargs['follow_redirects'] is False
  def __enter__(self):return self
  def __exit__(self,*args):pass
  def post(self,url,data,headers):
   assert 'code_verifier' in data and 'state' not in data
   payloads.append(data)
   return Response()
 monkeypatch.setattr('httpx.Client',Client)
 assert c.finish_oauth(database,config,state,'test-code',key)['owner']=='alice'
 saved=database.execute('SELECT token_cipher FROM oauth_tokens').fetchone()[0]
 assert 'server-secret' not in saved
 with pytest.raises(c.CapabilityError):c.finish_oauth(database,config,state,'test-code',key)
 assert len(payloads)==1

def test_connector_blocks_redirect_and_never_returns_token(database,identity,monkeypatch):
 from cryptography.fernet import Fernet
 key=Fernet.generate_key()
 from cryptography.fernet import Fernet as F
 database.execute('INSERT INTO oauth_tokens VALUES(?,?,?,?)',
                  ('alice','p',F(key).encrypt(b'{"access_token":"confidential"}').decode(),1));database.commit()
 config={'oauth_providers':{'p':{'enabled':True,'authorize_url':'https://auth.example/auth',
         'token_url':'https://auth.example/token','api_base':'https://api.example/v1',
         'redirect_uri':'https://app.example/oauth/callback','client_id':'x',
         'routes':{'reports':{'method':'GET','path':'/reports'}}}}}
 class Response:
  status_code=302
  is_redirect=True
 class Client:
  def __init__(self,**kwargs):assert kwargs['follow_redirects'] is False
  def __enter__(self):return self
  def __exit__(self,*args):pass
  def request(self,method,url,headers,json):
   assert headers['Authorization']=='Bearer confidential'
   return Response()
 monkeypatch.setattr('httpx.Client',Client)
 with pytest.raises(c.CapabilityError,match='redirects'):
  c.connector_read(database,identity,config,'p','reports',key)

def test_sandbox_invocation_uses_net_namespace_no_fallback(identity,monkeypatch):
 # This is structural command validation only, NOT a substitute for a live kernel test.
 original_is_file=Path.is_file
 monkeypatch.setattr(Path,'is_file',lambda self:self.as_posix()=='/usr/bin/bwrap' or original_is_file(self))
 calls=[]
 def fake_run(args,**kwargs):
  calls.append((args,kwargs))
  kwargs['stdout'].write(b'OK')
  return type('Outcome',(),{'returncode':0})()
 monkeypatch.setattr(c.subprocess,'run',fake_run)
 assert c.sandbox_python(identity,'print("OK")',True)['output']=='OK'
 cmd=calls[0][0]
 assert '--unshare-all' in cmd and '--die-with-parent' in cmd
 assert '--ro-bind' in cmd and '--tmpfs' in cmd and '--uid' in cmd
 assert calls[0][1]['env']=={}
 assert 'preexec_fn' not in calls[0][1]

def test_cli_bootstrap_and_token_hash(tmp_path,monkeypatch,capsys):
 import capability_admin_v28 as admin
 monkeypatch.setattr(admin,'CONFIG',tmp_path/'etc')
 monkeypatch.setattr(admin,'DATA',tmp_path/'var')
 monkeypatch.setenv('AIM_CAP_ALLOW_TEST_ADMIN','1')
 admin.run(['bootstrap'])
 admin.run(['issue-token','--subject','alice','--scopes','documents.read,sql.read'])
 output=capsys.readouterr().out
 secret=output.split('TOKEN (shown once, keep secret): ',1)[1].splitlines()[0]
 rows=json.loads((tmp_path/'etc/principals.json').read_text())
 assert secret not in (tmp_path/'etc/principals.json').read_text()
 assert c.authenticate(secret,c.load_principals(tmp_path/'etc')).subject=='alice'
 admin.run(['revoke-subject','--subject','alice'])
 assert c.authenticate(secret,c.load_principals(tmp_path/'etc')) is None

def test_audit_multi_connection_chain(tmp_path):
 path=tmp_path/'db.sqlite';key=b'k'*32
 def write(n):
  conn=c.store(path)
  try:c.audit(conn,'alice','request','ok',str(n),key)
  finally:conn.close()
 with ThreadPoolExecutor(max_workers=5) as pool:list(pool.map(write,range(25)))
 conn=c.store(path)
 assert conn.execute('SELECT COUNT(*) FROM audit').fetchone()[0]==25
 assert c.verify_audit(conn,key)
 conn.close()
