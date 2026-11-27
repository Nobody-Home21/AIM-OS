"""Conservative, request-owned heterogeneous topology admission. Estimates are advisory."""
from __future__ import annotations
import asyncio,math,time,hashlib,json
GIB=1024**3
PROTOCOL='v56-request-owned-shards'
def number(v,default=0):
 try:
  n=float(v);return max(0,n) if math.isfinite(n) else default
 except (ValueError,TypeError):return default
def identity(w):return str(w.get('node_id') or w.get('name') or '')
def capacity(w,peer=False):
 a=w.get('activity') or {};m=a.get('memory') or {}
 ram=number(m['available_bytes']) if 'available_bytes' in m else number(m.get('total_bytes'))*.5
 limits=(w.get('node_profile') or (w.get('compute') or {}).get('node_profile') or {}).get('limits') or {}
 memory_limit=number(limits.get('memory_bytes'))
 if memory_limit:ram=min(ram,memory_limit)
 usable=max(0,ram-min(GIB,ram*.2))*.85
 hw=(w.get('hardware') or {}).get('state') or w.get('hardware') or {}
 verified=hw.get('accelerators') or (w.get('hardware') or {}).get('accelerators') or []
 gpu=0;shared_gpu=0;has_gpu=False
 for d in a.get('accelerators') or []:
  good=d.get('functional_probe') or d.get('scheduler_ready') or any(x.get('functional_probe') and x.get('address')==d.get('address') for x in verified)
  if not good:continue
  has_gpu=True
  mem=max(0,number(d.get('memory_total_mb'))-number(d.get('memory_used_mb')))*1024**2*.85
  shared=bool(d.get('unified_memory') or d.get('shared_memory') or d.get('integrated'))
  if shared:shared_gpu+=mem
  else:gpu+=mem
 rpc=((w.get('compute') or {}).get('rpc_capacity') or {})
 if peer and rpc.get('verified'):return number(rpc.get('available_bytes'))*.85
 if peer:return gpu+min(shared_gpu,usable) if has_gpu else usable
 return usable+gpu

def profile_key(model,context,leader,peers):
 topology=[(identity(w),((w.get('compute') or {}).get('llama_worker') or {}).get('backend'),((w.get('compute') or {}).get('llama_worker') or {}).get('commit'),((w.get('compute') or {}).get('llama_worker') or {}).get('build_fingerprint')) for w in [leader,*peers]]
 raw=json.dumps([str(model),int(context),topology],sort_keys=True).encode()
 return str(model)+'@topology:'+hashlib.sha256(raw).hexdigest()[:24]
def secure(w):
 c=w.get('compute') or {};native=w.get('native') or {};ops=native.get('operations') or {}
 t=ops.get('secure_rpc_tunnel') or (native.get('resource_descriptor') or {}).get('secure_rpc_tunnel') or {}
 links=((native.get('resource_descriptor') or {}).get('fabric_links') or native.get('fabric_links') or w.get('fabric_links') or [])
 link=max(links,key=lambda l:number(l.get('speed_mbps')),default={})
 return bool(t.get('enabled') and c.get('reservation_protocol')==PROTOCOL and (link.get('kind')=='stack' or number(link.get('speed_mbps'))>=1000))
def choose(workers,size,score=None,max_peers=7,topology_score=None):
 workers=[w for w in workers if identity(w) and w.get('approved') and w.get('state')=='online' and w.get('role','worker') not in {'coordinator','solo'}]
 rank=score or (lambda w:number(w.get('score')))
 workers.sort(key=rank,reverse=True)
 fitting=[w for w in workers if capacity(w)>=size]
 options=[(0,-rank(w),w,[]) for w in fitting]
 for leader in workers:
  if not secure(leader):continue
  commit=((leader.get('compute') or {}).get('llama_worker') or {}).get('commit')
  peers=[w for w in workers if identity(w)!=identity(leader) and secure(w) and (not commit or not ((w.get('compute') or {}).get('llama_worker') or {}).get('commit') or ((w.get('compute') or {}).get('llama_worker') or {}).get('commit')==commit)]
  peers.sort(key=lambda w:capacity(w,True),reverse=True);total=capacity(leader);chosen=[]
  for p in peers[:max_peers]:
   chosen.append(p);total+=capacity(p,True)
   if total>=size:options.append((len(chosen),-rank(leader),leader,chosen));break
 if options:
  if topology_score:
   known=[(topology_score(o[2],o[3]),o) for o in options]
   known=[(score,o) for score,o in known if score is not None and score>0]
   if known:
    _,o=max(known,key=lambda x:x[0]);return o[2],o[3]
  _,_,leader,peers=min(options,key=lambda x:x[:2]);return leader,peers
 # Unknown telemetry: let one runtime make authoritative allocation decision.
 return (workers[0],[]) if workers else (None,[])
class ReservationPool:
    """Coordinator-owned atomic reservations; worker-side leases remain authoritative.

    Refresh callbacks MUST return an already authenticated and policy-filtered worker
    list. A queue never admits an unapproved or previously excluded worker.
    """
    def __init__(self):
        self.condition = asyncio.Condition()
        self.owners = {}
        self.waiters = 0
        self.last_decision = 'not-evaluated'
        self.last_timeout = None

    @staticmethod
    def _eligible(workers):
        return [w for w in workers if identity(w) and w.get('approved')
                and w.get('state') == 'online'
                and w.get('role', 'worker') not in {'coordinator', 'solo'}]

    def _select(self, workers, size, score, topology_score, allow_sharding):
        max_peers = 7 if allow_sharding else 0
        eligible = self._eligible(workers)
        if not eligible:
            return None, [], 'no-eligible-workers'
        idle = [w for w in eligible if identity(w) not in self.owners]
        if not idle:
            return None, [], 'all-workers-reserved'
        # Never allow the advisory fallback to select an under-capacity idle
        # worker while a capable worker is legitimately reserved.
        full_leader, full_peers = choose(eligible, size, score,
                                         max_peers=max_peers,
                                         topology_score=topology_score)
        leader, peers = choose(idle, size, score, max_peers=max_peers,
                               topology_score=topology_score)
        if leader is None:
            return None, [], 'no-idle-worker'
        available = capacity(leader) + sum(capacity(p, True) for p in peers)
        full_available = capacity(full_leader) + sum(capacity(p, True) for p in full_peers)
        if available < size and full_available >= size:
            return None, [], 'capable-workers-reserved'
        # If ALL workers are below the advisory threshold, retain the original
        # controlled runtime-allocation fallback (the runtime is authoritative).
        return leader, peers, 'advisory-fallback' if available < size else 'ready'

    async def acquire(self, request_id, workers, size, score=None, timeout=120,
                      topology_score=None, allow_sharding=True, refresh=None,
                      refresh_interval=2.0):
        if not request_id:
            raise ValueError('Reservation request ID is required')
        deadline = time.monotonic() + max(0, float(timeout))
        current = list(workers)
        last_reason = 'not-evaluated'
        async with self.condition:
            if request_id in self.owners.values():
                raise ValueError('Reservation request ID is already active')
            self.waiters += 1
        try:
            while True:
                async with self.condition:
                    leader, peers, reason = self._select(current, size, score,
                                                           topology_score, allow_sharding)
                    last_reason = reason
                    self.last_decision = reason
                    if leader is not None:
                        for worker in [leader, *peers]:
                            self.owners[identity(worker)] = request_id
                        return leader, peers
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        self.last_timeout = {'reason': reason, 'requested_bytes': int(size),
                                             'eligible_workers': len(self._eligible(current)),
                                             'reserved_workers': len(self.owners)}
                        raise TimeoutError('Worker queue deadline reached; reason=' + reason)
                    wait_seconds = min(remaining, max(.1, float(refresh_interval))) if refresh else remaining
                    try:
                        await asyncio.wait_for(self.condition.wait(), wait_seconds)
                    except asyncio.TimeoutError:
                        pass
                # Slow network probes must never hold the reservation mutex.
                # A failed refresh leaves the last policy-filtered snapshot in
                # place; it does not bypass worker membership or lease checks.
                if refresh is not None:
                    try:
                        # Bound telemetry probes to the original queue deadline.
                        budget = deadline - time.monotonic()
                        if budget <= 0:
                            continue
                        updated = await asyncio.wait_for(refresh(), timeout=budget)
                        if updated is not None:
                            current = list(updated)
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        pass
        finally:
            async with self.condition:
                self.waiters -= 1

    async def release(self, request_id):
        async with self.condition:
            self.owners = {k:v for k,v in self.owners.items() if v != request_id}
            self.condition.notify_all()

    def snapshot(self):
        return {'owners': dict(self.owners), 'waiting_requests': self.waiters,
                'last_decision': self.last_decision,
                'last_timeout': dict(self.last_timeout) if self.last_timeout else None}
