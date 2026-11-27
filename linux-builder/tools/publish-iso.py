#!/usr/bin/env python3
"""Publish verified ISO artifacts with rollback on an ordinary rename failure.

Each rename is atomic. A multi-file publication is not power-loss atomic; the
manifest is committed last and checksums detect an interrupted publication.
"""
from pathlib import Path
import json, os, sys


def publish(staged, final):
    staged,final=Path(staged),Path(final)
    suffixes=('', '.sha256', '.manifest.json')
    sources=[Path(str(staged)+s) for s in suffixes]
    targets=[Path(str(final)+s) for s in suffixes]
    if not all(p.is_file() and not p.is_symlink() for p in sources):raise ValueError('Verified staged ISO bundle is incomplete')
    if any(p.is_symlink() or (p.exists() and not p.is_file()) for p in targets):raise ValueError('Publication target must be a regular file')
    data=json.loads(sources[2].read_text());data['output_iso']['path']=str(final.resolve())
    sources[2].write_text(json.dumps(data,indent=2,sort_keys=True)+'\n')
    backups=[];installed=[]
    try:
        for index,target in enumerate(targets):
            if target.exists():
                backup=staged.parent/('previous-'+str(index));os.replace(target,backup);backups.append((backup,target))
        for source,target in zip(sources,targets):
            os.replace(source,target);installed.append((target,source))
    except OSError:
        for target,source in reversed(installed):os.replace(target,source)
        for backup,target in reversed(backups):os.replace(backup,target)
        raise
    for backup,_ in backups:backup.unlink()

if __name__=='__main__':
    publish(*sys.argv[1:])
