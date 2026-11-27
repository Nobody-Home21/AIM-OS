from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

from .identity import default_state_dir


def _find_binary(env_name: str, candidates: list[str]) -> str | None:
    explicit = os.getenv(env_name)
    if explicit:
        p = Path(explicit).expanduser()
        if p.is_file():
            return str(p)
        found = shutil.which(explicit)
        if found:
            return found
    for name in candidates:
        found = shutil.which(name)
        if found:
            return found
    return None


class RPCWorkerManager:
    """Manage llama.cpp rpc-server on an AIM Agent.

    The worker never needs the GGUF model. It exposes its ggml device(s) to the
    Coordinator's llama-server over llama.cpp RPC.
    """
    def __init__(self):
        self.binary = _find_binary('AIM_LLAMA_RPC_SERVER', [
            'ggml-rpc-server', 'ggml-rpc-server.exe', 'rpc-server', 'rpc-server.exe', 'llama-rpc-server', 'llama-rpc-server.exe'
        ])
        self.process: subprocess.Popen | None = None
        self.config: dict[str, Any] = {}
        self.log_path = default_state_dir() / 'rpc-worker.log'
        self.log_handle = None

    def available(self) -> bool:
        self.binary = self.binary or _find_binary('AIM_LLAMA_RPC_SERVER', ['ggml-rpc-server','rpc-server','llama-rpc-server'])
        return bool(self.binary)

    def status(self) -> dict[str, Any]:
        running = self.process is not None and self.process.poll() is None
        return {
            'available': self.available(),
            'binary': self.binary,
            'running': running,
            'pid': self.process.pid if running else None,
            'config': self.config,
            'log_path': str(self.log_path),
        }

    def start(self, *, host: str='0.0.0.0', port: int=50052, cache: bool=True,
              device: str | None=None, memory_mb: int | None=None,
              threads: int | None=None) -> dict[str, Any]:
        if not self.available():
            raise RuntimeError('llama.cpp rpc-server was not found. Set AIM_LLAMA_RPC_SERVER or install an RPC-enabled llama.cpp build.')
        if self.process is not None and self.process.poll() is None:
            return self.status()

        cmd=[self.binary,'--host',host,'--port',str(port)]
        if cache:
            cmd.append('--cache')
        if device:
            cmd += ['--device',device]
        if memory_mb:
            cmd += ['--mem',str(memory_mb)]
        if threads:
            cmd += ['--threads',str(threads)]

        self.log_path.parent.mkdir(parents=True,exist_ok=True)
        self.log_handle=self.log_path.open('ab', buffering=0)
        self.process=subprocess.Popen(cmd,stdout=self.log_handle,stderr=subprocess.STDOUT, start_new_session=True, env={**os.environ, 'GGML_RPC_NO_RDMA':'1'})
        self.config={
            'host':host,'port':port,'cache':cache,'device':device,
            'memory_mb':memory_mb,'threads':threads,
            'endpoint':f'{socket.gethostname()}:{port}',
            'command':cmd,
        }
        time.sleep(0.35)
        if self.process.poll() is not None:
            self.stop()
            raise RuntimeError(f'rpc-server exited immediately. Inspect {self.log_path}')
        return self.status()

    def stop(self) -> dict[str, Any]:
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
            self.process.wait(timeout=5)
        if self.log_handle:
            try: self.log_handle.close()
            except Exception: pass
            self.log_handle=None
        self.process=None
        return self.status()


class DistributedModelRegistry:
    """Central GGUF model registry. Paths are local to the Coordinator only."""
    def __init__(self,path:Path|None=None):
        self.path=path or (default_state_dir()/'distributed-models.json')
        self.data={}
        if self.path.exists():
            try: self.data=json.loads(self.path.read_text(encoding='utf-8'))
            except Exception: self.data={}

    def save(self):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        tmp=self.path.with_suffix('.tmp')
        tmp.write_text(json.dumps(self.data,indent=2),encoding='utf-8')
        tmp.replace(self.path)

    def register(self,alias:str,model_path:str,ctx_size:int=8192,gpu_layers:str='all',
                 extra_args:list[str]|None=None):
        p=Path(model_path).expanduser().resolve()
        if not p.is_file(): raise FileNotFoundError(p)
        if p.suffix.lower()!='.gguf': raise ValueError('True-cluster models must be GGUF files for the llama.cpp RPC engine')
        rec={
            'alias':alias,'model_path':str(p),'ctx_size':ctx_size,
            'gpu_layers':gpu_layers,'extra_args':extra_args or [],
            'size_bytes':p.stat().st_size,'registered_at':time.time(),
        }
        self.data[alias]=rec; self.save(); return rec

    def all(self): return self.data


class DistributedClusterManager:
    """Launch a Coordinator-local llama-server that uses remote RPC devices.

    The model file is opened only on the Coordinator. llama.cpp RPC exposes remote
    ggml devices and distributes weights/KV/computation across available local and
    remote devices. Workers do not need model files or Ollama.
    """
    def __init__(self,registry:DistributedModelRegistry):
        self.registry=registry
        self.binary=_find_binary('AIM_LLAMA_SERVER',['llama-server','llama-server.exe'])
        self.process:subprocess.Popen|None=None
        self.active:dict[str,Any]|None=None
        self.log_path=default_state_dir()/'distributed-llama-server.log'
        self.log_handle=None

    def available(self): return bool(self.binary)

    def status(self):
        running=self.process is not None and self.process.poll() is None
        return {
            'available':self.available(),'binary':self.binary,'running':running,
            'pid':self.process.pid if running else None,'active':self.active,
            'log_path':str(self.log_path),
        }

    def build_command(self,*,alias:str,rpc_endpoints:list[str],host:str='127.0.0.1',port:int=18080,
                      tensor_split:list[float]|None=None,split_mode:str='layer',
                      parallel:int=1,flash_attention:bool=True,fit:bool=True,
                      extra_args:list[str]|None=None):
        if not self.binary: raise RuntimeError('llama-server not found. Set AIM_LLAMA_SERVER or install an RPC-enabled llama.cpp build.')
        model=self.registry.data.get(alias)
        if not model: raise KeyError(alias)
        if not rpc_endpoints: raise ValueError('At least one RPC worker endpoint is required')
        cmd=[self.binary,'-m',model['model_path'],'--host',host,'--port',str(port),
             '--rpc',','.join(rpc_endpoints),'--ctx-size',str(model['ctx_size']),
             '--parallel',str(parallel),'--split-mode',split_mode,'--cont-batching']
        ngl=str(model.get('gpu_layers','all'))
        cmd += ['--gpu-layers',ngl]
        if flash_attention: cmd += ['--flash-attn','on']
        if tensor_split:
            cmd += ['--tensor-split',','.join(str(x) for x in tensor_split),'--fit','off']
        else:
            cmd += ['--fit','on' if fit else 'off']
        cmd += list(model.get('extra_args') or [])
        cmd += list(extra_args or [])
        return cmd

    def start(self,**kwargs):
        if self.process is not None and self.process.poll() is None:
            raise RuntimeError('A distributed cluster is already running; stop it before starting another')
        cmd=self.build_command(**kwargs)
        self.log_path.parent.mkdir(parents=True,exist_ok=True)
        self.log_handle=self.log_path.open('ab',buffering=0)
        self.process=subprocess.Popen(cmd,stdout=self.log_handle,stderr=subprocess.STDOUT, start_new_session=True, env={**os.environ, 'GGML_RPC_NO_RDMA':'1'})
        self.active={
            'alias':kwargs['alias'],'rpc_endpoints':kwargs['rpc_endpoints'],
            'host':kwargs.get('host','127.0.0.1'),'port':kwargs.get('port',18080),
            'tensor_split':kwargs.get('tensor_split'),'split_mode':kwargs.get('split_mode','layer'),
            'started_at':time.time(),'command':cmd,
        }
        time.sleep(0.8)
        if self.process.poll() is not None:
            active=self.active; self.active=None
            raise RuntimeError(f'llama-server exited immediately. Inspect {self.log_path}. Command: {active["command"]}')
        return self.status()

    def stop(self):
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        if self.log_handle:
            try:self.log_handle.close()
            except Exception:pass
            self.log_handle=None
        self.process=None; self.active=None
        return self.status()

    @property
    def base_url(self):
        if not self.active: return None
        return f'http://{self.active["host"]}:{self.active["port"]}'
