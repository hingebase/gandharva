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

"""Test exception handlers."""

import asyncio
import contextlib
import email.message
import http
import json
import logging
import math
import threading
from typing import Annotated, Any, NoReturn, Protocol, cast, override

import annotated_types as at
import bokeh.document
import fastapi.testclient
import holoviews as hv  # pyright: ignore[reportMissingTypeStubs]
import logfire.types
import matplotlib.figure as mfigure
import panel as pn
import param
import pydantic
import pydantic_settings
import pytest
import pyviz_comms  # pyright: ignore[reportMissingTypeStubs]
import rich
from google.protobuf.internal.containers import RepeatedCompositeFieldContainer
from opentelemetry.proto.common.v1.common_pb2 import KeyValue
from opentelemetry.proto.trace.v1.trace_pb2 import TracesData
from opentelemetry.trace import StatusCode
from panel.io.state import set_curdoc
from panel.viewable import Viewable

import gandharva as gd


def test_abbreviated_exception_api(caplog: pytest.LogCaptureFixture) -> None:
    """Test `hv.core.options.AbbreviatedException` in API mode."""
    with fastapi.testclient.TestClient(_BrokenPlot()) as client:
        response = client.get("/")
    response.raise_for_status()
    assert response.headers["Content-Type"].startswith("text/html")

    for record in caplog.records:
        if record.name == "panel.io.handlers":
            break
    else:
        pytest.fail("Log not found")
    assert record.levelno == logging.ERROR
    assert record.msg == "Error loading the application"
    exc_info = record.exc_info
    assert exc_info
    assert exc_info[0] is ValueError
    assert isinstance(exc_info[1], ValueError)
    assert "color" in str(exc_info[1])


def test_abbreviated_exception_gui() -> None:
    """Test `hv.core.options.AbbreviatedException` in GUI mode."""
    class App(_BrokenPlot):
        @override
        def main(self) -> hv.Curve:
            curve = super().main()
            event.set()
            return curve

    def callback() -> None:
        page.get_root(document, comm)

    event = threading.Event()
    page = App.__panel__()
    document = bokeh.document.Document()
    comm = pyviz_comms.Comm()
    with set_curdoc(document):
        page.get_root(document, comm)
        _run_gui(page, event)
        with pn.config.set(exception_handler=gd.gui_error_handler()):  # pyright: ignore[reportUnknownMemberType]
            pn.state.execute(callback)
    alert = _select(page, pn.ui.Alert)
    assert alert.severity == "error"
    assert alert.title == "ValueError"
    assert "color" in _select(alert, pn.pane.HTML).object


def test_abort_api_json(caplog: pytest.LogCaptureFixture) -> None:
    """Test `Gandharva.abort` in JSON API."""
    with fastapi.testclient.TestClient(_AbortJSON()) as client:
        response = client.get("/")
    response.raise_for_status()
    assert response.json() == {
        "code": 2,
        "message": "message",
        "data": None,
        "errors": [],
    }
    _ensure_no_log(caplog)


def test_abort_api_html(caplog: pytest.LogCaptureFixture) -> None:
    """Test `Gandharva.abort` in HTML API."""
    with fastapi.testclient.TestClient(_AbortHTML()) as client:
        response = client.get("/")
    response.raise_for_status()
    assert response.headers["Content-Type"].startswith("text/html")
    assert b"Test message" in response.content
    _ensure_no_log(caplog)


def test_abort_api_fallback(
    caplog: pytest.LogCaptureFixture,
    otel_collector: contextlib.AbstractContextManager[list[bytes]],
) -> None:
    """Test `Gandharva.abort` in plotting API."""
    with (
        otel_collector as requests,
        fastapi.testclient.TestClient(_AbortPNG()) as client,
    ):
        response = client.get("/")
    assert response.status_code == http.HTTPStatus.BAD_REQUEST
    assert response.headers.get("Content-Length", "0") == "0"
    assert "Content-Type" not in response.headers
    assert not response.content
    _ensure_no_log(caplog)

    [body] = requests
    [resource_spans] = TracesData.FromString(body).resource_spans
    _ensure_attribute(resource_spans.resource, "service.name", "gandharva")
    [scope_spans] = resource_spans.scope_spans
    assert scope_spans.scope.name == "opentelemetry.instrumentation.fastapi"
    [fastapi_span] = scope_spans.spans
    assert not fastapi_span.events
    assert StatusCode(fastapi_span.status.code) == StatusCode.ERROR
    assert fastapi_span.status.message == "message"
    _ensure_attribute(fastapi_span, "gandharva.errors", "[]")


def test_abort_cli() -> None:
    """Test `Gandharva.abort` in CLI mode."""
    with rich.get_console().capture() as capture, pytest.raises(SystemExit):
        pydantic_settings.CliApp.run(_AbortJSON.to_cli(), cli_args=[])
    assert capture.get() == "message\n"


def test_abort_gui() -> None:
    """Test `Gandharva.abort` in GUI mode."""
    class App(gd.Gandharva):
        @override
        def main(self) -> None:
            event.set()
            self.abort("message")

    event = threading.Event()
    page = App.__panel__()
    _run_gui(page, event)
    alert = _select(page, pn.ui.Alert)
    assert alert.severity == "error"
    assert not alert.title
    assert _select(alert, pn.pane.HTML).object == "message"


def test_exception_group_api_json(caplog: pytest.LogCaptureFixture) -> None:
    """Test `ExceptionGroup` in JSON API."""
    with fastapi.testclient.TestClient(_ExceptionGroupJSON()) as client:
        response = client.get("/")
    response.raise_for_status()
    assert response.json() == {
        "code": 1,
        "message": "eg2",
        "data": {},
        "errors": [
            {
                "message": "eg1",
                "errors": [
                    {"message": "division by zero"},
                    {"message": "42"},
                ],
            },
            {"message": "24"},
        ],
    }
    expected = ("gandharva", logging.ERROR, "Application error")
    assert expected in caplog.record_tuples


def test_exception_group_api_html(caplog: pytest.LogCaptureFixture) -> None:
    """Test `ExceptionGroup` in HTML API."""
    with fastapi.testclient.TestClient(_ExceptionGroupHTML()) as client:
        response = client.get("/")
    response.raise_for_status()
    assert response.headers["Content-Type"].startswith("text/html")
    body = response.content
    assert b"Traceback (most recent call last):" in body
    assert b"ExceptionGroup: eg1 (2 sub-exceptions)" in body
    assert b"ExceptionGroup: eg2 (2 sub-exceptions)" in body
    assert b"ValueError: 24" in body
    assert b"ValueError: 42" in body
    assert b"ZeroDivisionError: division by zero" in body
    _ensure_no_log(caplog)


def test_exception_group_api_fallback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test `ExceptionGroup` in plotting API."""
    with fastapi.testclient.TestClient(_ExceptionGroupPNG()) as client:
        response = client.get("/")
    assert response.status_code == http.HTTPStatus.INTERNAL_SERVER_ERROR
    assert response.headers.get("Content-Length", "0") == "0"
    assert "Content-Type" not in response.headers
    assert not response.content
    expected = ("gandharva", logging.ERROR, "Application error")
    assert expected in caplog.record_tuples


def test_exception_group_gui() -> None:
    """Test `ExceptionGroup` in GUI mode."""
    class App(_ExceptionGroupHTML):
        @override
        def main(self) -> Viewable:
            try:
                return super().main()
            finally:
                event.set()

    event = threading.Event()
    page = App.__panel__()
    _run_gui(page, event)

    alert = _select(page, pn.param.ParamFunction).current_pane
    assert isinstance(alert, pn.ui.Alert)
    assert alert.severity == "error"
    assert alert.title == "ExceptionGroup"
    [html, child1, child2] = cast("list[Viewable]", alert.objects)
    assert isinstance(html, pn.pane.HTML)
    assert "Traceback (most recent call last):" in html.object
    assert "ExceptionGroup: eg2 (2 sub-exceptions)" in html.object

    assert isinstance(child1, pn.ui.Alert)
    assert child1.severity == "error"
    assert child1.title == "ExceptionGroup"
    [html, child3, child4] = cast("list[Viewable]", child1.objects)
    assert isinstance(html, pn.pane.HTML)
    assert "Traceback (most recent call last):" in html.object
    assert "ExceptionGroup: eg1 (2 sub-exceptions)" in html.object

    assert isinstance(child2, pn.ui.Alert)
    assert child2.severity == "error"
    assert child2.title == "ValueError"
    html = _select(child2, pn.pane.HTML)
    assert "Traceback (most recent call last):" in html.object
    assert "ValueError: 24" in html.object

    assert isinstance(child3, pn.ui.Alert)
    assert child3.severity == "error"
    assert child3.title == "ZeroDivisionError"
    html = _select(child3, pn.pane.HTML)
    assert "Traceback (most recent call last):" in html.object
    assert "ZeroDivisionError: division by zero" in html.object

    assert isinstance(child4, pn.ui.Alert)
    assert child4.severity == "error"
    assert child4.title == "ValueError"
    html = _select(child4, pn.pane.HTML)
    assert "Traceback (most recent call last):" in html.object
    assert "ValueError: 42" in html.object


def test_validation_error_api_json(caplog: pytest.LogCaptureFixture) -> None:
    """Test `fastapi.exceptions.RequestValidationError` in JSON API."""
    with fastapi.testclient.TestClient(_ValidationErrorJSON()) as client:
        response = client.post("/", json={"name": "", "value": 42})
    obj: pydantic.JsonValue = response.raise_for_status().json()
    assert isinstance(obj, dict)
    _validate_details(obj.pop("errors"))
    assert obj == {"code": 1, "message": "2 validation errors", "data": []}
    _ensure_no_log(caplog)


def test_validation_error_api_html(caplog: pytest.LogCaptureFixture) -> None:
    """Test `fastapi.exceptions.RequestValidationError` in HTML API."""
    with fastapi.testclient.TestClient(_ValidationErrorHTML()) as client:
        response = client.post("/", json={"name": "", "value": 42})
    response.raise_for_status()
    assert response.headers["Content-Type"].startswith("text/html")
    assert b"2 validation errors" in response.content
    _ensure_no_log(caplog)


def test_validation_error_api_fallback(
    caplog: pytest.LogCaptureFixture,
    otel_collector: contextlib.AbstractContextManager[list[bytes]],
) -> None:
    """Test `RequestValidationError` in plotting API."""
    with (
        otel_collector as requests,
        fastapi.testclient.TestClient(_ValidationErrorPNG()) as client,
    ):
        response = client.post("/", json={"name": "", "value": 42})
    assert response.status_code == http.HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.headers.get("Content-Length", "0") == "0"
    assert "Content-Type" not in response.headers
    assert not response.content
    _ensure_no_log(caplog)

    [body] = requests
    [resource_spans] = TracesData.FromString(body).resource_spans
    _ensure_attribute(resource_spans.resource, "service.name", "gandharva")
    [scope_spans] = resource_spans.scope_spans
    assert scope_spans.scope.name == "opentelemetry.instrumentation.fastapi"
    [fastapi_span] = scope_spans.spans
    assert not fastapi_span.events
    assert StatusCode(fastapi_span.status.code) == StatusCode.ERROR
    assert fastapi_span.status.message == "2 validation errors"
    for entry in fastapi_span.attributes:
        if entry.key == "gandharva.errors":
            _validate_details(json.loads(entry.value.string_value))
            break
    else:
        pytest.fail("'gandharva.errors' is missing")


def test_validation_error_gui() -> None:
    """Test `pydantic.ValidationError` in GUI mode."""
    page = _ValidationErrorHTML.__panel__()
    _select(page, pn.ui.TextInput).value = ""
    _select(page, pn.ui.IntInput).value = 42
    submit = _select(page, pn.ui.Button)
    event = asyncio.Event()

    def callback(ev: param.parameterized.Event) -> None:
        if not cast("bool", ev.new):
            event.set()

    async def run_until_complete() -> None:
        async with asyncio.timeout(60):
            await event.wait()

    submit.param.watch(callback, "disabled", onlychanged=False)  # pyright: ignore[reportUnknownMemberType]
    submit.param.trigger("value")
    param.parameterized.async_executor(run_until_complete)  # pyright: ignore[reportPrivateImportUsage, reportUnknownMemberType]
    alert = _select(page, pn.ui.Alert)
    assert alert.severity == "error"
    assert alert.title == (
        "2 validation errors for " + _ValidationErrorHTML.__name__
    )
    html = _select(alert, pn.pane.HTML)
    assert "string_too_short" in html.object
    assert "predicate_failed" in html.object


class _AbortHTML(gd.Gandharva):
    @override
    def main(self) -> Viewable:
        self.abort("Test message")


class _AbortJSON(gd.Gandharva):
    @override
    def main(self) -> None:
        self.abort("message", api_code=2)


class _AbortPNG(gd.Gandharva):
    @override
    @classmethod
    def fastapi_telemetry_params(
        cls,
        meta: email.message.Message,
        exception_callback: logfire.types.ExceptionCallback,
    ) -> gd.typing.LogfireConfiguration | None:
        kwargs = super().fastapi_telemetry_params(meta, exception_callback)
        assert kwargs
        kwargs["local"] = True
        return kwargs

    @override
    def main(self) -> mfigure.Figure:
        self.abort("message")


class _BrokenPlot(gd.Gandharva):
    @override
    def main(self) -> hv.Curve:
        # Taken from hv.tests.plotting.bokeh.test_curveplot
        curve = hv.Curve(  # pyright: ignore[reportUnknownVariableType]
            [(0, 0, "red"), (0, 1, "blue"), (0, 2, "red")],
            vdims=["y", "color"],
        )
        assert isinstance(curve, hv.Curve)
        curve = curve.opts(color="color")  # pyright: ignore[reportUnknownVariableType]
        assert isinstance(curve, hv.Curve)
        return curve


class _ExceptionGroupHTML(gd.Gandharva):
    @override
    def main(self) -> Viewable:
        _get_exception_group()


class _ExceptionGroupJSON(gd.Gandharva):
    @override
    def main(self) -> Annotated[dict[str, Any], gd.Field(max_length=0)]:
        _get_exception_group()


class _ExceptionGroupPNG(gd.Gandharva):
    @override
    def main(self) -> mfigure.Figure:
        _get_exception_group()


class _HasAttributes(Protocol):
    @property
    def attributes(self) -> RepeatedCompositeFieldContainer[KeyValue]: ...


class _ValidationErrorBase(gd.Gandharva):
    name: Annotated[str, gd.Field(min_length=1)]
    value: Annotated[
        int,
        gd.Field(ge=2),
        at.Predicate(
            lambda x: all(map(x.__mod__, range(3, math.isqrt(x) + 1, 2)))
                if x % 2
                else x == 2,  # ruff: ignore[magic-value-comparison]
        ),
    ]


class _ValidationErrorHTML(_ValidationErrorBase):
    @override
    def main(self) -> Viewable:
        pytest.fail("Unreachable")


class _ValidationErrorJSON(_ValidationErrorBase):
    @override
    def main(self) -> Annotated[list[Any], gd.Field(max_length=0)]:
        pytest.fail("Unreachable")


class _ValidationErrorPNG(_AbortPNG, _ValidationErrorBase):
    @override
    def main(self) -> mfigure.Figure:
        pytest.fail("Unreachable")


def _ensure_attribute(obj: _HasAttributes, name: str, value: str) -> None:
    for entry in obj.attributes:
        if entry.key == name:
            assert entry.value.string_value == value
            break
    else:
        pytest.fail(f"{name!r} is missing")


def _ensure_no_log(caplog: pytest.LogCaptureFixture) -> None:
    for record in caplog.records:
        assert record.name != "gandharva"


# Taken from test.test_traceback.TestTracebackException_ExceptionGroups
# with all Ruff errors fixed
def _f() -> NoReturn:
    try:
        _ = 1 / 0
    except ZeroDivisionError as e:
        exc1 = e
    else:
        pytest.fail("Unreachable")
    try:
        _g(42)
    except ValueError as e:
        exc2 = e
    msg = "eg1"
    raise ExceptionGroup(msg, [exc1, exc2])


def _g(v: object) -> NoReturn:
    raise ValueError(v)


def _get_exception_group() -> NoReturn:
    try:
        _f()
    except ExceptionGroup as e:
        exc3 = e
    try:
        _g(24)
    except ValueError as e:
        exc4 = e
    msg = "eg2"
    raise ExceptionGroup(msg, [exc3, exc4])


def _run_gui(page: pn.ui.Page, event: threading.Event) -> None:
    [submit] = page.select(pn.ui.Button)
    submit.param.trigger("value")
    assert event.wait(60)


def _select[T: Viewable](pane: Viewable, selector: type[T]) -> T:
    [pane] = pane.select(selector)
    assert isinstance(pane, selector)
    return pane


def _validate_details(errors: pydantic.JsonValue) -> None:
    assert isinstance(errors, list)
    name, value = errors
    assert isinstance(name, dict)
    assert name["loc"] == ["body", "name"]
    assert name["type"] == "string_too_short"
    assert isinstance(value, dict)
    assert value["loc"] == ["body", "value"]
    assert value["type"] == "predicate_failed"
