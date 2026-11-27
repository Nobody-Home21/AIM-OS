#!/usr/bin/env python3
"""Shared headless package policy for planning, caches and final media checks."""
import argparse
from pathlib import Path
import sys

PROHIBITED = frozenset(('cups', 'cups-daemon', 'cups-browsed', 'sane-utils', 'bluez',
    'avahi-daemon', 'network-manager', 'task-desktop', 'pipewire', 'pulseaudio',
    'xserver-xorg', 'xserver-xorg-core'))


def validate(packages, context='package set'):
    rejected = sorted({name.strip().split(':', 1)[0] for name in packages} & PROHIBITED)
    if rejected:
        raise ValueError('Headless policy rejected ' + context + ': ' + ', '.join(rejected) +
                         '. Resolve the requesting dependency; do not remove required archives or bypass verification.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('names', type=Path)
    args = parser.parse_args()
    try:
        validate(args.names.read_text().splitlines(), str(args.names))
    except (ValueError, OSError) as error:
        print('ERROR: ' + str(error), file=sys.stderr)
        raise SystemExit(1)
