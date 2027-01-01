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

__all__ = [
    "APIRoute",
    "logfire_error_handler",
    "to_html",
    "to_response",
    "to_response_model",
]

import contextlib
import functools
import http.client
import inspect
import io
import json
import logging
import pathlib
import subprocess  # ruff: ignore[suspicious-subprocess-import]
import sys
import tempfile
import warnings
from collections.abc import AsyncIterator, Callable, Coroutine, Iterator
from typing import Annotated, Any, cast, override

import fastapi.encoders
import holoviews as hv  # pyright: ignore[reportMissingTypeStubs]
import hypothesis.errors
import hypothesis.strategies as st
import hypothesis_jsonschema
import matplotlib as mpl
import matplotlib.figure as mfigure
import matplotlib.pyplot as plt
import opentelemetry.trace
import panel as pn
import pydantic
import starlette.datastructures
import starlette.exceptions
from bokeh.resources import CDN, INLINE
from logfire.types import ExceptionCallbackHelper
from matplotlib import animation
from typing_extensions import TypeForm

import gandharva as gd
from gandharva import _convert, _utils, exceptions, testing
from gandharva._typing import Gandharva

_AnyIterator = (AsyncIterator, Iterator)
_Binary = bytes | memoryview
_Code = Annotated[
    int,
    gd.Field(description="Zero on success, non-zero on failure"),
]
_Errors = Annotated[list[Any], gd.Field(description="Sub-errors, if any")]
_HoloVizTypes = pn.viewable.Viewable | hv.core.Dimensioned
_Message = Annotated[str, gd.Field(description="Error message")]

_data = gd.Field(description="Response data")


class APIRoute(fastapi.routing.APIRoute):
    @override
    def get_route_handler(self) -> Callable[
        [fastapi.Request],
        Coroutine[Any, Any, fastapi.Response],
    ]:
        try:
            [media_type] = self.responses[200]["content"]
        except KeyError:
            media_type = "application/json"
        wrapped = super().get_route_handler()

        async def wrapper(request: fastapi.Request) -> fastapi.Response:
            try:
                return await wrapped(request)
            except _utils.ReturnThePanelWrappedInThisError:
                raise
            except Exception as e:  # ruff: ignore[catch-exception-or-base-exception]
                return _exception_handler(e, media_type, self.response_model)
        return wrapper


def logfire_error_handler(helper: ExceptionCallbackHelper) -> None:
    if (
        (span_attributes := helper.span.attributes)
        and "gandharva.version" in span_attributes
        and helper.event_attributes.get("recorded_by_logfire_fastapi")
        and isinstance(helper.exception, Exception)
    ):
        helper.no_record_exception()


def to_html(pane: pn.viewable.Viewable) -> bytes:
    with io.BytesIO() as f:
        pane.save(f, resources=INLINE if pn.config.inline else CDN)  # pyright: ignore[reportUnknownMemberType]
        return f.getvalue()


@functools.singledispatch
def to_response(value: object, app: Gandharva) -> object:
    del app
    return {"code": 0, "message": "OK", "data": value, "errors": []}


def to_response_model(
    model_name: str,
    data: TypeForm[Any],
    kwargs: dict[str, Any],
) -> bool:
    try:
        kwargs["response_model"] = pydantic.create_model(
            model_name,
            __config__={"extra": "forbid"},
            code=_Code,
            message=_Message,
            data=Annotated[data, _data],  # pyright: ignore[reportArgumentType]
            errors=_Errors,
        )
    except pydantic.PydanticSchemaGenerationError:
        pass
    else:
        return False
    kwargs["response_model"] = __Response
    ann = _utils.unwrap_annotation(data)
    return _to_responses(ann, kwargs["responses"])


def _to_responses(
    tp: TypeForm[Any],
    responses: dict[int | str, dict[str, Any]],
) -> bool:
    if inspect.isclass(tp):
        if issubclass(tp, animation.TimedAnimation):
            responses[200] = {"content": {"video/mp4": {}}}
        elif issubclass(tp, mfigure.Figure):
            match mpl.rcParams["savefig.format"]:
                case "png":
                    responses[200] = {"content": {"image/png": {}}}
                case "svg":
                    responses[200] = {"content": {"image/svg+xml": {}}}
                case _:
                    raise NotImplementedError
        elif issubclass(tp, _HoloVizTypes):
            responses[200] = {"content": {"text/html": {}}}
            return True
    return False


@to_response.register
def _(value: fastapi.Response, app: Gandharva) -> fastapi.Response:
    del app
    return value


@to_response.register
def _(value: pn.viewable.Viewable, app: Gandharva) -> object:
    del app
    raise _utils.ReturnThePanelWrappedInThisError(value)


@to_response.register
def _(value: hv.core.Dimensioned, app: Gandharva) -> object:
    if content := _utils.undisplayable_info(value, html=True):
        return fastapi.responses.HTMLResponse(content)
    pane = pn.ui.panel(value, widget_layout=pn.ui.Column)  # pyright: ignore[reportUnknownMemberType]
    return to_response(pane, app)


@to_response.register
def _(value: animation.TimedAnimation, app: Gandharva) -> fastapi.Response:
    del app
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        p = pathlib.Path(tmp, "plot.mp4")
        value.save(
            p,
            writer="ffmpeg",
            codec="libopenh264",
            extra_args=["-movflags", "+faststart"],
        )
        return fastapi.Response(p.read_bytes(), media_type="video/mp4")


@to_response.register
def _(value: mfigure.Figure, app: Gandharva) -> fastapi.Response:
    del app
    with contextlib.ExitStack() as stack:
        stack.callback(plt.close, value)
        match fmt := mpl.rcParams["savefig.format"]:
            case "png":
                media_type = "image/png"
            case "svg":
                media_type = "image/svg+xml"
            case _:
                raise NotImplementedError
        f = stack.enter_context(io.BytesIO())
        value.savefig(f, format=fmt)  # pyright: ignore[reportUnknownMemberType]
        return fastapi.Response(f.getvalue(), media_type=media_type)


class __Response(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(extra="forbid")

    code: _Code
    message: _Message
    data: Annotated[Any, _data]
    errors: _Errors


def _encode_errors(content: dict[str, pydantic.JsonValue]) -> str:
    if errors := content.get("errors"):
        return json.dumps(
            errors,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
    return "[]"


def _example(response_model: type[pydantic.BaseModel]) -> pydantic.JsonValue:
    # Bypass the model constructor which may have (nested) mandatory
    # arguments
    strategy = _hypothesis_strategy(response_model)
    with warnings.catch_warnings(
        action="ignore",
        category=hypothesis.errors.NonInteractiveExampleWarning,
    ):
        try:
            return strategy.example()
        except hypothesis.errors.HypothesisException as e:
            if not str(e).startswith("Using example() inside a "):
                raise
    if not testing.TESTING:
        warnings.warn(
            "The subprocess hack is only for pytest",
            exceptions.InternalWarning,
            stacklevel=2,
        )
    data = subprocess.check_output(
        [
            sys.executable,
            "-W", "ignore",
            "-c", (
                "import json, sys, hypothesis_jsonschema;"
                "json.dump("
                    "hypothesis_jsonschema.from_schema(json.load(sys.stdin)).example(),"
                    "sys.stdout,"
                    "ensure_ascii=False,"
                    "separators=(',', ':')"
                ")"
            ),
        ],
        stderr=subprocess.DEVNULL,
        input=json.dumps(
            response_model.model_json_schema(),
            ensure_ascii=False,
            separators=(",", ":"),
        ),
        encoding="utf-8",
    )
    return json.loads(data)


@functools.singledispatch
def _exception_handler(
    exc: Exception,
    media_type: str,
    response_model: type[pydantic.BaseModel],
) -> fastapi.Response:
    if media_type == "text/html":
        pane = _convert.gui_error_handler(exc)
        return fastapi.responses.HTMLResponse(to_html(pane))
    if isinstance(exc, _utils.AbortedError):
        status_code = 400
    elif isinstance(exc, fastapi.exceptions.RequestValidationError):
        status_code = 422
    else:
        status_code = 500
        logger = logging.getLogger("gandharva")
        logger.error("Application error", exc_info=exc)
    if media_type == "application/json":
        return _schema_conformable_json_response(response_model, exc)
    if http.HTTPStatus(status_code).is_client_error:
        _to_logfire(exc)
    return fastapi.Response(status_code=status_code)


@_exception_handler.register
def _(
    exc: starlette.exceptions.HTTPException,
    media_type: str,
    response_model: type[pydantic.BaseModel],
) -> fastapi.Response:
    headers = starlette.datastructures.MutableHeaders(exc.headers)
    for key in (
        "Content-Encoding",
        "Content-Length",
        "Content-Type",
        "Transfer-Encoding",
    ):
        del headers[key]
    match media_type:
        case "application/json":
            return _schema_conformable_json_response(
                response_model,
                exc,
                headers,
            )
        case "text/html":
            content = to_html(_convert.gui_error_handler(exc))
            return fastapi.responses.HTMLResponse(content, headers=headers)
        case _:
            status_code = exc.status_code
            if (
                status_code < http.HTTPStatus.INTERNAL_SERVER_ERROR
                and exc.detail != http.client.responses.get(status_code, "")
            ):
                _to_logfire(exc)
            return fastapi.Response(b"", max(status_code, 400), headers)


@functools.lru_cache
def _hypothesis_strategy(
    model: type[pydantic.BaseModel],
) -> st.SearchStrategy[pydantic.JsonValue]:
    return hypothesis_jsonschema.from_schema(model.model_json_schema())  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]


def _schema_conformable_json_response(
    response_model: type[pydantic.BaseModel],
    exc: Exception,
    headers: starlette.datastructures.Headers | None = None,
) -> fastapi.responses.JSONResponse:
    content = _to_json(exc)
    content.setdefault("code", 1)
    content.setdefault("errors", [])
    try:
        example = _example(response_model)
    except Exception:
        logger = logging.getLogger("gandharva")
        logger.exception("Response creation error")
    else:
        match example:
            case {"data": data}:
                content["data"] = data
            case _:
                _utils.unreachable()
    return fastapi.responses.JSONResponse(content, headers=headers)


def _to_logfire(exc: Exception) -> None:
    try:
        span = opentelemetry.trace.get_current_span()
        if span.is_recording():
            content = _to_json(exc)
            span.set_status(
                opentelemetry.trace.Status(
                    status_code=opentelemetry.trace.StatusCode.ERROR,
                    description=cast("str", content["message"]),
                ),
            )
            span.set_attribute("gandharva.errors", _encode_errors(content))
    except Exception:  # Unlikely
        logger = logging.getLogger("gandharva")
        logger.exception("Telemetry error")


@functools.singledispatch
def _to_json(exc: Exception) -> dict[str, pydantic.JsonValue]:
    return {"message": str(exc)}


@_to_json.register
def _(exc: ExceptionGroup) -> dict[str, pydantic.JsonValue]:
    return {
        "message": exc.message,
        "errors": [_to_json(child) for child in exc.exceptions],
    }


@_to_json.register
def _(
    exc: starlette.exceptions.HTTPException,
) -> dict[str, pydantic.JsonValue]:
    match cast("pydantic.JsonValue", exc.detail):
        case None:
            return {"message": "Error"}
        case str() as message:
            return {"message": message}
        case list() as errors:
            return {"message": "Error", "errors": errors}
        case error:
            match error:
                case {"message": str() as message}:
                    error = {k: v for k, v in error.items() if k != "message"}
                case _:
                    message = "Error"
            match error:
                case {"errors": list() as errors}:
                    pass
                case _:
                    errors: list[pydantic.JsonValue] = [error]
            return {"message": message, "errors": errors}


@_to_json.register
def _(
    exc: fastapi.exceptions.RequestValidationError | pydantic.ValidationError,
) -> dict[str, pydantic.JsonValue]:
    errors = exc.errors()
    n = len(errors)
    return {
        "message": f"{n} validation error{'s' if n != 1 else ''}",
        "errors": fastapi.encoders.jsonable_encoder(errors),
    }


@_to_json.register
def _(exc: _utils.AbortedError) -> dict[str, pydantic.JsonValue]:
    return {"message": str(exc), "code": exc.api_code}
