#!/usr/bin/env python3
"""Allocate a real device-capable Linux workdir for the disposable Debian chroot.

Creating a c 1:3 inode is *not* evidence that /dev/null is usable: filesystems
mounted `nodev` allow mknod but forbid opening character devices. Test opening
an actual temporary device before spending time bootstrapping Debian.

No remounts, host bind mounts, device-file substitutes, or root filesystem edits.
The caller owns the returned unique 0700 directory and must delete it on exit.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
from typing import Callable, Iterable


DEFAULT_CANDIDATES = (
    '/var/lib/aim-os-iso-builder/chroot-work',
    '/var/cache/aim-os-iso-builder/chroot-work',
    '/var/tmp',
    '/tmp',
)


class WorkspaceError(Exception):
    """Selected candidate cannot securely host a functional target chroot."""


def probe_character_device(work: Path) -> None:
    """Prove a real c 1:3 device is creatable, readable and writable on this mount."""
    p = work / '.aim-chroot-dev-null-probe'
    try:
        os.mknod(p, stat.S_IFCHR | 0o600, os.makedev(1, 3))
        info = os.lstat(p)
        if not stat.S_ISCHR(info.st_mode) or os.major(info.st_rdev) != 1 or os.minor(info.st_rdev) != 3:
            raise WorkspaceError('mknod did not produce the expected /dev/null character device (1:3)')
        flags = os.O_CLOEXEC | getattr(os, 'O_NOFOLLOW', 0)
        # os.open is essential: mode-bit tests and mknod alone both pass on nodev.
        with os.fdopen(os.open(p, os.O_RDONLY | flags), 'rb', closefd=True) as stream:
            if stream.read(1) != b'':
                raise WorkspaceError('device 1:3 did not behave like /dev/null on read')
        with os.fdopen(os.open(p, os.O_WRONLY | flags), 'wb', closefd=True) as stream:
            stream.write(b'AIM chroot device validation\n')
            stream.flush()
    except OSError as exc:
        raise WorkspaceError(
            f'cannot create/open a real /dev/null device ({exc.strerror or exc}); '
            'possible nodev filesystem, unsupported WSL mode, or restricted device permissions'
        ) from exc
    finally:
        p.unlink(missing_ok=True)


def probe_workspace(work: Path) -> None:
    vfs = os.statvfs(work)
    if vfs.f_flag & getattr(os, 'ST_NODEV', 0):
        raise WorkspaceError('filesystem is mounted nodev (device nodes cannot be opened)')
    if vfs.f_flag & getattr(os, 'ST_NOEXEC', 0):
        raise WorkspaceError('filesystem is mounted noexec (compiled executables cannot run)')
    probe_character_device(work)


def allocate(kind: str, candidates: Iterable[str], probe: Callable[[Path], None] = probe_workspace) -> tuple[Path, list[str]]:
    """Try only root-controlled Linux candidates; return (unique workdir, failures)."""
    issues: list[str] = []
    for source in candidates:
        candidate = Path(source)
        try:
            if not candidate.is_absolute() or candidate == Path('/'):
                raise WorkspaceError('workspace base must be an absolute non-root Linux directory')
            if candidate.is_symlink():
                raise WorkspaceError('workspace base is a symlink')
            candidate.mkdir(parents=True, mode=0o700, exist_ok=True)
            info = candidate.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0:
                raise WorkspaceError('workspace base must be a root-owned directory')
            if info.st_mode & stat.S_IWOTH and not info.st_mode & stat.S_ISVTX:
                raise WorkspaceError('world-writable workspace base without sticky bit')
            work = Path(tempfile.mkdtemp(prefix=f'aim-{kind}.', dir=str(candidate)))
            try:
                os.chmod(work, 0o700)
                probe(work)
            except Exception:
                shutil.rmtree(work)
                raise
            return work, issues
        except (OSError, WorkspaceError) as exc:
            issues.append(f'{candidate}: {exc}')
    raise WorkspaceError('No verified device-capable Linux workspace available:\n  ' + '\n  '.join(issues))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('purpose', choices=('runtime', 'wheelhouse'))
    args = parser.parse_args()
    if os.geteuid() != 0:
        print('ERROR: AIM OS target chroot allocation requires root inside WSL.', file=sys.stderr)
        return 1
    override = os.environ.get('AIM_CHROOT_WORK_BASE', '').strip()
    candidates = [override] if override else DEFAULT_CANDIDATES
    try:
        work, failures = allocate(args.purpose, candidates)
    except WorkspaceError as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        print('Use WSL2 with an ext4 Linux-native filesystem (normally /var/lib); '
              'do not place a target chroot under /mnt/c or a nodev /tmp, '
              'and do not change filesystem mount protections.', file=sys.stderr)
        print('Optional: set AIM_CHROOT_WORK_BASE to a Linux-native device-capable '
              'directory and rerun.', file=sys.stderr)
        return 1
    for failure in failures:
        print(f'[AIM chroot] Skipped unusable workdir: {failure}', file=sys.stderr)
    print(f'[AIM chroot] Verified native device-capable chroot workspace: {work}', file=sys.stderr)
    print(work)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
