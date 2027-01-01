# Copyright 2026-2027 hingebase

# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at

#     http://www.apache.org/licenses/LICENSE-2.0

# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or
# implied. See the License for the specific language governing
# permissions and limitations under the License.

"""Shared fixtures."""

import asyncio
import contextlib
import os
import socket
import threading
import time
from collections.abc import Generator

import fastapi
import logfire
import pytest
import uvicorn
from logfire._internal import forwarding  # ruff: ignore[import-private-name]


@pytest.fixture
def server_port() -> int:
    """Find an available port.

    Returns:
        The port number.

    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def otel_collector(
    monkeypatch: pytest.MonkeyPatch,
    server_port: int,
) -> contextlib.AbstractContextManager[list[bytes]]:
    """Set up an in-process OTel collector.

    Returns:
        A context manager yielding the data it has collected.

    """
    monkeypatch.setenv(
        "OTEL_EXPORTER_OTLP_ENDPOINT",
        f"http://localhost:{server_port}",
    )
    monkeypatch.setattr(
        forwarding.OTLPForwardingManager,
        "has_destinations",
        _has_destinations,
    )
    monkeypatch.setattr(forwarding.OTLPForwardingManager, "submit", _submit)
    return _otel_collector_impl(server_port)


@contextlib.contextmanager
def _otel_collector_impl(port: int) -> Generator[list[bytes]]:
    app = fastapi.FastAPI()

    @app.post("/{path:path}")
    async def endpoint(
        path: str,
        request: fastapi.Request,
    ) -> fastapi.Response:
        if path == "v1/traces":
            requests.append(await request.body())
        return await lf.forward_export_request_starlette(request)

    server = uvicorn.Server(uvicorn.Config(app, port=port))
    thread = threading.Thread(
        target=asyncio.run,
        args=(server.serve(),),
        daemon=True,
    )
    thread.start()
    try:
        for _ in range(600):
            if server.started:
                break
            time.sleep(.1)
        else:
            pytest.exit("Server startup timeout", returncode=1)
        lf = logfire.configure(local=True, send_to_logfire=False)
        requests: list[bytes] = []
        yield requests
    finally:
        server.should_exit = True
        thread.join(timeout=60)
        if thread.is_alive():
            pytest.exit("Server shutdown timeout", returncode=1)


def _has_destinations(self: forwarding.OTLPForwardingManager) -> bool:
    del self
    return True


def _submit(
    self: forwarding.OTLPForwardingManager,
    request: forwarding.ForwardingRequest,
) -> forwarding.ForwardingAdmissionResult:
    del self, request
    return forwarding.ForwardingAdmissionResult("success", message=None)


for key in list(os.environ):
    if key.startswith((
        "BOKEH_",
        "FASTAPI_OTEL_",
        "LOGFIRE_",
        "OTEL_",
        "PANEL_",
    )):
        del os.environ[key]
