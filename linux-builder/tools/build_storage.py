#!/usr/bin/env python3
"""Disk-backed private workspaces and explicit per-filesystem capacity checks."""
import argparse
from collections import defaultdict
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile

GiB = 1024**3
RESERVE = 512 * 1024**2
DEFAULTS = ('/var/lib/aim-os-iso-builder/work', '/var/cache/aim-os-iso-builder/work', '/var/tmp')


def filesystem(path):
    resolved = str(Path(path).resolve())
    matches = []
    for line in Path('/proc/self/mountinfo').read_text().splitlines():
        left, right = line.split(' - ', 1)
        mount = left.split()[4].replace('\\040', ' ').replace('\\134', '\\')
        if resolved == mount or resolved.startswith(mount.rstrip('/') + '/'):
            matches.append((len(mount), right.split()[0]))
    return max(matches)[1] if matches else 'unknown'


def check_space(demands, reserve=RESERVE):
    """Sum simultaneous allocations on the same filesystem, reserve only once."""
    groups = defaultdict(lambda: {'bytes': 0, 'paths': []})
    for path, needed in demands:
        path = Path(path)
        group = groups[path.stat().st_dev]
        group['bytes'] += needed
        group['paths'].append(path)
    for group in groups.values():
        path = group['paths'][0]
        info = os.statvfs(path)
        free = info.f_bavail * info.f_frsize
        required = group['bytes'] + reserve
        print(f'[AIM storage] {path}: free={free / GiB:.2f} GiB, required={required / GiB:.2f} GiB, '
              f'free-inodes={info.f_favail}, filesystem={filesystem(path)}', file=sys.stderr)
        if free < required or (info.f_files and info.f_favail < 4096):
            raise ValueError(f'Insufficient disk space or free inodes at {path}; free {free / GiB:.2f} GiB, '
                             f'required {required / GiB:.2f} GiB. Free space on this filesystem or set '
                             'AIM_BUILD_WORK_BASE to a larger Linux disk. No files were deleted automatically.')


def allocate(purpose, bases=None):
    bases = bases or ([os.environ['AIM_BUILD_WORK_BASE']] if os.environ.get('AIM_BUILD_WORK_BASE') else DEFAULTS)
    issues = []
    for raw in bases:
        base = Path(raw)
        work = None
        try:
            if not base.is_absolute() or base == Path('/') or base.is_symlink():
                raise ValueError('workspace base must be an absolute non-root directory, not a symlink')
            base.mkdir(parents=True, mode=0o700, exist_ok=True)
            info = base.stat()
            shared_sticky = info.st_uid == 0 and info.st_mode & stat.S_IWOTH and info.st_mode & stat.S_ISVTX
            if (info.st_uid != os.geteuid() and not shared_sticky) or (info.st_mode & stat.S_IWOTH and not info.st_mode & stat.S_ISVTX):
                raise ValueError('workspace base must be owned by the caller and not insecurely writable')
            kind = filesystem(base)
            if kind in ('tmpfs', 'ramfs', 'devtmpfs', '9p', 'drvfs', 'ntfs', 'fuseblk'):
                raise ValueError('workspace must use a Linux disk filesystem, not ' + kind)
            check_space([(base, 4 * GiB if purpose in ('iso', 'verify') else GiB)])
            work = Path(tempfile.mkdtemp(prefix='aim-' + purpose + '.', dir=base))
            work.chmod(0o700)
            print(f'[AIM storage] Disk-backed {purpose} workspace: {work}', file=sys.stderr)
            return work
        except (OSError, ValueError) as error:
            if work is not None:
                shutil.rmtree(work)
            issues.append(f'{base}: {error}')
    raise ValueError('No usable build workspace:\n  ' + '\n  '.join(issues))


def show(paths):
    for raw in paths:
        path = Path(raw)
        while not path.is_dir() and path.parent != path:
            path = path.parent
        if path.is_dir():
            try:
                check_space([(path, 0)], reserve=0)
            except (OSError, ValueError) as error:
                print('[AIM storage] ' + str(error), file=sys.stderr)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    alloc = sub.add_parser('allocate'); alloc.add_argument('purpose', choices=('iso', 'slim', 'verify'))
    probe = sub.add_parser('show'); probe.add_argument('paths', nargs='+')
    args = parser.parse_args()
    try:
        if args.command == 'allocate':
            print(allocate(args.purpose))
        else:
            show(args.paths)
    except (OSError, ValueError) as error:
        print('ERROR: AIM OS build storage: ' + str(error), file=sys.stderr)
        raise SystemExit(73)
