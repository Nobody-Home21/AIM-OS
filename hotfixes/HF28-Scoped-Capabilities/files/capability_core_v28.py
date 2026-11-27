"""HF28 scoped capabilities. No host administration, implicit identity, or model-driven approvals.

Designed for a dedicated unprivileged MCP daemon. Every operation takes a
server-authenticated Principal, never a user/model-supplied subject identifier.
"""
from __future__ import annotations
import base64
import csv
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import sqlite3
import stat
import subprocess
import tempfile
import threading
import time
import urllib.parse
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_DOCUMENT=10*1024*1024
MAX_ASSET=3*1024*1024
MAX_OUTPUT=48*1024
IDENTIFIER=re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$')

class CapabilityError(ValueError):
    pass

@dataclass(frozen=True)
class Principal:
    subject:str
    scopes:frozenset[str]
    def require(self,scope):
        if scope not in self.scopes:raise CapabilityError('Capability not authorized for this identity: '+scope)


def check_name(name):
    if not isinstance(name,str) or not IDENTIFIER.fullmatch(name) or name in ('.','..'):
        raise CapabilityError('Invalid identifier')
    return name


def compact_json(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))


def read_config(config_dir:Path):
    p=config_dir/'config.json'
    if not p.is_file() or p.is_symlink():raise CapabilityError('Administrator configuration missing')
    data=json.loads(p.read_text())
    if not isinstance(data,dict):raise CapabilityError('Invalid capability configuration')
    return data


def load_principals(config_dir:Path):
    p=config_dir/'principals.json'
    if not p.is_file() or p.is_symlink():raise CapabilityError('Principal registry missing')
    rows=json.loads(p.read_text())
    if not isinstance(rows,dict) or len(rows)>128:raise CapabilityError('Invalid principal registry')
    result={}
    for digest,row in rows.items():
        if not re.fullmatch('[0-9a-f]{64}',digest) or not isinstance(row,dict):
            raise CapabilityError('Invalid principal registry entry')
        subject=check_name(row.get('subject'))
        scopes=row.get('scopes')
        if not isinstance(scopes,list) or len(scopes)>20 or any(not isinstance(x,str) or x not in ALL_SCOPES for x in scopes):
            raise CapabilityError('Unknown principal capability')
        if row.get('enabled',True):result[digest]=Principal(subject,frozenset(scopes))
    return result


def authenticate(token,principals):
    if not isinstance(token,str) or not 32<=len(token)<=256:return None
    digest=hashlib.sha256(token.encode()).hexdigest()
    # All tokens are high-entropy administrator-issued values; hash-only at rest.
    for stored,principal in principals.items():
        if hmac.compare_digest(digest,stored):return principal
    return None

ALL_SCOPES=frozenset({'documents.read','documents.ingest','sql.read','images.read','code.run',
                      'oauth.connect','connectors.read','actions.request','actions.execute','audit.read'})

_SCHEMA_LOCK=threading.Lock()

def store(db_path:Path):
    db_path.parent.mkdir(parents=True,exist_ok=True)
    con=sqlite3.connect(db_path,timeout=5)
    con.execute('PRAGMA busy_timeout=5000')
    con.execute('PRAGMA foreign_keys=ON')
    with _SCHEMA_LOCK:
        if con.execute('PRAGMA journal_mode').fetchone()[0].lower()!='wal':
            con.execute('PRAGMA journal_mode=WAL')
        if con.execute('PRAGMA user_version').fetchone()[0]==0:
            con.executescript('''
    CREATE TABLE IF NOT EXISTS documents(
      id TEXT PRIMARY KEY, owner TEXT NOT NULL, filename TEXT NOT NULL,
      media_type TEXT NOT NULL, sha256 TEXT NOT NULL, indexed_at INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS chunks(
      id INTEGER PRIMARY KEY, doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
      owner TEXT NOT NULL, ordinal INTEGER NOT NULL, text TEXT NOT NULL);
    CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(text,content='chunks',content_rowid='id');
    CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
      INSERT INTO chunks_fts(rowid,text) VALUES(new.id,new.text); END;
    CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
      INSERT INTO chunks_fts(chunks_fts,rowid,text) VALUES('delete',old.id,old.text); END;
    CREATE TRIGGER IF NOT EXISTS chunks_au AFTER UPDATE ON chunks BEGIN
      INSERT INTO chunks_fts(chunks_fts,rowid,text) VALUES('delete',old.id,old.text);
      INSERT INTO chunks_fts(rowid,text) VALUES(new.id,new.text); END;
    CREATE TABLE IF NOT EXISTS approvals(
      id TEXT PRIMARY KEY, owner TEXT NOT NULL, provider TEXT NOT NULL, route TEXT NOT NULL,
      payload TEXT NOT NULL, payload_digest TEXT NOT NULL, created_at INTEGER NOT NULL,
      expires INTEGER NOT NULL, status TEXT NOT NULL, approved_by TEXT);
    CREATE TABLE IF NOT EXISTS oauth_pending(
      state_digest TEXT PRIMARY KEY, owner TEXT NOT NULL, provider TEXT NOT NULL,
      verifier_cipher TEXT NOT NULL, expires INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS oauth_tokens(
      owner TEXT NOT NULL,provider TEXT NOT NULL,token_cipher TEXT NOT NULL,
      updated_at INTEGER NOT NULL,PRIMARY KEY(owner,provider));
    CREATE TABLE IF NOT EXISTS audit(
      id INTEGER PRIMARY KEY AUTOINCREMENT, when_epoch INTEGER NOT NULL, actor TEXT NOT NULL,
      action TEXT NOT NULL, status TEXT NOT NULL, info TEXT NOT NULL,
      previous_mac TEXT NOT NULL, mac TEXT NOT NULL);
            ''')
            con.execute('PRAGMA user_version=1')
    return con


def audit(con,actor,action,status,info='',key:bytes|None=None):
    """Bounded metadata only. HMAC chaining detects offline alteration if key preserved.
    For stronger evidence, forward these events to remote immutable storage.
    """
    actor=check_name(actor) if actor!='system' else 'system'
    text=re.sub('[^A-Za-z0-9_.:-]','_',str(info))[:160]
    con.execute('BEGIN IMMEDIATE')
    prev=con.execute('SELECT mac FROM audit ORDER BY id DESC LIMIT 1').fetchone()
    prior=prev[0] if prev else '0'*64
    instant=int(time.time())
    entry=compact_json([instant,actor,str(action)[:60],str(status)[:30],text,prior])
    mac=hmac.new(key,entry.encode(),hashlib.sha256).hexdigest() if key else 'unauthenticated'
    con.execute('INSERT INTO audit(when_epoch,actor,action,status,info,previous_mac,mac) VALUES(?,?,?,?,?,?,?)',
                (instant,actor,str(action)[:60],str(status)[:30],text,prior,mac))
    con.commit()

def verify_audit(con,key:bytes):
    prev='0'*64
    for t,actor,action,status,info,old,mac in con.execute('SELECT when_epoch,actor,action,status,info,previous_mac,mac FROM audit ORDER BY id'):
        payload=compact_json([t,actor,action,status,info,prev])
        want=hmac.new(key,payload.encode(),hashlib.sha256).hexdigest()
        if old!=prev or not hmac.compare_digest(mac,want):return False
        prev=mac
    return True


def chunk_text(text,size=1300,overlap=180):
    text=text.replace('\x00','').strip()
    if not text:raise CapabilityError('Document has no extractable text (scanned PDFs require OCR)')
    if len(text)>2_000_000:raise CapabilityError('Extracted document is too large')
    chunks=[];i=0
    while i<len(text):
        chunks.append(text[i:i+size]);i+=size-overlap
        if len(chunks)>3000:raise CapabilityError('Excessive document chunks')
    return chunks


def _safe_docx(path):
    with zipfile.ZipFile(path) as z:
        files=z.infolist()
        if len(files)>3000 or sum(x.file_size for x in files)>30_000_000:
            raise CapabilityError('Document container exceeds expansion limit')
        for x in files:
            if x.file_size>10_000_000 or (x.compress_size and x.file_size/x.compress_size>1000):
                raise CapabilityError('Document container expansion ratio unsafe')
    from docx import Document
    doc=Document(path)
    return '\n'.join(x.text for x in doc.paragraphs)


def extract_document(path:Path):
    if path.stat().st_size>MAX_DOCUMENT:raise CapabilityError('Document exceeds 10 MiB limit')
    suffix=path.suffix.lower()
    if suffix in ('.txt','.md','.csv','.json'):
        raw=path.read_bytes()
        if b'\x00' in raw:raise CapabilityError('Binary content is not an allowed text document')
        return raw.decode('utf-8','strict'), 'text/plain'
    if suffix=='.pdf':
        from pypdf import PdfReader
        doc=PdfReader(path,strict=True)
        if doc.is_encrypted:raise CapabilityError('Encrypted PDF is not permitted')
        if len(doc.pages)>100:raise CapabilityError('PDF page limit exceeded')
        return '\n'.join((page.extract_text() or '') for page in doc.pages),'application/pdf'
    if suffix=='.docx':return _safe_docx(path),'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
    raise CapabilityError('Unsupported file type; allowed txt, md, csv, json, pdf, docx')


def safe_inbox_file(base:Path,subject:str,name:str):
    check_name(subject)
    if not isinstance(name,str) or not 1<=len(name)<=128 or name.startswith('.') or '/' in name or '\\' in name:
        raise CapabilityError('Only basename files within the user inbox are allowed')
    inbox=(base/'inbox'/subject).resolve()
    path=inbox/name
    if not path.exists() or path.is_symlink() or path.resolve().parent!=inbox:
        raise CapabilityError('File unavailable in authorized inbox')
    st=path.stat()
    if not stat.S_ISREG(st.st_mode) or st.st_size>MAX_DOCUMENT:
        raise CapabilityError('Invalid or oversized document')
    return path


def ingest(con,root:Path,principal:Principal,filename:str):
    principal.require('documents.ingest')
    path=safe_inbox_file(root,principal.subject,filename)
    text,media=extract_document(path)
    chunks=chunk_text(text)
    digest=hashlib.sha256(path.read_bytes()).hexdigest()
    doc_id=secrets.token_hex(16)
    with con:
        con.execute('INSERT INTO documents VALUES(?,?,?,?,?,?)',(doc_id,principal.subject,filename,media,digest,int(time.time())))
        con.executemany('INSERT INTO chunks(doc_id,owner,ordinal,text) VALUES(?,?,?,?)',
                        ((doc_id,principal.subject,i,chunk) for i,chunk in enumerate(chunks)))
    return {'document_id':doc_id,'filename':filename,'chunks':len(chunks),'sha256':digest,'media_type':media}


def search_documents(con,principal:Principal,query:str,limit:int=5):
    principal.require('documents.read')
    if not isinstance(query,str) or not 1<=len(query.strip())<=200:raise CapabilityError('Query must be 1-200 characters')
    words=re.findall(r'[\w-]{2,40}',query.lower(),flags=re.UNICODE)[:12]
    if not words:raise CapabilityError('Search query contains no indexed words')
    expression=' OR '.join('"'+w.replace('"','')+'"' for w in words)
    limit=max(1,min(int(limit),10))
    try:
        cur=con.execute('''SELECT d.id,d.filename,c.ordinal,substr(c.text,1,1500),bm25(chunks_fts)
           FROM chunks_fts JOIN chunks c ON c.id=chunks_fts.rowid
           JOIN documents d ON d.id=c.doc_id
           WHERE chunks_fts MATCH ? AND c.owner=? AND d.owner=?
           ORDER BY bm25(chunks_fts) LIMIT ?''',(expression,principal.subject,principal.subject,limit))
        return [{'document_id':i,'filename':name,'chunk':j,'text':txt,'score':score,
                 'source':f'aimdoc://{principal.subject}/{i}/{j}','untrusted_content':True}
                for i,name,j,txt,score in cur]
    except sqlite3.OperationalError as exc:
        raise CapabilityError('Invalid search expression') from exc


def list_documents(con,principal):
    principal.require('documents.read')
    return [{'id':id,'filename':name,'media_type':media,'sha256':sha}
            for id,name,media,sha in con.execute('SELECT id,filename,media_type,sha256 FROM documents WHERE owner=? ORDER BY indexed_at DESC LIMIT 100',(principal.subject,))]


def view_image(root:Path,principal:Principal,filename:str):
    principal.require('images.read')
    path=safe_inbox_file(root,principal.subject,filename)
    if path.suffix.lower() not in {'.png','.jpg','.jpeg','.webp'}:
        raise CapabilityError('Image type not permitted')
    if path.stat().st_size>MAX_ASSET:raise CapabilityError('Image exceeds 3 MiB')
    from PIL import Image,ImageOps
    with Image.open(path) as im:
        im.verify()
    with Image.open(path) as im:
        if im.width*im.height>16_000_000:raise CapabilityError('Image pixel limit exceeded')
        im=ImageOps.exif_transpose(im)
        im.thumbnail((1600,1600))
        im=im.convert('RGB')
        output=io.BytesIO();im.save(output,format='PNG',optimize=True)
    if output.tell()>2_000_000:raise CapabilityError('Image preview exceeds 2 MiB')
    return {'mime_type':'image/png','bytes':output.getvalue(),'filename':filename,
            'warning':'Image pixels supplied to multimodal client; no server-side semantic vision model is included'}


def readonly_sql(principal:Principal,databases:dict,db_name:str,sql:str,params:list|None=None,max_rows:int=50):
    principal.require('sql.read')
    if db_name not in databases:raise CapabilityError('Unregistered database')
    path=Path(databases[db_name]).resolve()
    if not path.is_file() or path.is_symlink():raise CapabilityError('Database unavailable')
    if not isinstance(sql,str) or not 1<=len(sql)<=6000:raise CapabilityError('SQL exceeds limit')
    if not re.match(r'^\s*(SELECT|WITH)\b',sql,re.I):raise CapabilityError('Only SELECT and read-only CTE queries are permitted')
    if params is None:params=[]
    if not isinstance(params,list) or len(params)>50 or any(not isinstance(p,(str,int,float,type(None),bool)) or isinstance(p,str) and len(p)>1000 for p in params):
        raise CapabilityError('Invalid SQL parameters')
    max_rows=max(1,min(int(max_rows),100))
    uri='file:'+urllib.parse.quote(str(path))+'?mode=ro'
    conn=sqlite3.connect(uri,uri=True,timeout=1)
    if hasattr(conn,'setlimit'):
        conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,131072)
        conn.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH,7000)
        conn.setlimit(sqlite3.SQLITE_LIMIT_COLUMN,64)
        conn.setlimit(sqlite3.SQLITE_LIMIT_COMPOUND_SELECT,25)
    allowed={sqlite3.SQLITE_SELECT,sqlite3.SQLITE_READ}
    # Built-in functions are allowlisted to prevent invoking extensions or expensive functions.
    functions={'count','sum','avg','min','max','lower','upper','length','substr','coalesce','ifnull','round','abs','date','datetime','strftime','julianday','trim','ltrim','rtrim','replace','nullif','typeof','cast','instr','printf'}
    def authorizer(op,a,b,c,d):
        if op in allowed:return sqlite3.SQLITE_OK
        if op==sqlite3.SQLITE_FUNCTION and str(b or a).lower() in functions:return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY
    deadline=time.monotonic()+1.5
    def progress():return int(time.monotonic()>deadline)
    try:
        conn.execute('PRAGMA query_only=ON')
        conn.set_authorizer(authorizer)
        conn.set_progress_handler(progress,500)
        cur=conn.execute(sql,params)
        names=[d[0] for d in (cur.description or [])]
        if len(names)>64:raise CapabilityError('Too many result columns')
        rows=[];budget=0
        for row in cur:
            if len(rows)>=max_rows:break
            fields=[]
            for cell in row:
                if isinstance(cell,(bytes,bytearray)):value={'binary_size':len(cell)}
                elif cell is None or isinstance(cell,(int,float,bool)):value=cell
                else:value=str(cell)[:4000]
                fields.append(value)
            budget+=len(compact_json(fields))
            if budget>120000:raise CapabilityError('SQL response too large')
            rows.append(fields)
        return {'columns':names,'rows':rows,'row_limit':max_rows,'read_only':True}
    except sqlite3.Error as exc:
        raise CapabilityError('SQL query rejected or exceeded execution budget') from exc
    finally:conn.close()


def sandbox_python(principal:Principal,code:str,enabled=False,bwrap='/usr/bin/bwrap'):
    principal.require('code.run')
    if not enabled:raise CapabilityError('Sandbox execution disabled by administrator')
    if not isinstance(code,str) or not 1<=len(code.encode())<=8000:
        raise CapabilityError('Code size limit exceeded')
    if bwrap!='/usr/bin/bwrap' or not Path(bwrap).is_file():
        raise CapabilityError('Required Linux bubblewrap sandbox unavailable; no unsandboxed fallback')
    # Namespace features must work on the actual kernel; failure is always closed.
    command=[bwrap,'--die-with-parent','--unshare-all','--new-session','--clearenv',
             '--setenv','PATH','/usr/bin:/bin','--setenv','PYTHONDONTWRITEBYTECODE','1']
    for directory in ('/usr','/bin','/lib','/lib64'):
        if Path(directory).is_dir():command+=['--ro-bind',directory,directory]
    command+=['--tmpfs','/tmp','--proc','/proc','--dev','/dev','--chdir','/tmp',
              '--uid','65534','--gid','65534','--','/usr/bin/python3','-I','-S','-c',code]
    # Apply resource limits *inside* the isolated interpreter. preexec_fn in a
    # threaded web service is unsafe and may deadlock before exec.
    bootstrap=(
       'import resource,sys\n'
       'resource.setrlimit(resource.RLIMIT_CPU,(3,4))\n'
       'resource.setrlimit(resource.RLIMIT_AS,(512*1024*1024,512*1024*1024))\n'
       'resource.setrlimit(resource.RLIMIT_FSIZE,(49152,49152))\n'
       'resource.setrlimit(resource.RLIMIT_NOFILE,(32,32))\n'
       'exec(compile(sys.argv[1],"<sandbox>","exec"),{"__name__":"__main__"})\n'
    )
    command[-1:]=[bootstrap,code]
    with tempfile.TemporaryFile() as out:
        try:
            result=subprocess.run(command,stdout=out,stderr=subprocess.STDOUT,timeout=6,
                                  stdin=subprocess.DEVNULL,env={},check=False)
        except subprocess.TimeoutExpired as exc:raise CapabilityError('Sandbox time limit exceeded') from exc
        out.seek(0);raw=out.read(MAX_OUTPUT)
    return {'exit_code':result.returncode,'output':raw.decode('utf-8','replace'),
            'sandbox':'bubblewrap-unshare-all','network':'disabled','output_limited':True}


def _provider(config,provider):
    check_name(provider)
    options=(config.get('oauth_providers') or {})
    row=options.get(provider)
    if not isinstance(row,dict) or row.get('enabled') is not True:
        raise CapabilityError('OAuth provider not registered and enabled')
    for name in ('authorize_url','token_url','client_id','redirect_uri','api_base'):
        if not row.get(name):raise CapabilityError('OAuth provider configuration incomplete')
    for field in ('authorize_url','token_url','redirect_uri','api_base'):
        if not str(row.get(field,'')).startswith('https://'):
            raise CapabilityError('OAuth endpoints require configured HTTPS')
        parsed=urllib.parse.urlsplit(row[field])
        if parsed.username or parsed.password or parsed.fragment or not parsed.hostname:
            raise CapabilityError('Invalid OAuth endpoint')
    return row


def _fernet(key):
    from cryptography.fernet import Fernet
    if not isinstance(key,bytes) or len(key)!=44:
        raise CapabilityError('Credential vault encryption key unavailable')
    return Fernet(key)


def begin_oauth(con,principal,config,provider,key):
    principal.require('oauth.connect')
    spec=_provider(config,provider)
    scopes=spec.get('scopes',[])
    if not isinstance(scopes,list) or len(scopes)>20 or any(not re.fullmatch(r'[\w:./-]{1,100}',s) for s in scopes):
        raise CapabilityError('Invalid administrator OAuth scope allowlist')
    from hashlib import sha256
    state=secrets.token_urlsafe(40)
    verifier=secrets.token_urlsafe(64)
    challenge=base64.urlsafe_b64encode(sha256(verifier.encode()).digest()).rstrip(b'=').decode()
    con.execute('DELETE FROM oauth_pending WHERE expires<?',(int(time.time()),))
    con.execute('INSERT INTO oauth_pending VALUES(?,?,?,?,?)',
                (sha256(state.encode()).hexdigest(),principal.subject,provider,
                 _fernet(key).encrypt(verifier.encode()).decode(),int(time.time())+600))
    con.commit()
    query={'response_type':'code','client_id':spec['client_id'],'redirect_uri':spec['redirect_uri'],
           'scope':' '.join(scopes),'state':state,'code_challenge':challenge,'code_challenge_method':'S256'}
    # Model obtains consent URL, never tokens. User must explicitly authenticate and consent.
    return {'authorization_url':spec['authorize_url']+'?'+urllib.parse.urlencode(query),
            'expires_seconds':600,'provider':provider,
            'note':'A human user must open this URL; provider access tokens never enter model context'}


def finish_oauth(con,config,state,code,key):
    """Callback is gated by a single-use 256-bit state, expiry and PKCE verifier.
    Must be published only behind a TLS-protected, rate-limited reverse proxy.
    """
    from hashlib import sha256
    if not isinstance(state,str) or not 32<=len(state)<=256 or not isinstance(code,str) or not 1<=len(code)<=4096:
        raise CapabilityError('Invalid OAuth callback')
    digest=sha256(state.encode()).hexdigest()
    # Consume before exchanging. Do not retry a failed exchange with same state.
    with con:
        row=con.execute('SELECT owner,provider,verifier_cipher,expires FROM oauth_pending WHERE state_digest=?',(digest,)).fetchone()
        con.execute('DELETE FROM oauth_pending WHERE state_digest=?',(digest,))
    if not row or row[3]<int(time.time()):raise CapabilityError('OAuth callback expired or already consumed')
    owner,provider,cipher,_=row
    spec=_provider(config,provider)
    verifier=_fernet(key).decrypt(cipher.encode()).decode()
    import httpx
    payload={'grant_type':'authorization_code','code':code,'redirect_uri':spec['redirect_uri'],
             'client_id':spec['client_id'],'code_verifier':verifier}
    # Confidential client credentials are optional, read only from root-managed env.
    if spec.get('client_secret_env'):
        ref=spec['client_secret_env']
        if not re.fullmatch('AIM_CAP_OAUTH_[A-Z0-9_]{1,64}',ref):raise CapabilityError('Invalid secret reference')
        if not os.getenv(ref):raise CapabilityError('Configured OAuth client secret missing')
        payload['client_secret']=os.environ[ref]
    with httpx.Client(timeout=10,trust_env=False,follow_redirects=False) as client:
        response=client.post(spec['token_url'],data=payload,headers={'Accept':'application/json'})
    if response.status_code!=200 or len(response.content)>65536:
        raise CapabilityError('OAuth token exchange failed')
    token_response=response.json()
    if not isinstance(token_response,dict) or not isinstance(token_response.get('access_token'),str):
        raise CapabilityError('OAuth provider returned invalid token response')
    con.execute('INSERT INTO oauth_tokens(owner,provider,token_cipher,updated_at) VALUES(?,?,?,?) '
                'ON CONFLICT(owner,provider) DO UPDATE SET token_cipher=excluded.token_cipher,updated_at=excluded.updated_at',
                (owner,provider,_fernet(key).encrypt(compact_json(token_response).encode()).decode(),int(time.time())))
    con.commit()
    return {'connected':True,'provider':provider,'owner':owner}


def _connector_route(config,provider,route):
    spec=_provider(config,provider)
    check_name(route)
    mapping=spec.get('routes',{})
    item=mapping.get(route)
    if not isinstance(item,dict):raise CapabilityError('Connector route is not allowed')
    method=item.get('method','GET').upper()
    # Paths, host and HTTP verb are administrator-controlled. Models cannot supply URLs.
    path=item.get('path','')
    if method not in ('GET','POST') or not isinstance(path,str) or not path.startswith('/') or path.startswith('//') or any(c in path for c in ('?','#','\\')) or '..' in path:
        raise CapabilityError('Invalid administrator connector route')
    return spec,item,method


def _connector_call(con,owner,config,provider,route,key,body):
    spec,entry,method=_connector_route(config,provider,route)
    token_row=con.execute('SELECT token_cipher FROM oauth_tokens WHERE owner=? AND provider=?',(owner,provider)).fetchone()
    if not token_row:raise CapabilityError('Provider not connected for authenticated identity')
    token_data=json.loads(_fernet(key).decrypt(token_row[0].encode()))
    access_token=token_data.get('access_token')
    if not isinstance(access_token,str) or not access_token:raise CapabilityError('Credential vault token invalid')
    api=spec['api_base'].rstrip('/')
    target=api+entry['path']
    if urllib.parse.urlsplit(target).hostname!=urllib.parse.urlsplit(api).hostname:
        raise CapabilityError('Connector route crosses provider origin')
    if method=='POST' and not entry.get('approval_required',True):
        raise CapabilityError('Writable routes must require approval')
    if method=='GET' and body not in ({},None):raise CapabilityError('GET routes do not accept model-supplied body')
    if method=='POST':
        if not isinstance(body,dict) or len(compact_json(body))>8000:
            raise CapabilityError('Action JSON body is invalid or too large')
        allowed=entry.get('allowed_fields',[])
        if not isinstance(allowed,list) or len(allowed)>40 or any(k not in allowed for k in body):
            raise CapabilityError('Write payload contains disallowed fields')
    import httpx
    with httpx.Client(timeout=10,trust_env=False,follow_redirects=False) as client:
        response=client.request(method,target,headers={'Authorization':'Bearer '+access_token,'Accept':'application/json'},
                                json=body if method=='POST' else None)
    if response.is_redirect:raise CapabilityError('Connector redirects blocked to protect OAuth tokens')
    if response.status_code>=400:raise CapabilityError('Connector endpoint returned error '+str(response.status_code))
    if len(response.content)>150000:raise CapabilityError('Connector response exceeds limit')
    if 'json' not in response.headers.get('content-type','').lower():
        raise CapabilityError('Connector must return JSON')
    return {'provider':provider,'route':route,'response':response.json(),'untrusted_content':True}


def connector_read(con,principal,config,provider,route,key):
    principal.require('connectors.read')
    _,_,method=_connector_route(config,provider,route)
    if method!='GET':raise CapabilityError('Read tool only allows GET routes')
    return _connector_call(con,principal.subject,config,provider,route,key,{})


def request_action(con,principal,config,provider,route,body):
    principal.require('actions.request')
    _,entry,method=_connector_route(config,provider,route)
    if method!='POST' or not entry.get('approval_required',True):
        raise CapabilityError('Only approval-gated write routes are permitted')
    if not isinstance(body,dict) or len(compact_json(body))>8000:
        raise CapabilityError('Action body invalid')
    allowed=entry.get('allowed_fields',[])
    if not isinstance(allowed,list) or len(allowed)>40 or any(k not in allowed for k in body):
        raise CapabilityError('Action payload has unapproved fields')
    payload=compact_json(body);digest=hashlib.sha256(payload.encode()).hexdigest()
    ident='act-'+secrets.token_hex(12)
    now=int(time.time())
    con.execute('INSERT INTO approvals VALUES(?,?,?,?,?,?,?,?,?,?)',
                (ident,principal.subject,provider,route,payload,digest,now,now+600,'pending',None))
    con.commit()
    return {'request_id':ident,'status':'pending_human_approval','expires_at':now+600,
            'payload_sha256':digest,'provider':provider,'route':route}


def approve_action(con,request_id,approver,decision):
    check_name(approver)
    if not re.fullmatch(r'act-[0-9a-f]{24}',request_id):raise CapabilityError('Invalid approval ID')
    if decision not in ('approve','deny'):raise CapabilityError('Invalid decision')
    now=int(time.time())
    with con:
        item=con.execute('SELECT owner,expires,status FROM approvals WHERE id=?',(request_id,)).fetchone()
        if not item or item[2]!='pending' or item[1]<now:
            raise CapabilityError('Approval request missing, expired or already handled')
        if item[0]==approver:raise CapabilityError('Requester cannot self-approve an action')
        con.execute('UPDATE approvals SET status=?,approved_by=? WHERE id=?',
                    ('approved' if decision=='approve' else 'denied',approver,request_id))
    return {'request_id':request_id,'decision':decision,'approver':approver}


def execute_action(con,principal,config,request_id,key):
    principal.require('actions.execute')
    # Consume the approval atomically before any network call: at-most-once dispatch,
    # no retries after ambiguous upstream failure.
    with con:
        item=con.execute('SELECT owner,provider,route,payload,payload_digest,expires,status,approved_by FROM approvals WHERE id=?',(request_id,)).fetchone()
        if not item or item[0]!=principal.subject or item[6]!='approved' or item[5]<int(time.time()) or not item[7]:
            raise CapabilityError('Action is unavailable or not approved for this identity')
        owner,provider,route,payload,digest,_,_,approver=item
        if not hmac.compare_digest(hashlib.sha256(payload.encode()).hexdigest(),digest):
            raise CapabilityError('Approved action payload mismatch')
        modified=con.execute('UPDATE approvals SET status=? WHERE id=? AND status=?',('dispatched',request_id,'approved'))
        if modified.rowcount!=1:raise CapabilityError('Approval already consumed')
    result=_connector_call(con,owner,config,provider,route,key,json.loads(payload))
    con.execute('UPDATE approvals SET status=? WHERE id=?',('completed',request_id))
    con.commit()
    return {'request_id':request_id,'status':'completed','approved_by':approver,'result':result}
