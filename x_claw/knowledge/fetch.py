"""Bounded public-web fetches. Connections use validated, pinned DNS addresses."""
import asyncio
import http.client
import ipaddress
import socket
import ssl
import time
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit, urlunsplit, quote


def normalize_url(value: str) -> str:
    if not isinstance(value, str) or len(value) > 4096 or any(ord(c) < 33 or ord(c) == 127 for c in value):
        raise ValueError('URL must be at most 4096 characters without whitespace or controls')
    try:
        parts = urlsplit(value)
        if parts.scheme.lower() not in {'http', 'https'} or not parts.hostname or parts.username is not None or parts.password is not None:
            raise ValueError('Only public HTTP(S) URLs without credentials are supported')
        port = parts.port
        if port is not None and port != (443 if parts.scheme.lower() == 'https' else 80):
            raise ValueError('Only standard HTTP(S) ports are supported')
        host = parts.hostname.encode('idna').decode('ascii').lower().rstrip('.')
        if '%' in host or '\\' in host:
            raise ValueError('Invalid URL host')
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            if host == 'localhost' or host.endswith(('.localhost', '.local', '.internal')):
                raise ValueError('Private hosts are not supported')
        else:
            check_address(str(address))
        authority = f'[{host}]' if ':' in host else host
        return urlunsplit((parts.scheme.lower(), authority, quote(parts.path or '/', safe='/%:@!$&\'()*+,;=-._~'),
                           quote(parts.query, safe='/%?:@!$&\'()*+,;=-._~'), ''))
    except (UnicodeError, ValueError) as exc:
        raise ValueError(str(exc)) from exc


def check_address(value):
    address = ipaddress.ip_address(value)
    mapped = getattr(address, 'ipv4_mapped', None)
    if mapped is not None:
        address = mapped
    if not address.is_global or address.is_multicast:
        raise ValueError('URL resolves to a non-public address')


def resolve_public(host, port):
    rows = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not rows:
        raise ValueError('URL has no DNS addresses')
    for row in rows:
        check_address(row[4][0])
    return rows[0][4][0]


@dataclass(frozen=True)
class Fetched:
    url: str
    body: bytes
    content_type: str
    charset: str = 'utf-8'


class URLFetcher:
    def __init__(self, *, max_bytes=2_000_000, timeout=20):
        self.max_bytes, self.timeout = max_bytes, timeout

    def _fetch(self, value):
        url = normalize_url(value)
        deadline = time.monotonic() + self.timeout
        for _ in range(6):
            parts = urlsplit(url)
            port = 443 if parts.scheme == 'https' else 80
            address = resolve_public(parts.hostname, port)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('URL import timed out')
            connection = (http.client.HTTPSConnection(parts.hostname, timeout=remaining, context=ssl.create_default_context())
                          if parts.scheme == 'https' else http.client.HTTPConnection(parts.hostname, timeout=remaining))
            # Preserve the original Host header and TLS certificate/SNI hostname,
            # but never resolve the hostname again when establishing the socket.
            connection._create_connection = lambda target, timeout, source_address=None: socket.create_connection(
                (address, port), timeout, source_address)
            try:
                connection.request('GET', urlunsplit(('', '', parts.path, parts.query, '')),
                                   headers={'User-Agent': 'x_claw-knowledge/1.0', 'Accept-Encoding': 'identity',
                                            'Accept': 'text/html,text/plain,text/markdown,application/xhtml+xml'})
                response = connection.getresponse()
                if response.status in {301, 302, 303, 307, 308}:
                    location = response.getheader('Location')
                    if not location:
                        raise ValueError('Redirect has no destination')
                    url = normalize_url(urljoin(url, location))
                    continue
                if response.status != 200:
                    raise ValueError(f'Page returned HTTP {response.status}; login pages are not supported')
                mime = response.headers.get_content_type()
                if mime not in {'text/html', 'application/xhtml+xml', 'text/plain', 'text/markdown'}:
                    raise ValueError(f'Unsupported content type: {mime}; v1 supports HTML, TXT and Markdown links')
                if response.getheader('Content-Encoding', 'identity').lower() != 'identity':
                    raise ValueError('Compressed responses are not supported')
                length = response.getheader('Content-Length')
                if length and int(length) > self.max_bytes:
                    raise ValueError('Page exceeds import size limit')
                data = bytearray()
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError('URL import timed out')
                    if connection.sock:
                        connection.sock.settimeout(remaining)
                    block = response.read1(min(65536, self.max_bytes + 1 - len(data)))
                    if not block:
                        break
                    data.extend(block)
                    if len(data) > self.max_bytes:
                        raise ValueError('Page exceeds import size limit')
                return Fetched(url, bytes(data), mime, response.headers.get_content_charset() or 'utf-8')
            finally:
                connection.close()
        raise ValueError('Too many redirects')

    async def fetch(self, value):
        task = asyncio.create_task(asyncio.to_thread(self._fetch, value))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            # Do not release state ownership while a fetch thread is still active.
            await asyncio.gather(task, return_exceptions=True)
            raise
