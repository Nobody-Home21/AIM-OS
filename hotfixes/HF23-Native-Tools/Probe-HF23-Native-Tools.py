#!/usr/bin/env python3
"""Probe native tool-call output; never invoke the advertised function."""
from __future__ import annotations
import argparse,json,os,sys,urllib.error,urllib.request

p=argparse.ArgumentParser(description=__doc__)
p.add_argument('--base-url',required=True,help='AIM OS OpenAI-compatible API base URL, e.g. http://127.0.0.1:7800/aim/v06/openai/v1')
p.add_argument('--model',required=True)
p.add_argument('--timeout',type=int,default=180)
a=p.parse_args()
secret=os.getenv('OPENAI_API_KEY','')
if not secret:
    sys.exit('OPENAI_API_KEY is missing; provide an authorized inference credential via environment')
base=a.base_url.rstrip('/')
if not base.startswith(('https://','http://127.0.0.1:','http://localhost:')):
    sys.exit('Use HTTPS for remote API access or HTTP on localhost only')
body={'model':a.model,'stream':False,'temperature':0,'max_tokens':96,
      'messages':[{'role':'user','content':'Call get_current_timestamp once to obtain the current timestamp. Do not guess the time.'}],
      'tools':[{'type':'function','function':{'name':'get_current_timestamp','description':'Return the current timestamp',
                                            'parameters':{'type':'object','properties':{},'additionalProperties':False}}}],
      'tool_choice':'auto','parallel_tool_calls':False}
req=urllib.request.Request(base+'/chat/completions',data=json.dumps(body).encode(),headers={
    'Content-Type':'application/json','Authorization':'Bearer '+secret},method='POST')
try:
    with urllib.request.urlopen(req,timeout=a.timeout) as r:data=json.load(r)
except urllib.error.HTTPError as e:
    print('FAIL: HTTP',e.code,e.read(1400).decode(errors='replace'));sys.exit(1)
except Exception as e:
    sys.exit('FAIL: Request error: '+type(e).__name__+': '+str(e))
choices=data.get('choices') or []; msg=(choices[0].get('message') or {}) if choices else {}
calls=msg.get('tool_calls') or []
for call in calls:
    fn=call.get('function') or {}; name=fn.get('name'); args=fn.get('arguments')
    if call.get('type')=='function' and name=='get_current_timestamp' and isinstance(args,str):
        try:
            if isinstance(json.loads(args),dict):
                print('PASS: Structured OpenAI native tool call returned. No tool executed.');sys.exit(0)
        except json.JSONDecodeError:pass
print('FAIL: Model did not return a valid get_current_timestamp tool call. No tool executed.')
print('finish_reason:',choices[0].get('finish_reason') if choices else None)
print('assistant_content_preview:',repr(str(msg.get('content') or '')[:120]))
sys.exit(2)
