"""Validation performed before an external URL reaches Tavily Extract."""

from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

from .errors import UnsafeWebUrlError

_BLOCKED_HOSTS = {
    "localhost",
    "metadata.google.internal",
    "metadata.azure.internal",
}


def validate_public_http_url(url: str) -> str:
    if not isinstance(url, str) or not url or any(char.isspace() for char in url):
        raise UnsafeWebUrlError("web_fetch URL 必须是无空白字符的非空字符串")
    try:
        parsed = urlsplit(url)
        _ = parsed.port
    except ValueError as exc:
        raise UnsafeWebUrlError("web_fetch URL 格式无效") from exc
    if parsed.scheme.lower() not in {"http", "https"}:
        raise UnsafeWebUrlError("web_fetch 只允许 HTTP(S) URL")
    if parsed.username is not None or parsed.password is not None:
        raise UnsafeWebUrlError("web_fetch URL 不允许包含账号或密码")
    hostname = (parsed.hostname or "").rstrip(".").lower()
    if not hostname:
        raise UnsafeWebUrlError("web_fetch URL 缺少主机名")
    if hostname in _BLOCKED_HOSTS or hostname.endswith((".localhost", ".local")):
        raise UnsafeWebUrlError("web_fetch 不允许访问本地或元数据主机")
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        if not address.is_global:
            raise UnsafeWebUrlError("web_fetch 不允许访问非公网 IP")
    return url
