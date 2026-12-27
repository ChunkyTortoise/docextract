"""Keep mocked frontend dependencies local to each legacy unit test."""

import asyncio
import sys
from functools import partial
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pandas  # noqa: F401
import plotly.express  # noqa: F401
import plotly.graph_objects  # noqa: F401
import pytest
import pytest_asyncio
import streamlit  # noqa: F401


@pytest.fixture(autouse=True)
def isolate_frontend_modules(request):
    """Restore real UI dependencies and cached frontend modules after each test."""
    dependency_names = (
        "streamlit",
        "plotly",
        "plotly.express",
        "plotly.graph_objects",
        "pandas",
        "__main__",  # AppTest replaces it, which breaks later multiprocessing spawns
    )
    dependencies = {name: sys.modules[name] for name in dependency_names}
    frontend_modules = {
        name: module
        for name, module in sys.modules.items()
        if name == "frontend" or name.startswith("frontend.")
    }
    factory = getattr(request.module, "_make_st_stub", None) or getattr(
        request.module, "_make_streamlit_stub", None
    )
    if factory is not None:
        sys.modules["streamlit"] = factory()
        for name in ("plotly", "plotly.express", "plotly.graph_objects"):
            sys.modules[name] = MagicMock(name=name)
        for name in frontend_modules:
            sys.modules.pop(name, None)
    try:
        yield
    finally:
        sys.modules.update(dependencies)
        for name in list(sys.modules):
            if name == "frontend" or name.startswith("frontend."):
                sys.modules.pop(name, None)
        sys.modules.update(frontend_modules)


@pytest.fixture
def fresh_api_client(isolate_frontend_modules):
    """An api_client that pages imported by this test will share.

    Pages cached by earlier tests may hold another copy of the module.
    """
    for name in list(sys.modules):
        if name == "frontend" or name.startswith("frontend."):
            sys.modules.pop(name)
    from frontend import api_client

    return api_client


class _LoopTransport(httpx.BaseTransport):
    """Send a sync client's requests to an async transport on the test's event loop."""

    def __init__(self, transport: httpx.AsyncBaseTransport, loop: asyncio.AbstractEventLoop):
        self._transport = transport
        self._loop = loop

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        async def send() -> httpx.Response:
            response = await self._transport.handle_async_request(request)
            return httpx.Response(
                response.status_code, headers=response.headers, content=await response.aread()
            )

        return asyncio.run_coroutine_threadsafe(send(), self._loop).result(timeout=20)


@pytest_asyncio.fixture(loop_scope="function")
async def frontend_api(client, fresh_api_client, monkeypatch, tmp_path):
    """frontend.api_client talking to the real FastAPI app in process.

    Call its functions through asyncio.to_thread: the app runs on the test's loop.
    """
    from app.api import roi

    monkeypatch.setattr(roi, "ARTIFACTS_DIR", tmp_path)
    monkeypatch.setattr(roi, "INDEX_PATH", tmp_path / "index.json")
    monkeypatch.setenv("DOCEXTRACT_API_KEY", client.headers["X-API-Key"])
    transport = _LoopTransport(client._transport, asyncio.get_running_loop())
    monkeypatch.setattr(
        fresh_api_client,
        "httpx",
        SimpleNamespace(Client=partial(httpx.Client, transport=transport)),
    )
    return fresh_api_client
