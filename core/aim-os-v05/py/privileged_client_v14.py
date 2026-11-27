from __future__ import annotations

import json
import socket
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

SOCKET_PATH = Path('/run/aim-os/privileged-helper.sock')
MAX_STDIN_BYTES = 384 * 1024
MAX_HELPER_TIMEOUT = 4 * 60 * 60
MAX_CAPTURE_CHARS = 32 * 1024 * 1024


@dataclass
class HelperResult:
    returncode: int
    stdout: str = ''
    stderr: str = ''


def _invoke(argv: list[str], *, timeout: float = 1800, on_line: Callable[[str], None] | None = None, stdin_text: str | None = None) -> HelperResult:
    if not isinstance(argv, list) or not argv or not all(isinstance(x, str) for x in argv):
        raise ValueError('privileged helper argv must be a non-empty list of strings')
    if any(any(ch in item for ch in ('\x00', '\r', '\n')) for item in argv):
        raise ValueError('privileged helper argv contains a forbidden control character')
    if stdin_text is not None and (not isinstance(stdin_text, str) or len(stdin_text.encode('utf-8')) > MAX_STDIN_BYTES):
        raise ValueError('privileged helper stdin payload is invalid or too large')
    payload = {'argv': argv, 'timeout': max(5, min(int(timeout), MAX_HELPER_TIMEOUT))}
    if stdin_text is not None:
        payload['stdin'] = stdin_text
    request = json.dumps(payload, separators=(',', ':'), ensure_ascii=False).encode('utf-8') + b'\n'
    output = deque()
    captured = 0
    rc: int | None = None
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout + 10)
        try:
            sock.connect(str(SOCKET_PATH))
        except OSError as exc:
            raise RuntimeError(f'AIM OS privileged helper broker is unavailable: {exc}') from exc
        sock.sendall(request)
        with sock.makefile('r', encoding='utf-8', errors='replace') as stream:
            for raw in stream:
                try:
                    event = json.loads(raw)
                except Exception as exc:
                    raise RuntimeError(f'Invalid privileged helper broker response: {raw[:240]!r}') from exc
                if not isinstance(event, dict):
                    raise RuntimeError('Invalid privileged helper broker response object')
                kind = str(event.get('type') or '')
                if kind == 'output':
                    line = str(event.get('line') or '')
                    output.append(line)
                    captured += len(line)
                    if captured > MAX_CAPTURE_CHARS and on_line is None:
                        raise RuntimeError('Privileged helper output exceeds capture limit; use streaming for large logs')
                    while captured > MAX_CAPTURE_CHARS:
                        captured -= len(output.popleft())
                    if on_line is not None:
                        on_line(line)
                elif kind == 'error':
                    raise RuntimeError(str(event.get('detail') or 'privileged helper broker error'))
                elif kind == 'exit':
                    if type(event.get('returncode')) is not int:
                        raise RuntimeError('Privileged helper broker omitted a valid exit status')
                    rc = event['returncode']
                    break
    if rc is None:
        raise RuntimeError('AIM OS privileged helper broker closed without an exit status')
    text = ''.join(output)
    return HelperResult(returncode=rc, stdout=text, stderr='')


def run_helper(argv: list[str], *, timeout: float = 1800, stdin_text: str | None = None) -> HelperResult:
    return _invoke(argv, timeout=timeout, stdin_text=stdin_text)


def stream_helper(argv: list[str], on_line: Callable[[str], None], *, timeout: float = MAX_HELPER_TIMEOUT, stdin_text: str | None = None) -> HelperResult:
    return _invoke(argv, timeout=timeout, on_line=on_line, stdin_text=stdin_text)
