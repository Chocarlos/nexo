"""Shared pinned-IP HTTP/HTTPS transport helpers for SSRF/DNS-rebinding defense."""

from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
import urllib.parse
import urllib.request
from typing import Any
from weakref import WeakKeyDictionary

AddrInfo = tuple[int, int, int, str, tuple[Any, ...]]
PINNED_TARGETS: WeakKeyDictionary[urllib.request.Request, tuple[str, tuple[AddrInfo, ...]]] = WeakKeyDictionary()
PRIVATE_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")
_CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")


def is_public_ip(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True only for globally routable unicast IPs (excludes multicast and RFC 6598 CGNAT)."""
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if isinstance(address, ipaddress.IPv4Address) and address in _CGNAT_NETWORK:
        return False
    return address.is_global and not address.is_multicast


def resolve_target_addresses(
    url: str,
    *,
    allow_loopback: bool = False,
    getaddrinfo_fn: Any = None,
    private_suffixes: tuple[str, ...] = PRIVATE_HOST_SUFFIXES,
) -> tuple[str, int, tuple[AddrInfo, ...]]:
    """Validate URL target addresses (public-only, or explicit loopback when allowed) and return pinned endpoints."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower().rstrip(".")
    if parts.scheme not in {"http", "https"} or not host or parts.username is not None or parts.password is not None:
        raise RuntimeError("url_no_valida")
    port = parts.port or (443 if parts.scheme == "https" else 80)

    literal: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    try:
        literal = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        literal = None

    if allow_loopback and literal is not None and literal.is_loopback:
        family = socket.AF_INET6 if literal.version == 6 else socket.AF_INET
        sockaddr: tuple[Any, ...] = (str(literal), port, 0, 0) if family == socket.AF_INET6 else (str(literal), port)
        return host, port, ((int(family), int(socket.SOCK_STREAM), 0, "", sockaddr),)

    is_localhost = host == "localhost"
    if not (allow_loopback and is_localhost) and (is_localhost or host.endswith(private_suffixes)):
        raise RuntimeError("host_no_publico")

    resolver = getaddrinfo_fn or socket.getaddrinfo
    try:
        infos = resolver(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise RuntimeError("dns_fallo") from exc
    if not infos:
        raise RuntimeError("dns_fallo")

    validated: list[AddrInfo] = []
    for info in infos:
        sockaddr = tuple(info[4])
        address = ipaddress.ip_address(str(sockaddr[0]).split("%", 1)[0])
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        if allow_loopback and is_localhost:
            if not address.is_loopback:
                raise RuntimeError("host_no_loopback")
        elif not is_public_ip(address):
            raise RuntimeError("host_no_publico")
        if len(sockaddr) >= 2 and not sockaddr[1]:
            sockaddr = (sockaddr[0], port, *sockaddr[2:])
        validated.append((int(info[0]), int(info[1]), int(info[2]), str(info[3]), sockaddr))
    return host, port, tuple(validated)


def connect_pinned(infos: tuple[AddrInfo, ...], timeout: float | None) -> socket.socket:
    """Open a TCP socket strictly against one of the already-validated endpoints."""
    last_error: OSError | None = None
    for family, socktype, proto, _canonname, sockaddr in infos:
        sock: socket.socket | None = None
        try:
            sock = socket.socket(family, socktype or socket.SOCK_STREAM, proto)
            if timeout is not None:
                sock.settimeout(timeout)
            sock.connect(sockaddr)
            return sock
        except OSError as exc:
            last_error = exc
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
    if last_error is not None:
        raise last_error
    raise OSError("sin direcciones validas para conectar")


def _pinned_target_for_request(req: urllib.request.Request) -> tuple[str, tuple[AddrInfo, ...]]:
    pinned = PINNED_TARGETS.get(req)
    if pinned is None:
        host, _port, infos = resolve_target_addresses(req.full_url)
        pinned = (host, infos)
        PINNED_TARGETS[req] = pinned
    return pinned


class PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host: str, *, pinned_infos: tuple[AddrInfo, ...], timeout: Any = None) -> None:
        if timeout is None:
            super().__init__(host)
        else:
            super().__init__(host, timeout=timeout)
        self._pinned_infos = pinned_infos

    def connect(self) -> None:
        timeout = float(self.timeout) if isinstance(self.timeout, (int, float)) else None
        self.sock = connect_pinned(self._pinned_infos, timeout)


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(
        self,
        host: str,
        *,
        pinned_infos: tuple[AddrInfo, ...],
        sni_hostname: str,
        timeout: Any = None,
        context: ssl.SSLContext | None = None,
    ) -> None:
        if timeout is None:
            super().__init__(host, context=context)
        else:
            super().__init__(host, timeout=timeout, context=context)
        self._pinned_infos = pinned_infos
        self._sni_hostname = sni_hostname

    def connect(self) -> None:
        timeout = float(self.timeout) if isinstance(self.timeout, (int, float)) else None
        raw_sock = connect_pinned(self._pinned_infos, timeout)
        ssl_ctx: Any = getattr(self, "_context", None)
        if ssl_ctx is None:
            ssl_ctx = ssl.create_default_context()
        try:
            self.sock = ssl_ctx.wrap_socket(raw_sock, server_hostname=self._sni_hostname)
        except Exception:
            try:
                raw_sock.close()
            except OSError:
                pass
            raise


class PinnedHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req: urllib.request.Request):  # type: ignore[no-untyped-def]
        _sni_host, infos = _pinned_target_for_request(req)

        def build_connection(host: str, timeout: Any = None, **_kwargs: Any) -> PinnedHTTPConnection:
            return PinnedHTTPConnection(host, pinned_infos=infos, timeout=timeout)

        return self.do_open(build_connection, req)  # type: ignore[arg-type]


class PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req: urllib.request.Request):  # type: ignore[no-untyped-def]
        sni_host, infos = _pinned_target_for_request(req)

        def build_connection(
            host: str,
            timeout: Any = None,
            context: ssl.SSLContext | None = None,
            **_kwargs: Any,
        ) -> PinnedHTTPSConnection:
            return PinnedHTTPSConnection(
                host,
                pinned_infos=infos,
                sni_hostname=sni_host,
                timeout=timeout,
                context=context,
            )

        ssl_ctx: Any = getattr(self, "_context", None)
        return self.do_open(build_connection, req, context=ssl_ctx)  # type: ignore[arg-type]


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Fail-closed redirect handler that refuses all HTTP redirects."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None
