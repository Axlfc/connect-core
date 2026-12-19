#!/usr/bin/env python3
"""Opt-in host-side Cognito Live AXLLM client. No automatic capture or actions."""
from __future__ import annotations

import argparse
import base64
import http.client
import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Iterator

MODEL = 'AXERA-TECH/Qwen3.5-2B'
MAX_IMAGE_BYTES = 4 * 1024 * 1024
MAX_STREAM_BYTES = 2 * 1024 * 1024
MAX_LINE_BYTES = 256 * 1024
MAX_PROMPT_CHARS = 2048


class ProtocolError(RuntimeError):
    pass


class VisibleText:
    """Suppress reasoning even when opening/closing tags span arbitrary deltas."""
    def __init__(self) -> None:
        self.pending = ''
        self.thinking = False

    def feed(self, fragment: str) -> str:
        self.pending += fragment
        output = []
        while self.pending:
            if self.pending.startswith('<think>'):
                if self.thinking:
                    raise ProtocolError('nested reasoning tag')
                self.thinking = True
                self.pending = self.pending[7:]
            elif self.pending.startswith('</think>'):
                if not self.thinking:
                    raise ProtocolError('unexpected reasoning closing tag')
                self.thinking = False
                self.pending = self.pending[8:]
            elif any(tag.startswith(self.pending) for tag in ('<think>', '</think>')):
                break
            else:
                boundary = self.pending.find('<', 1)
                if boundary < 0:
                    boundary = len(self.pending)
                part, self.pending = self.pending[:boundary], self.pending[boundary:]
                if not self.thinking:
                    output.append(part)
        return ''.join(output)

    def finish(self) -> str:
        if self.thinking or self.pending:
            raise ProtocolError('incomplete reasoning delimiter or block')
        return ''


def sse_events(lines: Iterable[bytes]) -> Iterator[str]:
    """Accept standard SSE data fields, comments, and CRLF; enforce byte limits."""
    data: list[str] = []
    size = 0
    for raw in lines:
        size += len(raw)
        if len(raw) > MAX_LINE_BYTES or size > MAX_STREAM_BYTES:
            raise ProtocolError('SSE size limit exceeded')
        try:
            line = raw.decode('utf-8').rstrip('\r\n')
        except UnicodeDecodeError as exc:
            raise ProtocolError('invalid SSE encoding') from exc
        if not line:
            if data:
                yield '\n'.join(data)
                data.clear()
        elif line == 'data' or line.startswith('data:'):
            value = line.partition(':')[2]
            data.append(value[1:] if value.startswith(' ') else value)
    if data:
        yield '\n'.join(data)


@dataclass(frozen=True)
class Result:
    answer: str
    elapsed: float
    first_visible: float
    chunks: int
    finish_reason: str | None


def consume(lines: Iterable[bytes], start: float,
            on_text: Callable[[str], None] | None = None) -> Result:
    parser = VisibleText()
    visible: list[str] = []
    first_visible = None
    finish_reason = None
    chunks = 0
    done = False
    for event in sse_events(lines):
        if event.strip() == '[DONE]':
            done = True
            break
        try:
            obj = json.loads(event)
            if not isinstance(obj, dict) or 'error' in obj:
                raise ValueError('error event')
            choices = obj['choices']
            if not isinstance(choices, list):
                raise ValueError('invalid choices')
            if not choices:  # Optional usage-only chunk.
                continue
            if len(choices) != 1 or choices[0].get('index', 0) != 0:
                raise ValueError('unexpected choices')
            choice = choices[0]
            delta = choice.get('delta', {})
            fragment = delta.get('content')
            if fragment is not None and not isinstance(fragment, str):
                raise ValueError('non-text delta')
            reason = choice.get('finish_reason')
            if reason is not None:
                if reason != 'stop':
                    raise ProtocolError('generation did not finish normally')
                finish_reason = reason
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ProtocolError('malformed or error SSE event') from exc
        chunks += 1
        if fragment:
            piece = parser.feed(fragment)
            if piece:
                visible.append(piece)
                if first_visible is None and piece.strip():
                    first_visible = time.monotonic() - start
                if on_text:
                    on_text(piece)
    if not done:
        raise ProtocolError('SSE closed without [DONE]')
    parser.finish()
    answer = ''.join(visible).strip()
    if not answer or first_visible is None:
        raise ProtocolError('no final visible answer')
    return Result(answer, time.monotonic() - start, first_visible, chunks, finish_reason)


def image_part(path: Path) -> dict:
    if not path.is_file():
        raise ValueError('image must be a regular file')
    with path.open('rb') as file:
        data = file.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError('image too large (maximum 4 MiB)')
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        mime = 'image/png'
    elif data.startswith(b'\xff\xd8\xff'):
        mime = 'image/jpeg'
    else:
        raise ValueError('only PNG and JPEG are supported')
    encoded = base64.b64encode(data).decode('ascii')
    return {'type': 'image_url', 'image_url': {'url': f'data:{mime};base64,{encoded}'}}


def payload(prompt: str, image: Path | None, max_tokens: int = 256) -> dict:
    if not prompt.strip() or len(prompt) > MAX_PROMPT_CHARS:
        raise ValueError('prompt must contain 1–2048 characters')
    if not 1 <= max_tokens <= 512:
        raise ValueError('max_tokens must be 1–512')
    content: str | list = prompt
    if image is not None:
        content = [image_part(image), {'type': 'text', 'text': prompt}]
    return {'model': MODEL, 'messages': [{'role': 'user', 'content': content}],
            'max_tokens': max_tokens, 'stream': True}


def infer(prompt: str, image: Path | None = None, *, port: int = 18765,
          max_tokens: int = 256, timeout: float = 60,
          on_text: Callable[[str], None] | None = None) -> Result:
    if not 1 <= port <= 65535 or not 1 <= timeout <= 180:
        raise ValueError('invalid port or timeout')
    body = json.dumps(payload(prompt, image, max_tokens)).encode('utf-8')
    start = time.monotonic()
    deadline = start + timeout
    # Fixed loopback endpoint. http.client does not follow redirects or env proxies.
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=timeout)
    try:
        conn.request('POST', '/v1/chat/completions', body=body,
                     headers={'Content-Type': 'application/json', 'Accept': 'text/event-stream'})
        response = conn.getresponse()
        if response.status != 200:
            raise ProtocolError(f'HTTP {response.status}')
        # AXLLM may emit duplicate identical Content-Type headers. http.client
        # joins duplicate values in getheader(), so inspect all values instead.
        media_types = [
            part.split(';', 1)[0].strip().lower()
            for name, value in response.getheaders()
            if name.lower() == 'content-type'
            for part in value.split(',')
        ]
        if not media_types or any(kind != 'text/event-stream' for kind in media_types):
            raise ProtocolError('expected text/event-stream')
        def lines() -> Iterator[bytes]:
            while True:
                if time.monotonic() >= deadline:
                    raise TimeoutError('request deadline exceeded')
                # Inactivity timeout plus deadline between complete SSE lines.
                if conn.sock is not None:
                    conn.sock.settimeout(max(0.001, deadline - time.monotonic()))
                raw = response.readline(MAX_LINE_BYTES + 1)
                if not raw:
                    return
                yield raw
        return consume(lines(), start, on_text)
    finally:
        conn.close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--prompt', required=True)
    ap.add_argument('--image', type=Path)
    ap.add_argument('--port', type=int, default=18765)
    ap.add_argument('--max-tokens', type=int, default=256)
    ap.add_argument('--timeout', type=float, default=60)
    ap.add_argument('--live', action='store_true', help='emit visible deltas; incomplete output is possible on error')
    args = ap.parse_args()
    try:
        result = infer(args.prompt, args.image, port=args.port, max_tokens=args.max_tokens,
                       timeout=args.timeout,
                       on_text=(lambda part: print(part, end='', flush=True)) if args.live else None)
    except (OSError, ValueError, ProtocolError, http.client.HTTPException) as exc:
        if args.live:
            print(flush=True)
        print(f'COG_AXERA=FAIL ({type(exc).__name__}: {exc})', file=sys.stderr)
        return 1
    if args.live:
        print()
    else:
        print(result.answer)
    print(f'SSE_DONE=True FIRST_VISIBLE_SECONDS={result.first_visible:.3f} '
          f'ELAPSED_SECONDS={result.elapsed:.3f} CHUNKS={result.chunks} '
          f'FINISH_REASON={result.finish_reason or "unknown"} COG_AXERA=PASS', file=sys.stderr)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
