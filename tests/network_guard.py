"""Keep tests off the network: only this machine is reachable unless a test is marked e2e.

The guard replaces socket.socket.connect itself, so it needs no plugin and cannot be
missing. It is on from the moment conftest loads, which covers imports and shared fixtures.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Iterator
from contextlib import contextmanager

_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex
_allowed = False


class NetworkBlockedError(RuntimeError):
    """A test tried to reach a host other than this machine."""


def _is_local(sock: socket.socket, address: object) -> bool:
    if sock.family not in (socket.AF_INET, socket.AF_INET6):
        return True  # unix sockets
    host = address[0] if isinstance(address, tuple) and address else None
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _check(sock: socket.socket, address: object) -> None:
    if not _allowed and not _is_local(sock, address):
        sock.close()
        raise NetworkBlockedError(
            f"tests may only connect to this machine, not {address!r}; mock the call or mark the test e2e"
        )


def _connect(self: socket.socket, address):
    _check(self, address)
    return _real_connect(self, address)


def _connect_ex(self: socket.socket, address):
    _check(self, address)
    return _real_connect_ex(self, address)


def install() -> None:
    socket.socket.connect = _connect  # type: ignore[method-assign]
    socket.socket.connect_ex = _connect_ex  # type: ignore[method-assign]


@contextmanager
def network_allowed() -> Iterator[None]:
    global _allowed
    previous, _allowed = _allowed, True
    try:
        yield
    finally:
        _allowed = previous
