#!/usr/bin/env python3
"""Offline root-admin control for HF28 identities, imports, approval, audit checks."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import sys
import tempfile
from cryptography.fernet import Fernet
from capability_core_v28 import (ALL_SCOPES,CapabilityError,Principal,approve_action,audit,check_name,
                                  ingest,store,verify_audit,MAX_DOCUMENT)

CONFIG=Path(os.getenv('AIM_CAP_CONFIG_DIR','/etc/aim-os/capabilities'))
DATA=Path(os.getenv('AIM_CAP_DATA_DIR','/var/lib/aim-os/capabilities'))

def atomic(path,data,mode=0o640):
    path.parent.mkdir(parents=True,exist_ok=True)
    fd,temp=tempfile.mkstemp(prefix='.cap-',dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as stream:
            stream.write(data);stream.flush();os.fsync(stream.fileno())
        os.chmod(temp,mode)
        if os.geteuid()==0:
            try:
                import grp
                os.chown(temp,0,grp.getgrnam('aimcap').gr_gid)
            except KeyError:pass
        os.replace(temp,path)
    finally:
        if os.path.exists(temp):os.unlink(temp)

def registry():return json.loads((CONFIG/'principals.json').read_text())

def run(argv=None):
    parser=argparse.ArgumentParser()
    sub=parser.add_subparsers(dest='cmd',required=True)
    sub.add_parser('bootstrap')
    enroll=sub.add_parser('issue-token');enroll.add_argument('--subject',required=True);enroll.add_argument('--scopes',required=True)
    revoke=sub.add_parser('revoke-subject');revoke.add_argument('--subject',required=True)
    imp=sub.add_parser('import-file');imp.add_argument('--subject',required=True);imp.add_argument('--source',required=True)
    index=sub.add_parser('ingest');index.add_argument('--subject',required=True);index.add_argument('--filename',required=True)
    approve=sub.add_parser('decide');approve.add_argument('--request-id',required=True);approve.add_argument('--approver',required=True);approve.add_argument('--decision',required=True,choices=['approve','deny'])
    inspect=sub.add_parser('show-action');inspect.add_argument('--request-id',required=True)
    sub.add_parser('verify-audit')
    args=parser.parse_args(argv)
    if os.geteuid()!=0 and os.getenv('AIM_CAP_ALLOW_TEST_ADMIN')!='1':raise CapabilityError('Root required for offline administrator operations')
    if args.cmd=='bootstrap':
        CONFIG.mkdir(parents=True,exist_ok=True);DATA.mkdir(parents=True,exist_ok=True)
        if any((CONFIG/n).exists() for n in ('config.json','principals.json','vault.key','audit.key')):
            raise CapabilityError('Already configured; refusing to rotate secrets')
        atomic(CONFIG/'config.json',json.dumps({'enabled':False,'sandbox_enabled':False,
               'sqlite_databases':{},'oauth_providers':{}},indent=2).encode())
        atomic(CONFIG/'principals.json',b'{}\n')
        atomic(CONFIG/'vault.key',Fernet.generate_key()+b'\n')
        atomic(CONFIG/'audit.key',secrets.token_bytes(32).hex().encode()+b'\n')
        (DATA/'state').mkdir(parents=True,exist_ok=True)
        con=store(DATA/'state'/'capabilities.db');con.close()
        print('Bootstrapped disabled capability service. Configure root-owned config.json, then enable explicitly.')
        return
    key=bytes.fromhex((CONFIG/'audit.key').read_text().strip())
    if args.cmd=='issue-token':
        subject=check_name(args.subject)
        scopes=frozenset(x.strip() for x in args.scopes.split(',') if x.strip())
        if not scopes or not scopes.issubset(ALL_SCOPES):raise CapabilityError('Unknown scope; choose from '+','.join(sorted(ALL_SCOPES)))
        content=registry()
        if any(x.get('subject')==subject and x.get('enabled',True) for x in content.values()):
            raise CapabilityError('Subject already active; revoke it first')
        if len(content)>=128:raise CapabilityError('Principal capacity reached')
        token=secrets.token_urlsafe(48)
        content[hashlib.sha256(token.encode()).hexdigest()]={'subject':subject,'scopes':sorted(scopes),'enabled':True}
        atomic(CONFIG/'principals.json',(json.dumps(content,indent=2,sort_keys=True)+'\n').encode())
        print('TOKEN (shown once, keep secret): '+token)
        print('Restart aim-os-capabilities-mcp.service to load the new identity.')
        return
    if args.cmd=='revoke-subject':
        subject=check_name(args.subject);content=registry()
        changed=False
        for row in content.values():
            if row['subject']==subject:row['enabled']=False;changed=True
        if not changed:raise CapabilityError('Subject not found')
        atomic(CONFIG/'principals.json',(json.dumps(content,indent=2,sort_keys=True)+'\n').encode())
        print('Identity revoked in registry; restart capability service to enforce immediately.')
        return
    if args.cmd=='import-file':
        subject=check_name(args.subject)
        src=Path(args.source)
        if not src.is_file() or src.is_symlink() or src.stat().st_size>MAX_DOCUMENT:
            raise CapabilityError('Source file must be regular, non-symlink, <=10 MiB')
        dest=DATA/'inbox'/subject
        dest.mkdir(parents=True,exist_ok=True);os.chmod(dest,0o700)
        try:
            import pwd
            os.chown(dest,pwd.getpwnam('aimcap').pw_uid,-1)
        except KeyError:pass
        target=dest/src.name
        if target.exists():raise CapabilityError('Inbox filename already exists; do not overwrite silently')
        atomic(target,src.read_bytes(),0o600)
        print('Imported '+src.name+' to '+str(dest)+'; run ingest to index approved text documents')
        return
    con=store(DATA/'state'/'capabilities.db')
    try:
        if args.cmd=='ingest':
            subject=check_name(args.subject)
            result=ingest(con,DATA,Principal(subject,frozenset({'documents.ingest'})),args.filename)
            audit(con,subject,'admin-ingest','ok',result['document_id'],key)
            print(json.dumps(result))
        elif args.cmd=='decide':
            result=approve_action(con,args.request_id,args.approver,args.decision)
            audit(con,args.approver,'action-decision',args.decision,args.request_id,key)
            print(json.dumps(result))
        elif args.cmd=='show-action':
            if not __import__('re').fullmatch(r'act-[0-9a-f]{24}',args.request_id):raise CapabilityError('Invalid action identifier')
            row=con.execute('SELECT owner,provider,route,payload,payload_digest,expires,status FROM approvals WHERE id=?',(args.request_id,)).fetchone()
            if not row:raise CapabilityError('Action not found')
            print(json.dumps(dict(zip(('owner','provider','route','payload','sha256','expires','status'),row)),indent=2))
        elif args.cmd=='verify-audit':
            valid=verify_audit(con,key)
            print('PASS: audit chain intact' if valid else 'FAIL: audit chain integrity mismatch')
            if not valid:raise SystemExit(1)
    finally:con.close()

if __name__=='__main__':
    try:run()
    except (CapabilityError,ValueError,PermissionError) as exc:
        print('ERROR: '+str(exc),file=sys.stderr);sys.exit(1)
