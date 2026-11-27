#!/usr/bin/env bash
# Worker model registration. Requires explicit model family and task from audio.cpp docs.
set -euo pipefail
umask 077
[[ ${EUID:-9999} -eq 0 ]] || { echo 'Run as root on the Collaborator worker' >&2; exit 1; }
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PYTHON=/opt/aim-mesh/.venv/bin/python
[[ -x "$PYTHON" ]] || { echo 'AIM Mesh Python environment not found' >&2; exit 1; }
[[ $# -gt 0 ]] || { echo 'Usage: --inspect MODEL | --list | --add --id ID --family FAMILY --task tts|asr --model MODEL [--start] | --install-binary PATH' >&2; exit 2; }
"$PYTHON" - "$HERE/audio_bridge_v21.py" "$@" <<'PY'
import importlib.util, json, os, pathlib, re, shutil, subprocess, sys, tempfile, time
mod_file=sys.argv[1]; args=sys.argv[2:]
spec=importlib.util.spec_from_file_location('audio_bridge_v21',mod_file)
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
config=pathlib.Path('/etc/aim-os/audio-cpp.json')
backup=pathlib.Path('/var/lib/aim-os/hf21-audio-config-backups')
def die(msg):raise SystemExit(msg)
if args[0]=='--inspect' and len(args)==2:
    p=pathlib.Path(args[1]).resolve(strict=True)
    print(json.dumps(module.gguf_metadata(p,('general.architecture','audiocpp.family','audiocpp.task')),indent=2))
    sys.exit(0)
if args[0]=='--list' and len(args)==1:
    print(json.dumps(module.audio_config(config),indent=2));sys.exit(0)
if args[0]=='--install-binary' and len(args)==2:
    source=pathlib.Path(args[1]).resolve(strict=True)
    if not source.is_file() or not os.access(source,os.X_OK):die('Provide a built executable audiocpp_server binary')
    target=pathlib.Path('/usr/local/bin/audiocpp_server')
    target.parent.mkdir(parents=True,exist_ok=True)
    shutil.copyfile(source,target)
    os.chown(target,0,0);os.chmod(target,0o755)
    print('Installed audio.cpp server binary. Run --add with an explicitly supported family/task to configure a model.')
    sys.exit(0)
if args[0]!='--add':die('Unknown operation')
params={}; start=False; it=iter(args[1:])
for key in it:
    if key=='--start':start=True;continue
    if key not in ('--id','--family','--task','--model'):die(f'Unexpected option {key}')
    if key in params:die(f'Duplicate {key}')
    params[key]=next(it,None)
if any(not params.get(k) for k in ('--id','--family','--task','--model')):die('Specify --id, --family, --task, --model')
mid=params['--id'];family=params['--family'];task=params['--task']
if not re.fullmatch(r'[A-Za-z0-9_.-]{1,128}',mid):die('Invalid model ID')
if not re.fullmatch(r'[a-z0-9_]{2,64}',family):die('Invalid model family')
if task not in {'tts','asr'}:die('HF21 supports only tts/asr tasks; use a task-specific audio.cpp integration for other families')
path=pathlib.Path(params['--model']).resolve(strict=True)
if not path.is_file() and not path.is_dir():die('Model must be a GGUF file or package directory')
if not any(path.is_relative_to(pathlib.Path(p)) for p in ('/var/cache/aim-os/models','/var/lib/aim-os/models')):
    die('Model must be stored under an AIM OS managed model directory')
meta=module.gguf_metadata(module.model_gguf_path(path),('general.architecture','audiocpp.family'))
if meta.get('general.architecture')!='audiocpp':die('Model does not declare audio.cpp GGUF architecture')
if meta.get('audiocpp.family') and meta['audiocpp.family']!=family:die('Requested family does not match GGUF metadata')
if not os.access(module.model_gguf_path(path),os.R_OK):die('Cannot read model')
if start and not os.path.isfile('/usr/local/bin/audiocpp_server'):die('Install audiocpp_server first')
data=module.audio_config(config)
models=[x for x in (data.get('models') or []) if isinstance(x,dict) and x.get('id')!=mid]
models.append({'id':mid,'family':family,'path':str(path),'task':task,'mode':'offline'})
data.update({'host':'127.0.0.1','port':18082,'backend':data.get('backend') or 'cpu','lazy_load':True,'max_loaded_models':1,'idle_unload_ms':60000,'models':models,'ui':False})
config.parent.mkdir(parents=True,exist_ok=True);backup.mkdir(parents=True,exist_ok=True)
if config.exists():shutil.copy2(config,backup/f'audio-cpp-{int(time.time())}.json')
fd,tmp=tempfile.mkstemp(prefix='.audio-cpp-',suffix='.json',dir=config.parent)
try:
    with os.fdopen(fd,'w') as f:
        json.dump(data,f,indent=2);f.flush();os.fsync(f.fileno())
    import grp
    try: gid=grp.getgrnam('aimmesh').gr_gid
    except KeyError:gid=0
    os.chown(tmp,0,gid);os.chmod(tmp,0o640);os.replace(tmp,config)
finally:
    pathlib.Path(tmp).unlink(missing_ok=True)
print(f'Registered {mid} for {task} with family {family}; audio.cpp configured on loopback only')
if start:
    subprocess.run(['systemctl','daemon-reload'],check=True)
    subprocess.run(['systemctl','enable','--now','aim-os-audio-cpp.service'],check=True)
    subprocess.run(['systemctl','restart','aim-os-audio-cpp.service'],check=True)
    subprocess.run(['systemctl','is-active','--quiet','aim-os-audio-cpp.service'],check=True)
    print('audio.cpp service is active. Check health at http://127.0.0.1:18082/health')
else: print('Service remains unchanged; add --start to explicitly start and enable audio.cpp')
PY
