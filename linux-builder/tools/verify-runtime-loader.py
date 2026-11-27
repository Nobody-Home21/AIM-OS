#!/usr/bin/env python3
"""Check relocatable ELF paths and loader closure in a proc-less build chroot."""
from pathlib import Path
import re
import subprocess
import sys

BIN = Path('/opt/llama.cpp/build/bin')
EXECUTABLES = ('llama-server', 'llama-cli', 'llama', 'llama-bench', 'ggml-rpc-server')


def verify(rootfs):
    root = Path(rootfs)
    if not root.is_absolute() or root == Path('/') or not root.is_dir() or root.is_symlink():
        raise ValueError('Expected an absolute disposable build root, never / or a symlink')
    directory = root / BIN.relative_to('/')
    print('Checking actual ELF runtime paths and target Debian loader closure.', flush=True)
    print('Target /proc/self/exe available: ' + str((root / 'proc/self/exe').exists()), flush=True)
    paths = [directory / name for name in EXECUTABLES]
    paths.extend(sorted(p for p in directory.glob('*.so*') if not p.is_symlink()))
    if not any(p.name.startswith('libllama-server-impl.so') for p in paths):
        raise ValueError('Missing built server implementation library: libllama-server-impl.so')
    for path in paths:
        if not path.is_file() or path.is_symlink() or path.resolve().parent != directory.resolve():
            raise ValueError('Missing or unsafe runtime ELF: ' + str(path))
        target = str(BIN / path.name)
        dynamic = subprocess.run(['chroot', str(root), 'readelf', '-d', target],
                                 capture_output=True, text=True, check=True).stdout
        entries = []
        for line in dynamic.splitlines():
            if '(RPATH)' in line or '(RUNPATH)' in line:
                match = re.search(r'\[([^]]*)\]', line)
                if match:
                    entries.extend(match.group(1).split(':'))
        if not entries or any(entry not in ('$ORIGIN', '${ORIGIN}') for entry in entries):
            raise ValueError(f'{target}: expected origin-only ELF RPATH/RUNPATH, got {entries!r}')
        print(f'{target}: ELF search path {entries!r}', flush=True)
        # Scope the workaround to the chroot. Existing LD_LIBRARY_PATH is
        # replaced, never appended; no environment changes reach the appliance.
        loaded = subprocess.run(['chroot', str(root), '/usr/bin/env',
                                 'LD_LIBRARY_PATH=' + str(BIN), 'ldd', target],
                                capture_output=True, text=True)
        print(loaded.stdout, end='', flush=True)
        if loaded.stderr:
            print(loaded.stderr, end='', file=sys.stderr, flush=True)
        if loaded.returncode or 'not found' in loaded.stdout or 'not found' in loaded.stderr:
            raise ValueError('Unresolved target Debian loader closure: ' + target)
    print(f'Validated {len(paths)} runtime ELF files; no global loader override installed.', flush=True)


if __name__ == '__main__':
    try:
        if len(sys.argv) != 2:
            raise ValueError('usage: verify-runtime-loader.py /absolute/disposable/rootfs')
        verify(sys.argv[1])
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print('ERROR: AIM OS runtime loader verification: ' + str(error), file=sys.stderr)
        raise SystemExit(1)
