"""One explicitly installed control-plane runtime; model data is not installation evidence."""
from __future__ import annotations
import contextlib,fcntl,os,shutil,stat
from pathlib import Path
RUNTIMES=('llama_cpp','ollama','docker')
LLAMA_ROOT=Path('/opt/llama.cpp')
OLLAMA_ROOT=Path('/opt/aim-os/runtimes/ollama')
BIN_DIRS=(Path('/usr/local/bin'),Path('/usr/bin'),Path('/bin'))
LOCK=Path('/run/aim-os-runtime.lock')
NAMES={'llama_cpp':('llama','llama-cli','llama-server'),'ollama':('ollama',),'docker':('docker','dockerd')}
<<<<<<< Updated upstream
=======
CONFLICTS={'llama_cpp':('ollama',),'ollama':('llama_cpp',),'docker':()}
LIBRECHAT_METHOD_RUNTIMES={'native':'llama_cpp','docker':'ollama'}
>>>>>>> Stashed changes

def candidates(name):
    if name not in RUNTIMES:raise ValueError('Unsupported runtime: '+str(name))
    paths=[]
    for command in NAMES[name]:
        found=shutil.which(command)
        if found:paths.append(Path(found))
        paths.extend(d/command for d in BIN_DIRS)
    if name=='llama_cpp':paths.extend(LLAMA_ROOT/'build/bin'/n for n in NAMES[name])
    if name=='ollama':paths.append(OLLAMA_ROOT/'bin/ollama')
    return list(dict.fromkeys(paths))

def safe_file(path):
    try:return Path(path).is_file()
    except OSError:return False

def executable(path):
    return safe_file(path) and os.access(path,os.X_OK)

def probe_errors(name):
    errors=[]
    for p in candidates(name):
        try:p.stat()
        except FileNotFoundError:pass
        except OSError as exc:errors.append({'path':str(p),'error':str(exc),'errno':exc.errno})
    return errors

def evidence(name):
    # lstat sees an installed symlink even while its destination is inaccessible.
    found=[]
    for p in candidates(name):
        try:
            mode=p.lstat().st_mode
            if stat.S_ISREG(mode) or stat.S_ISLNK(mode):found.append(str(p))
        except PermissionError:found.append(str(p))  # indeterminate; root helper verifies before mutation
        except OSError:pass
    return found

def binary(name):
    return next((str(p) for p in candidates(name) if executable(p)),None)

def installed():return {name:bool(evidence(name)) for name in RUNTIMES}

def conflicts(name):return [n for n,present in installed().items() if present and n!=name]

def librechat_requirement(method,present=None):
    if method not in LIBRECHAT_METHOD_RUNTIMES:raise ValueError('LibreChat method must be native or docker')
    runtime=LIBRECHAT_METHOD_RUNTIMES[method]
    present=installed() if present is None else present
    present_runtime=bool(present.get(runtime))
    conflict=next((other for other in CONFLICTS[runtime] if present.get(other)),None) if present_runtime else None
    return {'method':method,'runtime':runtime,'present':present_runtime,'installed':present_runtime and conflict is None,'conflict':conflict}

def require_exclusive(name, *, require_installed=False):
    other=conflicts(name)
    if other:raise ValueError('Uninstall '+', '.join(other)+' before installing or using '+name+'. Only one runtime may be installed on this node.')
    if require_installed and not evidence(name):raise ValueError('Install '+name+' explicitly from Runtimes first. Runtime installation is on demand.')

@contextlib.contextmanager
def lock():
    LOCK.parent.mkdir(parents=True,exist_ok=True)
    fd=os.open(LOCK,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'a') as stream:
        try:fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise ValueError('Another runtime or model operation is active. Retry after it completes.')
        try:yield
        finally:fcntl.flock(stream,fcntl.LOCK_UN)

def publish_llama(root, build=None):
    """Publish public code only; never chmod model, credential or agent state trees."""
    root=Path(root)
    if not root.is_dir():return
    root.chmod(0o755)
    build=Path(build) if build is not None else root/'build'
    if build.is_dir():
        for base,dirs,files in os.walk(build,followlinks=False):
            Path(base).chmod(0o755)
            for name in files:
                p=Path(base)/name
                if p.is_symlink():continue
                mode=stat.S_IMODE(p.stat().st_mode)
                p.chmod(0o755 if mode&0o111 else 0o644)
    for name in ('.aim-os-runtime-layout.json','.aim-os-https-enabled','.aim-os-build-provenance.json'):
        p=root/name
        if p.is_file() and not p.is_symlink():p.chmod(0o644)
