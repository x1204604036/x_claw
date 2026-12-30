"""Fetch behavior without contacting a remote site or private network."""
from email.message import Message
from unittest.mock import patch

from x_claw.knowledge.fetch import URLFetcher


class Response:
    def __init__(self, body=b'x'*100, *, status=200, headers=None):
        self.status, self.body = status, body
        self.headers = Message()
        self.headers['Content-Type'] = 'text/html; charset=utf-8'
        for key, value in (headers or {}).items():
            self.headers.replace_header(key, value) if key in self.headers else self.headers.add_header(key, value)

    def getheader(self, key, default=None):
        return self.headers.get(key, default)

    def read1(self, size):
        result, self.body = self.body[:size], self.body[size:]
        return result


def check_fetch():
    addresses, requests, closed = [], [], []
    response_queue = []

    class Connection:
        def __init__(self, host, **kwargs):
            self.host, self.sock = host, None

        def request(self, method, target, headers):
            requests.append((self.host, target, headers))
            self._create_connection((self.host, 443), 10)

        def getresponse(self):
            return response_queue.pop(0)

        def close(self):
            closed.append(self.host)

    def connect(target, *args):
        addresses.append(target)

    def fail(fn):
        try:
            fn()
        except ValueError:
            return
        raise AssertionError('Invalid response accepted')

    with patch('x_claw.knowledge.fetch.resolve_public', return_value='93.184.216.34') as resolve, \
         patch('http.client.HTTPSConnection', Connection), patch('socket.create_connection', connect):
        response_queue.extend([Response(status=302, headers={'Location':'/next'}), Response()])
        result = URLFetcher()._fetch('https://example.com/start')
        assert result.url == 'https://example.com/next' and len(result.body) == 100
        assert addresses == [('93.184.216.34',443)]*2 and requests[1][1] == '/next'
        assert requests[0][0] == 'example.com' and len(closed) == 2
        assert resolve.call_count == 2, 'Every redirect must validate DNS again'
        response_queue.append(Response(status=302, headers={'Location':'http://127.0.0.1/private'}))
        fail(lambda: URLFetcher()._fetch('https://example.com/start'))
        response_queue.append(Response(body=b'x'*101))
        fail(lambda: URLFetcher(max_bytes=100)._fetch('https://example.com/start'))
        for headers in ({'Content-Length':'101'}, {'Content-Type':'application/pdf'}, {'Content-Encoding':'gzip'}):
            response_queue.append(Response(headers=headers))
            fail(lambda: URLFetcher(max_bytes=100)._fetch('https://example.com/start'))
        response_queue.append(Response(status=403))
        fail(lambda: URLFetcher()._fetch('https://example.com/start'))
        response_queue.extend(Response(status=302,headers={'Location':'/loop'}) for _ in range(6))
        fail(lambda: URLFetcher()._fetch('https://example.com/start'))
    print('knowledge fetch: ok')
