"""Download of a user-supplied url without reaching internal networks (SSRF).

Every hop, redirects included, is checked: only http(s) on the default ports, and only hosts whose addresses are
all public. The connection goes to the checked address itself, so a second DNS answer cannot change the target.
"""
from __future__ import annotations

import asyncio
import ipaddress
import socket

import httpx

ALLOWED_PORTS = {"http": 80, "https": 443}
MAX_REDIRECTS = 5
TOTAL_TIMEOUT = 20.0

_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class RemoteFetchError(Exception):
    """The url is not allowed or could not be read."""


class RemoteFileTooLarge(RemoteFetchError):
    """The body is larger than the limit."""


def is_public_address(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return False  # also a scoped address such as fe80::1%eth0 on older versions
    if isinstance(ip, ipaddress.IPv6Address):
        # IPv6 forms that carry an IPv4 target
        if ip.ipv4_mapped:
            return is_public_address(str(ip.ipv4_mapped))
        if ip.sixtofour or ip.teredo or ip in _NAT64:
            return False
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


async def resolve_public_address(host: str, port: int) -> str:
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        raise RemoteFetchError("host could not be resolved") from exc
    addresses = [info[4][0] for info in infos]
    if not addresses or not all(is_public_address(address) for address in addresses):
        raise RemoteFetchError("host is not public")
    return addresses[0]


async def _get(client: httpx.AsyncClient, url: httpx.URL, max_bytes: int) -> bytes | httpx.URL:
    """The body, or the next url when the server redirects."""
    if url.scheme not in ALLOWED_PORTS or not url.host:
        raise RemoteFetchError("only http and https urls are allowed")
    port = url.port or ALLOWED_PORTS[url.scheme]
    if port != ALLOWED_PORTS[url.scheme]:
        raise RemoteFetchError("port is not allowed")

    address = await resolve_public_address(url.host, port)
    # The name stays in the Host header and in the TLS check (SNI and certificate).
    request = client.build_request(
        "GET",
        url.copy_with(host=address),
        headers={"Host": url.netloc.decode("ascii"), "Accept-Encoding": "identity"},
        extensions={"sni_hostname": url.raw_host.decode("ascii")},
    )
    response = await client.send(request, stream=True)
    try:
        if response.has_redirect_location:
            return url.join(response.headers["location"])
        response.raise_for_status()
        body = bytearray()
        async for chunk in response.aiter_raw():
            body += chunk
            if len(body) > max_bytes:
                raise RemoteFileTooLarge("remote file is too large")
        return bytes(body)
    finally:
        await response.aclose()


async def fetch_public_url(url: str, max_bytes: int) -> bytes:
    async def follow() -> bytes:
        # trust_env=False: a proxy from the environment would resolve the name again
        async with httpx.AsyncClient(timeout=TOTAL_TIMEOUT, follow_redirects=False, trust_env=False) as client:
            target = httpx.URL(url)
            for _ in range(MAX_REDIRECTS + 1):
                result = await _get(client, target, max_bytes)
                if isinstance(result, bytes):
                    return result
                target = result
        raise RemoteFetchError("too many redirects")

    try:
        return await asyncio.wait_for(follow(), TOTAL_TIMEOUT)
    except (httpx.HTTPError, httpx.InvalidURL, asyncio.TimeoutError) as exc:
        raise RemoteFetchError("remote file could not be read") from exc
