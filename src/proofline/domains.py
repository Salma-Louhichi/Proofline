"""Proof that an organization controls the application it wants to test.

Before a project's first run, its owner publishes the project's token in one of
two places, and Proofline looks for it:

- a DNS TXT record ``_proofline.<host>`` with the value
  ``proofline-verification=<token>``, or
- a file at ``<base URL>/.well-known/proofline-verification.txt`` holding that
  same value.

Either one shows control of the host, so nobody can point Proofline (and its
write-capable tests) at someone else's application. Private, loopback and
link-local addresses are refused unless the deployment allows them
(``PROOFLINE_ALLOW_PRIVATE_TARGETS``, for local use): otherwise the verifier
itself could be used to probe the network it runs in.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

import httpx

TXT_LABEL = "_proofline"
VALUE_PREFIX = "proofline-verification="
WELL_KNOWN = "/.well-known/proofline-verification.txt"
_MAX_BODY = 1024

Lookup = Callable[[str], Awaitable[list[str]]]
Method = Literal["dns", "http"]


class VerificationError(Exception):
    """The host is not proven to belong to the organization (the message says why)."""


@dataclass(frozen=True)
class Verified:
    host: str
    method: Method


def expected_value(token: str) -> str:
    return f"{VALUE_PREFIX}{token}"


def host_of(base_url: str) -> str:
    host = urlsplit(base_url).hostname
    if not host:
        raise VerificationError("the base URL has no host")
    return host.lower().rstrip(".")


async def _txt_records(name: str) -> list[str]:
    import dns.asyncresolver
    import dns.exception

    try:
        answer = await dns.asyncresolver.resolve(name, "TXT", lifetime=5.0)
    except dns.exception.DNSException:
        return []
    return [b"".join(record.strings).decode(errors="replace") for record in answer]


async def _addresses(host: str) -> list[str]:
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return []
    return sorted({str(info[4][0]) for info in infos})


def _private(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    return not ip.is_global or ip.is_multicast


class DomainVerifier:
    def __init__(
        self,
        *,
        allow_private: bool = False,
        txt: Lookup | None = None,
        addresses: Lookup | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.allow_private = allow_private
        self._txt = txt or _txt_records
        self._addresses = addresses or _addresses
        self._transport = transport

    async def check_public(self, host: str) -> None:
        """Refuse hosts that resolve to a private, loopback or link-local address."""
        if self.allow_private:
            return
        try:
            found = [str(ipaddress.ip_address(host.strip("[]")))]
        except ValueError:
            found = await self._addresses(host)
        if not found:
            raise VerificationError(f"{host} does not resolve")
        private = [a for a in found if _private(a)]
        if private:
            raise VerificationError(
                f"{host} resolves to a private address ({private[0]}); "
                "only applications reachable on the internet can be tested"
            )

    async def verify(self, base_url: str, token: str) -> Verified:
        host = host_of(base_url)
        await self.check_public(host)
        expected = expected_value(token)
        if expected in [r.strip() for r in await self._txt(f"{TXT_LABEL}.{host}")]:
            return Verified(host, "dns")
        if await self._http_has(base_url, expected):
            return Verified(host, "http")
        raise VerificationError(
            f"no TXT record {TXT_LABEL}.{host} and no {WELL_KNOWN} file with the "
            "expected value was found (DNS changes can take a few minutes)"
        )

    async def _http_has(self, base_url: str, expected: str) -> bool:
        parts = urlsplit(base_url)
        url = f"{parts.scheme}://{parts.netloc}{WELL_KNOWN}"
        try:
            # No redirects: the file must be served by the host itself.
            async with (
                httpx.AsyncClient(
                    transport=self._transport, timeout=5.0, follow_redirects=False
                ) as http,
                http.stream("GET", url) as response,
            ):
                if response.status_code != 200:
                    return False
                body = b""
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > _MAX_BODY:
                        return False
        except httpx.HTTPError:
            return False
        return body.decode(errors="replace").strip() == expected
