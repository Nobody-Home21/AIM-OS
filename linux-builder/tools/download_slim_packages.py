#!/usr/bin/env python3
"""Resolve signed Debian packages without unpacking them or configuring the host."""
import argparse
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
from build_storage import check_space
from headless_policy import validate as validate_headless

APT_GET = '/usr/bin/apt-get'


def configuration(root, suite, mirror, keyring):
    root = Path(root).absolute()
    if any(c in str(root) + str(keyring) for c in '\\"\n\r'):
        raise ValueError('Unsupported quote, backslash or newline in APT workspace/keyring path')
    if not re.fullmatch('[a-z0-9][a-z0-9+.-]*', suite) or not re.fullmatch(r'https?://[^\s\[\]]+', mirror):
        raise ValueError('Invalid Debian suite or mirror')
    if any(c.isspace() for c in str(keyring)):
        raise ValueError('APT signing keyring path must not contain whitespace')
    if not Path(keyring).is_file():
        raise ValueError('Debian signing keyring not found: ' + str(keyring))
    for directory in ('etc/apt/apt.conf.d', 'etc/apt/sources.list.d', 'etc/apt/preferences.d',
                      'etc/apt/trusted.gpg.d', 'state/lists/partial', 'archives/partial', 'log'):
        (root / directory).mkdir(parents=True, exist_ok=True)
    (root / 'state/status').write_text('')
    (root / 'etc/apt/apt.conf').write_text('')
    (root / 'etc/apt/preferences').write_text('')
    (root / 'etc/apt/sources.list').write_text(
        f'deb [arch=amd64 signed-by={Path(keyring).resolve()}] {mirror} {suite} main contrib non-free non-free-firmware\n')
    values = {'Dir': str(root), 'Dir::Etc': str(root / 'etc/apt'),
              'Dir::Etc::parts': str(root / 'etc/apt/apt.conf.d'),
              'Dir::Etc::main': str(root / 'etc/apt/apt.conf'),
              'Dir::Etc::sourcelist': str(root / 'etc/apt/sources.list'),
              'Dir::Etc::sourceparts': str(root / 'etc/apt/sources.list.d'),
              'Dir::Etc::preferences': str(root / 'etc/apt/preferences'),
              'Dir::Etc::preferencesparts': str(root / 'etc/apt/preferences.d'),
              'Dir::Etc::trusted': str(root / 'etc/apt/trusted.gpg'),
              'Dir::Etc::trustedparts': str(root / 'etc/apt/trusted.gpg.d'),
              'Dir::State': str(root / 'state'), 'Dir::State::status': str(root / 'state/status'),
              'Dir::State::lists': str(root / 'state/lists'),
              'Dir::State::extended_states': str(root / 'state/extended_states'),
              'Dir::Cache::archives': str(root / 'archives'),
              'Dir::Cache::pkgcache': '', 'Dir::Cache::srcpkgcache': '', 'Dir::Log': str(root / 'log'),
              'APT::Architecture': 'amd64', 'APT::Install-Recommends': 'false',
              'APT::Install-Suggests': 'false', 'APT::Sandbox::User': 'root',
              'Acquire::Languages': 'none', 'Acquire::Retries': '3',
              'APT::Get::AllowUnauthenticated': 'false', 'Acquire::AllowInsecureRepositories': 'false'}
    config = root / 'isolated-apt.conf'
    config.write_text('\n'.join(f'{key} "{value}";' for key, value in values.items()) +
                      '\n#clear APT::Architectures;\nAPT::Architectures { "amd64"; };\n')
    return config


def plan_archives(output):
    archives = []
    for line in output.splitlines():
        if line.startswith("'"):
            fields = shlex.split(line)
            if len(fields) < 4 or not fields[2].isdigit() or Path(fields[1]).name != fields[1]:
                raise ValueError('Malformed APT download plan: ' + line)
            archives.append({'uri': fields[0], 'filename': fields[1], 'package': fields[1].split('_', 1)[0], 'bytes': int(fields[2])})
    if not archives:
        raise ValueError('APT produced an empty archive download plan')
    return archives


def download(root, suite, mirror, packages, output, cache, keyring):
    root, output, cache = map(lambda p: Path(p).absolute(), (root, output, cache))
    if not packages or any(not re.fullmatch('[a-z0-9][a-z0-9+.-]*', p) for p in packages):
        raise ValueError('Expected explicit Debian package names')
    config = configuration(root, suite, mirror, keyring)
    env = {**os.environ, 'APT_CONFIG': str(config), 'LC_ALL': 'C', 'DEBIAN_FRONTEND': 'noninteractive'}
    subprocess.run([APT_GET, '--error-on=any', 'update'], env=env, check=True)
    base = [APT_GET, '--yes', '--download-only', '--no-install-recommends', '--no-install-suggests']
    plan = subprocess.run([*base, '--print-uris', 'install', *packages], env=env,
                          check=True, capture_output=True, text=True)
    archives = plan_archives(plan.stdout)
    validate_headless([p['package'] for p in archives], 'resolved APT dependency plan')
    needed = sum(p['bytes'] for p in archives)
    # Downloads move into OUTPUT. Reserve a second compressed copy for the cache
    # and account for separate source/output filesystems during the move.
    demands = [(root, needed), (cache, needed + needed // 20)]
    if output.stat().st_dev != root.stat().st_dev:
        demands.append((output, needed))
    check_space(demands)
    (root / 'download-plan.json').write_text(json.dumps({'archive_count': len(archives),
        'download_bytes': needed, 'archives': archives}, indent=2) + '\n')
    print(f'[AIM slim] Download only: {len(archives)} archives, {needed} compressed bytes; no payload extraction.', flush=True)
    subprocess.run([*base, 'install', *packages], env=env, check=True)
    for item in archives:
        path = root / 'archives' / item['filename']
        if not path.is_file() or path.stat().st_size != item['bytes']:
            raise ValueError('Incomplete downloaded archive: ' + str(path))
    if (root / 'state/status').read_text():
        raise ValueError('Download-only resolver unexpectedly changed its package status database')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('root', 'suite', 'mirror', 'output', 'cache'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--keyring', default='/usr/share/keyrings/debian-archive-keyring.gpg')
    parser.add_argument('packages', nargs='+')
    args = parser.parse_args()
    try:
        download(args.root, args.suite, args.mirror, args.packages, args.output, args.cache, args.keyring)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print('ERROR: AIM OS isolated package download: ' + str(error), file=sys.stderr)
        raise SystemExit(1)
