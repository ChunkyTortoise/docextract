"""Tests cannot reach real services by accident."""

from __future__ import annotations

import asyncio
import socket
import subprocess
import sys
import threading
from pathlib import Path

import httpx
import pytest

from tests.network_guard import NetworkBlockedError, network_allowed

# TEST-NET-1 (RFC 5737): never a real host, so a broken guard still contacts nobody.
OUTSIDE = ("192.0.2.1", 80)


@pytest.fixture
def listener():
    with socket.create_server(("127.0.0.1", 0)) as server:
        yield server.getsockname()


def test_blocks_outside_connect():
    with pytest.raises(NetworkBlockedError):
        socket.create_connection(OUTSIDE, timeout=1)


def test_blocks_outside_connect_ex():
    with socket.socket() as sock:
        sock.settimeout(1)
        with pytest.raises(NetworkBlockedError):
            sock.connect_ex(OUTSIDE)


def test_blocks_unresolved_hostname():
    with socket.socket() as sock:
        sock.settimeout(1)
        with pytest.raises(NetworkBlockedError):
            sock.connect(("example.invalid", 80))


async def test_blocks_asyncio():
    with pytest.raises(NetworkBlockedError):
        await asyncio.wait_for(asyncio.open_connection(*OUTSIDE), 2)


def test_blocks_httpx():
    with pytest.raises(NetworkBlockedError):
        httpx.get("http://192.0.2.1/", timeout=1)


def test_blocks_other_threads():
    errors: list[BaseException] = []

    def attempt():
        try:
            socket.create_connection(OUTSIDE, timeout=1)
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=attempt)
    thread.start()
    thread.join(5)
    assert [type(e) for e in errors] == [NetworkBlockedError]


def test_allows_this_machine(listener):
    socket.create_connection(listener, timeout=1).close()
    socket.create_connection(("localhost", listener[1]), timeout=1).close()


def test_guard_returns_after_allowed_block():
    with pytest.raises(ValueError), network_allowed():
        raise ValueError
    with pytest.raises(NetworkBlockedError):
        socket.create_connection(OUTSIDE, timeout=1)


def test_importing_conftest_does_not_install_the_guard():
    """scripts/held_out_live.py imports conftest outside pytest and needs the network."""
    code = (
        "import socket; before = (socket.socket.connect, socket.socket.connect_ex); "
        "import tests.conftest; "
        "assert (socket.socket.connect, socket.socket.connect_ex) == before"
    )
    root = Path(__file__).resolve().parents[2]
    done = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
