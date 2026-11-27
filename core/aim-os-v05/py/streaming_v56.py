"""OpenAI option preservation and live worker SSE; cancellation owns cleanup."""
from __future__ import annotations
import asyncio,json,time
from pathlib import Path
import httpx
from fastapi import HTTPException,Request
from fastapi.responses import StreamingResponse
MAX_STREAM_CHOICES=32
MAX_STREAM_TOOL_CALLS=64
MAX_STREAM_TEXT_BYTES=16*1024*1024

def _stream_index(value, limit, label):
 if type(value) is not int or not 0 <= value < limit:
  raise ValueError(f'Invalid {label} index in upstream inference stream')
 return value

FIELDS={'temperature','top_p','top_k','min_p','seed','stop','presence_penalty','frequency_penalty','repeat_penalty','tools','tool_choice','parallel_tool_calls','response_format','logprobs','top_logprobs','chat_template_kwargs','reasoning_effort','stream_options'}
def generation_options(body):return {k:body[k] for k in FIELDS if k in body}
def merge_chunk(data,chunk):
 if chunk.get('usage'):data['usage']=chunk['usage']
 if chunk.get('timings'):data['timings']=chunk['timings']
 choices=data.setdefault('choices',[])
 for c in chunk.get('choices') or []:
  if not isinstance(c,dict):raise ValueError('Invalid choice delta from upstream inference stream')
  index=_stream_index(c.get('index',0),MAX_STREAM_CHOICES,'choice')
  while len(choices)<=index:choices.append({'index':len(choices),'message':{'role':'assistant','content':''},'finish_reason':None})
  dest=choices[index];delta=c.get('delta') or {};message=dest['message']
  if delta.get('content'):
   content=delta['content']
   if not isinstance(content,str) or len(message['content'])+len(content)>MAX_STREAM_TEXT_BYTES:
    raise ValueError('Upstream completion content exceeds streaming safety limit')
   message['content']+=content
  if delta.get('reasoning_content'):
   content=delta['reasoning_content']
   if not isinstance(content,str) or len(message.get('reasoning_content',''))+len(content)>MAX_STREAM_TEXT_BYTES:
    raise ValueError('Upstream reasoning content exceeds streaming safety limit')
   message['reasoning_content']=message.get('reasoning_content','')+content
  for t in delta.get('tool_calls') or []:
   if not isinstance(t,dict):raise ValueError('Invalid tool call delta from upstream inference stream')
   calls=message.setdefault('tool_calls',[]);ti=_stream_index(t.get('index',0),MAX_STREAM_TOOL_CALLS,'tool call')
   while len(calls)<=ti:calls.append({'id':'','type':'function','function':{'name':'','arguments':''}})
   out=calls[ti]
   if t.get('id'):out['id']=t['id']
   function=t.get('function') or {}
   for k in ['name','arguments']:
    if function.get(k):
     part=function[k]
     if not isinstance(part,str) or len(out['function'][k])+len(part)>MAX_STREAM_TEXT_BYTES:
      raise ValueError('Upstream function call exceeds streaming safety limit')
     out['function'][k]+=part
  if c.get('finish_reason'):dest['finish_reason']=c['finish_reason']
async def stream_worker(client,url,headers,payload,on_chunk):
 data={'choices':[],'usage':{}}
 saw_done=False
 async with client.stream('POST',url,headers=headers,json={**payload,'stream':True},timeout=900) as response:
  if not response.is_success:raise HTTPException(response.status_code,(await response.aread()).decode(errors='replace')[:1600])
  async for line in response.aiter_lines():
   if not line.startswith('data:'):continue
   raw=line[5:].strip()
   if raw=='[DONE]':
    saw_done=True
    break
   chunk=json.loads(raw)
   if chunk.get('error'):
    from .tool_call_guard_v23 import upstream_error
    message=chunk['error'].get('message') if isinstance(chunk['error'],dict) else str(chunk['error'])
    status,detail=upstream_error(502,message,payload.get('tools'))
    raise HTTPException(status,detail)
   if 'aim_worker_final' in chunk:data.update(chunk['aim_worker_final']);continue
   merge_chunk(data,chunk)
   await on_chunk(chunk)
 if not saw_done:
  raise HTTPException(502,'Worker inference stream terminated without a final completion marker')
 if not data.get('choices') or not all(c.get('finish_reason') is not None for c in data['choices']):
  raise HTTPException(502,'Worker inference stream ended without completed choices')
 return data
def public_stream(fabric,model,messages,runtime,max_tokens,options):
 queue=asyncio.Queue(maxsize=32)
 async def generate():
  async def emit(chunk):await queue.put(chunk)
  async def run():
   finished=False
   try:
    result=await fabric.chat(model,messages,runtime,max_tokens,generation_options=options,on_chunk=emit)
    if result.get('execution_plane')=='solo-local-compute':
     # Solo router remains a complete-response backend until separately qualified.
     for c in result.get('raw_choices') or [{'index':0,'message':{'role':'assistant','content':result.get('message','')},'finish_reason':'stop'}]:
      await emit({'id':result.get('request_id'),'object':'chat.completion.chunk','created':int(time.time()),'model':model,'choices':[{'index':c.get('index',0),'delta':c['message'],'finish_reason':c.get('finish_reason')}]})
    finished=True
   except Exception as e:
    await queue.put({'error':{'message':str(getattr(e,'detail',e)),'type':'aim_execution_error'}});finished=True
   finally:
    if finished:await queue.put(None)
  task=asyncio.create_task(run())
  stream_failed=False
  try:
   while True:
    try:item=await asyncio.wait_for(queue.get(),15)
    except TimeoutError:yield b': keep-alive\n\n';continue
    if item is None:break
    if isinstance(item,dict) and item.get('error'):stream_failed=True
    yield ('data: '+json.dumps(item,separators=(',',':'))+'\n\n').encode()
   if not stream_failed:
    yield b'data: [DONE]\n\n'
  finally:
   task.cancel();await asyncio.gather(task,return_exceptions=True)
 return StreamingResponse(generate(),media_type='text/event-stream',headers={'Cache-Control':'no-cache','X-Accel-Buffering':'no','X-AIM-Stream-Mode':'live-worker; solo-buffered'})
def install_worker_streaming(app):
 from .node_control_v05 import _require_workload_lease,_start_reserved_execution_chat,_release_execution_resources,_finalize_execution_reservation,_context_capacity_policy,_service_active,_execution_status
 from .cache_v56 import save_worker_snapshot
 @app.post('/aim/v56/node/execution/stream')
 async def stream(request:Request):
  lease=_require_workload_lease(app,request,'execute-chat');body=await request.json();rid=str(body.get('request_id') or '')
  if not rid or rid!=lease.get('request_id'):raise HTTPException(409,'Streaming owner mismatch')
  reservation=_start_reserved_execution_chat(app,rid,str((lease.get('claims') or {}).get('model_sha256') or ''))
  async def generate():
   active=getattr(app.state,'aim_v06_active_inference',None)
   if not isinstance(active,set):active=set();app.state.aim_v06_active_inference=active
   completed=False
   active.add(rid);data={'choices':[],'usage':{}};store=getattr(app.state,'inference_telemetry_v40',None)
   try:
    if not await asyncio.to_thread(_service_active,'aim-os-execution-llama.service'):raise HTTPException(409,'Worker execution service is not running')
    meta=(await asyncio.to_thread(_execution_status)).get('meta') or {}
    if Path(str(meta.get('model_path') or '')).name!=str(reservation.get('artifact_sha256') or '')+'.gguf':raise HTTPException(409,'Worker execution service is not bound to the reserved model artifact')
    async with httpx.AsyncClient(timeout=900) as client:
     from .tool_call_guard_v23 import options_for_backend,upstream_error,validate_completion,ToolResponseError
     payload={**options_for_backend(generation_options(body)),'messages':body.get('messages') or [],'stream':True,'stream_options':{'include_usage':True},'cache_prompt':True}
     try:
      count=await client.post('http://127.0.0.1:18081/v1/chat/completions/input_tokens',json={**payload,'stream':False},timeout=30)
      tokens=int(count.json().get('input_tokens') or 0) if count.is_success else 0
     except Exception:tokens=0
     policy=_context_capacity_policy(int(reservation.get('context_size') or 0),tokens,int(body.get('max_tokens') or -1))
     if policy['effective_max_tokens']>0:payload['max_tokens']=policy['effective_max_tokens']
     saw_backend_done=False
     async with client.stream('POST','http://127.0.0.1:18081/v1/chat/completions',json=payload) as r:
      if not r.is_success:
       status,detail=upstream_error(r.status_code,(await r.aread()).decode(errors='replace'),payload.get('tools'))
       raise HTTPException(status,detail)
      async for line in r.aiter_lines():
       if not line.startswith('data:'):continue
       raw=line[5:].strip()
       if raw=='[DONE]':
        saw_backend_done=True
        break
       chunk=json.loads(raw)
       if chunk.get('error'):
        message=chunk['error'].get('message') if isinstance(chunk['error'],dict) else str(chunk['error'])
        status,detail=upstream_error(502,message,payload.get('tools'))
        raise HTTPException(status,detail)
       merge_chunk(data,chunk)
       yield ('data: '+raw+'\n\n').encode()
     if not saw_backend_done:
      raise HTTPException(502,'llama.cpp stream ended without completion; request not recorded as successful')
     if not data.get('choices') or not all(c.get('finish_reason') is not None for c in data['choices']):
      raise HTTPException(502,'llama.cpp stream ended without finished choices')
     try:validate_completion(data,payload.get('tools'),payload.get('tool_choice'))
     except ToolResponseError as exc:raise HTTPException(422,str(exc)) from exc
     kv=await save_worker_snapshot(client,rid) if body.get('_cache_enabled') else False
     usage=data.get('usage') or {};timings=data.get('timings') or {}
     metrics={'usage':usage,'timings':timings,'prompt_tps':timings.get('prompt_per_second'),'generation_tps':timings.get('predicted_per_second')}
     if store:store.finish(rid,prompt_tokens=int(usage.get('prompt_tokens') or tokens),completion_tokens=int(usage.get('completion_tokens') or 0),prompt_tps=metrics['prompt_tps'],generation_tps=metrics['generation_tps'])
     yield ('data: '+json.dumps({'aim_worker_final':{'metrics':metrics,'kv_snapshot':kv,'capacity':policy,'request_id':rid}})+'\n\n').encode()
     completed=True
     yield b'data: [DONE]\n\n'
   except asyncio.CancelledError:
    if store:store.fail(rid,'Client stream disconnected',state='cancelled')
    raise
   except Exception as e:
    if store:store.fail(rid,str(e))
    yield ('data: '+json.dumps({'error':{'message':str(getattr(e,'detail',e))}})+'\n\n').encode()
   finally:
    if completed and int(body.get('_warm_idle_seconds') or 0)>0:reservation['chat_active']=False
    else:
     report=await _release_execution_resources(rid,'stream-finalize');_finalize_execution_reservation(app,rid,report)
    active.discard(rid)
  return StreamingResponse(generate(),media_type='text/event-stream',headers={'Cache-Control':'no-cache','X-Accel-Buffering':'no'})
