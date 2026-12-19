import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import cognito_live_axera as c


def event(content=None, *, finish=None, ident='different-id'):
    obj = {'id': ident, 'choices': [{'index': 0, 'delta': {'content': content}, 'finish_reason': finish}]}
    return [b'data: ' + json.dumps(obj).encode() + b'\r\n', b'\r\n']


def stream(*fragments, done=True, finish=None):
    lines = []
    for i, fragment in enumerate(fragments):
        lines += event(fragment, ident=f'id-{i}')
    if finish is not None:
        lines += event(finish=finish)
    if done:
        lines += [b'data: [DONE]\n', b'\n']
    return lines


class ProtocolTests(unittest.TestCase):
    def consume(self, lines, sink=None):
        return c.consume(lines, time.monotonic(), sink)

    def test_exact_answer_id_churn_split_reasoning(self):
        seen = []
        r = self.consume(stream('<th', 'ink>private', '</th', 'ink>\n', '4'), seen.append)
        self.assertEqual(r.answer, '4')
        self.assertEqual(''.join(seen).strip(), '4')
        self.assertIsNone(r.finish_reason)

    def test_every_tag_split(self):
        raw = '<think>hidden</think>circle; square'
        for i in range(len(raw) + 1):
            with self.subTest(i=i):
                self.assertEqual(self.consume(stream(raw[:i], raw[i:])).answer, 'circle; square')
        self.assertEqual(self.consume(stream(*raw)).answer, 'circle; square')

    def test_missing_done(self):
        with self.assertRaises(c.ProtocolError):
            self.consume(stream('4', done=False))

    def test_unclosed_thinking(self):
        with self.assertRaises(c.ProtocolError):
            self.consume(stream('<think>hidden'))

    def test_reasoning_only(self):
        with self.assertRaises(c.ProtocolError):
            self.consume(stream('<think>hidden</think>'))

    def test_partial_delimiter(self):
        with self.assertRaises(c.ProtocolError):
            self.consume(stream('answer<thi'))

    def test_length(self):
        with self.assertRaises(c.ProtocolError):
            self.consume(stream('partial', finish='length'))

    def test_stop(self):
        self.assertEqual(self.consume(stream('ok', finish='stop')).finish_reason, 'stop')

    def test_bad_json(self):
        with self.assertRaises(c.ProtocolError):
            self.consume([b'data: not-json\n', b'\n'])

    def test_error_event(self):
        with self.assertRaises(c.ProtocolError):
            self.consume([b'data: {"error":{}}\n', b'\n'])

    def test_comments_and_multiline(self):
        self.assertEqual(list(c.sse_events([b': keepalive\r\n', b'data: one\n', b'data: two\n', b'\n'])), ['one\ntwo'])

    def test_oversized_line(self):
        with self.assertRaises(c.ProtocolError):
            self.consume([b'x' * (c.MAX_LINE_BYTES + 1)])

    def test_reasoning_field_not_visible(self):
        data = [b'data: {"choices":[{"delta":{"reasoning_content":"secret"},"index":0}]}\n', b'\n']
        self.assertEqual(self.consume(data + stream('4')).answer, '4')

    def test_payload_and_limits(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'test.png'
            path.write_bytes(b'\x89PNG\r\n\x1a\n')
            p = c.payload('describe', path)
            self.assertTrue(p['messages'][0]['content'][0]['image_url']['url'].startswith('data:image/png;base64,'))
            path.write_bytes(b'not png')
            with self.assertRaises(ValueError):
                c.payload('describe', path)
            with self.assertRaises(ValueError):
                c.payload('x', None, 513)
            with self.assertRaises(ValueError):
                c.payload('', None)


class HTTPTests(unittest.TestCase):
    def run_http(self, headers):
        observed = {}
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                observed['path'] = self.path
                observed['body'] = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                self.send_response(200)
                for value in headers:
                    self.send_header('Content-Type', value)
                self.end_headers()
                try:
                    for line in stream('<think>hidden</think>', '4'):
                        self.wfile.write(line)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            self.assertEqual(c.infer('2+2', port=server.server_port).answer, '4')
            self.assertEqual(observed['path'], '/v1/chat/completions')
            self.assertTrue(observed['body']['stream'])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_http_loopback(self):
        self.run_http(['text/event-stream'])

    def test_http_duplicate_sse_content_type(self):
        # AXLLM emits repeated Content-Type headers in its streaming response.
        self.run_http(['text/event-stream', 'text/event-stream'])

    def test_http_combined_sse_content_type(self):
        self.run_http(['text/event-stream; charset=utf-8, text/event-stream'])

    def test_http_conflicting_content_type(self):
        with self.assertRaisesRegex(c.ProtocolError, 'expected text/event-stream'):
            self.run_http(['text/event-stream', 'application/json'])

    def test_http_missing_content_type(self):
        with self.assertRaisesRegex(c.ProtocolError, 'expected text/event-stream'):
            self.run_http([])


if __name__ == '__main__':
    unittest.main()
