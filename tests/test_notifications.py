# Copyright 2026 hingebase

# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at

#     http://www.apache.org/licenses/LICENSE-2.0

# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or
# implied. See the License for the specific language governing
# permissions and limitations under the License.

"""Test notifications."""

import asyncio
import contextlib
import email.message
import inspect
import io
import logging
import pathlib
import types
import weakref
from typing import TYPE_CHECKING, NoReturn, override

import bokeh.document
import fastapi.testclient
import logfire.types
import panel as pn
import panel_material_ui as pmui
import pydantic_settings
import pytest
from opentelemetry.proto.trace.v1.trace_pb2 import TracesData
from panel.io.state import set_curdoc

import gandharva as gd

if TYPE_CHECKING:
    from opentelemetry.proto.common.v1.common_pb2 import AnyValue

_DURATION = 60000


class _CheckLoggingState(
    contextlib.ContextDecorator,
    contextlib.AbstractContextManager[None, None],
):
    @override
    def __enter__(self) -> None:
        assert not _logger.level
        assert _logger.getEffectiveLevel() == logging.WARNING
        assert _logger.propagate

    @override
    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: types.TracebackType | None,
        /,
    ) -> None:
        self.__enter__()


_check_logging_state = _CheckLoggingState()


@_check_logging_state
def test_notifications_api(
    otel_collector: contextlib.AbstractContextManager[list[bytes]],
) -> None:
    """Test notifications in API mode."""
    _logger.setLevel(logging.WARNING)
    with (
        otel_collector as requests,
        fastapi.testclient.TestClient(_RichNotifications()) as client,
    ):
        client.get("/").raise_for_status()
        assert not requests  # Telemetry doesn't block the application
    [body] = requests
    _check_content(body)


@_check_logging_state
def test_notifications_cli() -> None:
    """Test notifications in CLI mode."""
    app = _PlainNotifications.to_cli()
    with io.StringIO() as f:
        handler = logging.StreamHandler(f)
        _logger.addHandler(handler)
        try:
            pydantic_settings.CliApp.run(app, cli_args=[])
        finally:
            _logger.removeHandler(handler)
        f.seek(0)
        assert next(f) == "Warning message\n"
        assert next(f) == "Error message\n"
        assert next(f) == "Critical message\n"
        assert next(f, None) is None


@_check_logging_state
def test_notifications_gui() -> None:
    """Test notifications in GUI mode."""
    page = _PlainNotifications.__panel__()
    [submit] = page.select(pn.ui.Button)
    document = bokeh.document.Document()
    session_context = pn.io.document.MockSessionContext(document)
    document._session_context = weakref.ref(session_context)  # pyright: ignore[reportPrivateUsage]  # ruff: ignore[private-member-access]
    with set_curdoc(document), pn.config.set(notifications=True):  # pyright: ignore[reportUnknownMemberType]
        submit.param.trigger("value")
        [entry] = document.callbacks.session_callbacks
        coro = entry.callback()
        assert inspect.iscoroutine(coro)
        asyncio.run(coro)
        notification_area = pn.state.notifications
        assert isinstance(notification_area, pn.ui.NotificationArea)
    assert pn.state.notifications is None
    [warn, error, critical] = notification_area.notifications
    assert isinstance(warn, pmui.notifications.MuiNotification)
    assert isinstance(error, pmui.notifications.MuiNotification)
    assert isinstance(critical, pmui.notifications.MuiNotification)
    assert warn.notification_type == "warning"
    assert error.notification_type == "error"
    assert critical.notification_type == "error"
    assert warn.message == "Warning message"
    assert error.message == "Error message"
    assert critical.message == "Critical message"
    assert warn.duration == 0
    assert error.duration == _DURATION
    assert critical.duration == 0


class _PlainNotifications(gd.Gandharva):
    @override
    def main(self) -> None:
        self.debug("Debug message")
        self.info("%s message", "Info")
        self.success("%s %s", "Success", "message")
        self.warning("Warning message", api_exc_info=Exception("ignored"))
        self.error("%s message", "Error", gui_duration=_DURATION)
        self.critical("%s %s", "Critical", "message")


class _RichNotifications(gd.Gandharva):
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
    def main(self) -> None:
        self.debug("Debug message")
        self.info("%s message", "Info")
        self.success("%s %s", "Success", "message")
        try:
            _raise_runtime_error()
        except RuntimeError:
            # Default `api_exc_info=None` doesn't record the error
            self.warning("Warning message")
        try:
            _raise_runtime_error()
        except RuntimeError:
            self.error("%s message", "Error", api_exc_info=True)
        self.critical(
            "%s %s", "Critical", "message",
            extra={"gandharva.testing.is_critical": True},
        )


def _check_content(body: bytes) -> None:
    [resource_spans] = TracesData.FromString(body).resource_spans
    for entry in resource_spans.resource.attributes:
        if entry.key == "service.name":
            assert entry.value.string_value == "gandharva"
            break
    else:
        pytest.fail("'service.name' is missing")
    spans = {x.scope.name: x.spans for x in resource_spans.scope_spans}
    [fastapi_span] = spans["opentelemetry.instrumentation.fastapi"]
    assert not fastapi_span.parent_span_id
    span_attrs: list[dict[str, AnyValue]] = []

    # https://github.com/pydantic/logfire/issues/1118
    for logging_span in spans["logfire.stdlib.logging"]:
        assert logging_span.parent_span_id == fastapi_span.span_id
        assert logging_span.trace_id == fastapi_span.trace_id
        attrs = {x.key: x.value for x in logging_span.attributes}
        code_filepath = pathlib.Path(attrs["code.filepath"].string_value)
        assert code_filepath.samefile(__file__)
        for name, expected in [
            ("logfire.logger_name", "_gandharva"),
            ("logfire.span_type", "log"),
        ]:
            assert attrs[name].string_value == expected
        span_attrs.append(attrs)
    warn_attrs, error_attrs, critical_attrs = span_attrs

    # https://opentelemetry.io/docs/specs/otel/logs/data-model/#field-severitynumber
    assert warn_attrs["logfire.level_num"].int_value in range(13, 17)
    assert error_attrs["logfire.level_num"].int_value in range(17, 21)
    assert critical_attrs["logfire.level_num"].int_value in range(21, 25)

    assert warn_attrs["logfire.msg"].string_value == "Warning message"
    assert error_attrs["logfire.msg"].string_value == "Error message"
    assert critical_attrs["logfire.msg"].string_value == "Critical message"

    assert warn_attrs["logfire.msg_template"].string_value == "Warning message"
    assert error_attrs["logfire.msg_template"].string_value == "%s message"
    assert critical_attrs["logfire.msg_template"].string_value == "%s %s"

    assert "gandharva.testing.is_critical" not in warn_attrs
    assert "gandharva.testing.is_critical" not in error_attrs
    assert critical_attrs["gandharva.testing.is_critical"].bool_value

    warn_span, error_span, critical_span = spans["logfire.stdlib.logging"]
    assert not warn_span.events
    assert not critical_span.events
    [event] = error_span.events
    attrs = {x.key: x.value for x in event.attributes}
    assert attrs["exception.type"].string_value == "RuntimeError"
    assert attrs["exception.message"].string_value == "Test message"


def _raise_runtime_error() -> NoReturn:
    message = "Test message"
    raise RuntimeError(message)


_logger = logging.getLogger("_gandharva")
