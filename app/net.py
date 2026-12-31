"""URL handling. The sheet is publicly editable, so every URL in it is untrusted."""
import ipaddress
import socket
from urllib.parse import urlparse

import httpx

UA = "Mozilla/5.0 (compatible; CompanyIntelBot/1.0; public pages only)"
SECOND_LEVEL = {"co", "com", "org", "net", "ac", "gov", "edu"}


class UnsafeURL(ValueError):
    pass


def client(**kw) -> httpx.Client:
    kw.setdefault("timeout", 20)
    kw.setdefault("headers", {"User-Agent": UA})
    kw.setdefault("follow_redirects", True)
    return httpx.Client(**kw)


def host_of(url: str) -> str:
    """'https://www.Acme.com/about' -> 'acme.com'. This is the company's identity key."""
    url = url.strip()
    if not url:
        return ""
    try:
        host = urlparse(url if "://" in url else f"https://{url}").hostname or ""
    except ValueError:
        return ""
    host = host.lower().rstrip(".").removeprefix("www.")
    return host if "." in host and " " not in host else ""


def label_of(host: str) -> str:
    """The brand part of a host: 'jobs.acme.co.uk' -> 'acme'."""
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in SECOND_LEVEL and len(parts[-1]) == 2:
        return parts[-3]
    return parts[-2] if len(parts) >= 2 else host


def is_public_host(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, None)
    except (OSError, UnicodeError):
        return False
    return bool(infos) and all(
        ipaddress.ip_address(i[4][0].split("%")[0]).is_global for i in infos
    )


def assert_public(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise UnsafeURL(f"not a web address: {url[:80]}")
    if not is_public_host(parsed.hostname):
        raise UnsafeURL(f"{parsed.hostname} does not resolve to a public address")
