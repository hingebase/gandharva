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

__all__ = ["App", "get_lock"]

import asyncio
import contextlib
import inspect
import logging
import math
import sys
import weakref
from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, cast

import lumen.schema  # pyright: ignore[reportMissingTypeStubs]
import matplotlib as mpl
import matplotlib.figure as mfigure
import numpy as np
import panel as pn
import panel_material_ui as pmui
import pydantic
from bokeh.server.contexts import BokehSessionContext
from distributed.scheduler import RLock  # pyright: ignore[reportPrivateImportUsage]
from hypothesis_jsonschema import _resolve  # ruff: ignore[import-private-name]
from matplotlib.collections import _MeshData  # pyright: ignore[reportPrivateUsage]  # ruff: ignore[import-private-name]
from matplotlib.image import _ImageBase  # pyright: ignore[reportPrivateUsage]  # ruff: ignore[import-private-name]
from typing_extensions import Any, TypeVar, Unpack, final, override

import gandharva as gd
from gandharva import _convert, _utils, testing

from . import _base, _pydantic

if TYPE_CHECKING:
    from _typeshed import StrPath
    from matplotlib.artist import Artist
    from panel.io.application import TViewable
    from panel.viewable import Viewable
    from tornado.httputil import HTTPServerRequest

_PREFER_PNG = (_ImageBase, _MeshData)
_NINF = -math.inf
_Panels = dict[
    str,
    "Viewable | pn.viewable.Viewer | Callable[[], TViewable] | StrPath",
    # i.e. TViewableFuncOrPath but not BaseTemplate
    # See https://github.com/holoviz/panel/issues/2476
]
_T = TypeVar(
    "_T",
    bound=type[pn.widgets.WidgetBase],
    default=type[pn.widgets.WidgetBase],
)
_Widgets = Iterable[tuple[str, pn.widgets.WidgetBase]]
_WidgetType = tuple[_T, dict[str, object]]


class App(_pydantic.App):
    panel_event_loop: asyncio.AbstractEventLoop
    panel_request: "HTTPServerRequest"

    @classmethod
    def panel_button_params(cls) -> gd.typing.ButtonParameters:
        return {"color": "primary", "label": "Submit"}

    @classmethod
    def panel_dataframe_params(cls) -> gd.typing.DataFrameParameters:
        return {"index": False}

    @classmethod
    def panel_html_params(cls) -> gd.typing.HTMLParameters:
        return {}

    @classmethod
    def panel_jsonschema_params(cls) -> gd.typing.JSONSchemaParameters:
        return {}

    @classmethod
    def panel_markdown_params(cls) -> gd.typing.MarkdownParameters:
        return {}

    @classmethod
    def panel_matplotlib_params(
        cls,
        fig: mfigure.Figure,
    ) -> gd.typing.MatplotlibParameters:
        kwargs: gd.typing.MatplotlibParameters = {
            "format": "png" if fig.findobj(_match) else "svg",
        }
        dpi = round(fig.dpi)
        if dpi > 0:
            kwargs["dpi"] = dpi
        return kwargs

    @classmethod
    def panel_page_params(cls) -> gd.typing.PageParameters:
        title = _base.normalize(cls.__name__).replace("-", " ")
        return {
            "contextbar_variant": "auto",
            "contextbar_width": 410,
            "sidebar_width": 500,
            "title": title[:1].upper() + title[1:],
        }

    @classmethod
    def __panel__(cls) -> pmui.Page:
        async def main(clicked: bool) -> "Viewable":  # ruff: ignore[boolean-type-hint-positional-argument]
            mpl.use("agg")  # This takes ~1 μs if the backend is already "agg"
            loop = asyncio.get_running_loop()
            if loop not in _locks:
                _locks[loop] = RLock()
            result, stack = await asyncio.to_thread(
                cls._panel_update, submit, page, loop, args, clicked=clicked)
            if task := asyncio.current_task(loop):
                task.add_done_callback(
                    lambda task: task.get_loop().call_later(1, stack.close))
            else:  # Unlikely
                stack.close()
            return result

        model = cls.to_pydantic()
        sidebar, widgets = _Sidebar.build(
            cls.panel_jsonschema_params(),
            # https://github.com/pydantic/pydantic/issues/12023
            _resolve.resolve_all_refs(model.model_json_schema())["properties"],  # pyright: ignore[reportArgumentType, reportUnknownMemberType]
        )
        submit = pmui.Button(**dict(cls.panel_button_params(), on_click=None))
        sidebar.append(
            pmui.Row(
                pn.Spacer(sizing_mode="stretch_width"),
                submit,
                pn.Spacer(sizing_mode="stretch_width"),
            ),
        )
        contextbar = pn.rx([])
        contextbar_open = pn.rx(obj=False)
        args = (model, widgets, contextbar, contextbar_open)
        kwargs = dict(
            cls.panel_page_params(),
            contextbar=contextbar,
            contextbar_open=contextbar_open,
            main=[pn.bind(main, submit)],
            sidebar=sidebar,
        )
        # <locals>.main() can be invoked during page initialization
        page = None

        # https://github.com/holoviz/panel/pull/8946
        if sys.version_info >= (3, 12):
            return pmui.Page(**kwargs)

        page = pmui.Page(**kwargs)
        return page

    @classmethod
    @final
    def to_panels(cls, prefix: str = "") -> _Panels:
        # https://github.com/fastapi/fastapi/blob/0.136.1/fastapi/routing.py#L1288-L1292
        if prefix:
            if not prefix.startswith("/"):
                message = "A path prefix must start with '/'"
                raise ValueError(message)
            if prefix.endswith("/"):
                message = (
                    "A path prefix must not end with '/', as the routes will "
                    "start with '/'"
                )
                raise ValueError(message)

        panels: _Panels = {prefix or "/": cls.__panel__}
        prefix += "/"
        for child in cls.children:
            panels |= child.to_panels(prefix + child.app_normalized_name())
        return panels

    @classmethod
    def _panel_main(
        cls,
        loop: asyncio.AbstractEventLoop,
        model: type[pydantic.BaseModel],
        widgets: _Widgets,
        *args: Unpack[tuple[pn.rx, pn.rx]],
        clicked: bool = False,
    ) -> "Viewable":
        if not clicked:
            kwargs = dict(
                cls.panel_markdown_params(),
                object=cls.app_description(),
            )
            return pn.pane.Markdown(**kwargs)
        obj = {k: v.value for k, v in widgets}
        try:
            data = model.model_validate(obj)
        except pydantic.ValidationError as e:
            result = [
                {
                    "type": detail["type"],
                    "loc": ".".join(map(str, detail["loc"])),
                    "msg": detail["msg"],
                }
                for detail in e.errors(
                    include_url=False,
                    include_context=False,
                    include_input=False,
                )
            ]
            return _convert.to_panel(result, cls, *args)
        self = cls(run_mode="gui")
        self.panel_event_loop = loop
        if curdoc := pn.state.curdoc:
            ctx = curdoc.session_context
            if (
                isinstance(ctx, BokehSessionContext)
                and (request := ctx.request)
            ):
                self.panel_request = cast("HTTPServerRequest", request)
        with self.from_pydantic(data), self.auto_plotting_backend():
            handler = _setup_notifications()
            try:
                result = self.main()
                return _convert.to_panel(result, cls, *args)
            finally:
                if testing.TESTING:
                    testing.reset_logger(handler)

    @classmethod
    def _panel_update(
        cls,
        submit: pmui.Button,
        page: pmui.Page | None,
        loop: asyncio.AbstractEventLoop,
        args: tuple[type[pydantic.BaseModel], _Widgets, pn.rx, pn.rx],
        *,
        clicked: bool = False,
    ) -> tuple["Viewable", contextlib.ExitStack]:
        with contextlib.ExitStack() as stack:
            stack.enter_context(submit.param.update(disabled=True))
            if page:
                stack.enter_context(page.param.update(busy=True))
            if notification_area := pn.state.notifications:
                notification_area.clear()
            try:
                result = cls._panel_main(loop, *args, clicked=clicked)
            except Exception as e:  # ruff: ignore[blind-except]
                _convert.reset_contextbar(args[2], args[3])
                result = _convert.gui_error_handler(e)
            return result, stack.pop_all()


def get_lock(loop: asyncio.AbstractEventLoop) -> RLock:
    return _locks[loop]


class _NotificationHandler(logging.Handler):
    @override
    def emit(self, record: logging.LogRecord) -> None:
        notification_area = pn.state.notifications
        if not notification_area:
            logger = logging.getLogger("gandharva")
            logger.warning("Notification area is unavailable")
            return
        level = record.levelno
        if level >= logging.ERROR:
            method = notification_area.error  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        elif level >= logging.WARNING:
            method = notification_area.warning  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        elif level < logging.INFO:
            return
        elif _utils.is_success(level):
            method = notification_area.success  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        else:
            method = notification_area.info  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        method(
            record.getMessage(),
            getattr(record, "gandharva.gui.duration", 3000),
        )


class _Sidebar(lumen.schema.JSONSchema):
    @classmethod
    def build(
        cls,
        kwargs: gd.typing.JSONSchemaParameters,
        schema: dict[str, pydantic.JsonValue],
    ) -> tuple[list["Viewable"], _Widgets]:
        object_: dict[str, object] = {}
        for k, v in schema.items():
            match v:
                case {"default": default}:
                    object_[k] = default
                case {"type": "array"}:
                    object_[k] = []
                case _:
                    pass
        self = cls(**dict(kwargs, multi=False, object=object_, schema=schema))
        return self.layout.objects, self._widgets.items()  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]

    @override
    def _array_type(self, schema: Mapping[str, Any]) -> _WidgetType:
        match schema:
            case {"items": {"enum": [*options]}}:
                kwargs: dict[str, object] = {"options": options}
                if "visual_size" in pmui.MultiSelect.param:
                    kwargs["visual_size"] = "small"
                if helper_text := _helper_text(schema):
                    # The implementation of `pmui.(Multi)Select` is
                    # different from other widgets, and `sx` doesn't
                    # apply to the helper text
                    # Truncating the description to the summary line
                    kwargs["helper_text"] = _base.summary(helper_text)
                return pmui.MultiSelect, kwargs
            case _:
                return pn.widgets.JSONEditor, {"menu": False, "schema": schema}

    @override
    def _boolean_type(self, schema: Mapping[str, object]) -> _WidgetType[type]:
        # https://github.com/panel-extensions/panel-material-ui/issues/392
        return pmui.Checkbox, {"size": "small"}

    @override
    def _enum(self, schema: Mapping[str, object]) -> _WidgetType[type]:
        kwargs = {"options": schema["enum"], "size": "small"}
        if helper_text := _helper_text(schema):
            kwargs["helper_text"] = _base.summary(helper_text)
        return pmui.Select, kwargs

    @override
    def _integer_type(
        self,
        schema: Mapping[str, float],
    ) -> tuple[type, dict[str, Any]]:
        kwargs = _kwargs(schema)

        # Pydantic requires `(exclusive)Minimum`, `(exclusive)Maximum`
        # and `multipleOf` to be coercible to integers but preserves the
        # input types
        # Additionally, Pydantic >=2.14.0 ensures that `multipleOf` is
        # positive
        kwargs["step"] = step = int(schema.get("multipleOf", 1))
        match _integer_start(schema, step), _integer_end(schema, step):
            case None, None:
                pass
            case start, None:
                kwargs["start"] = start
            case None, end:
                kwargs["end"] = end
            case start, end:
                if start < end and "helper_text" not in kwargs:
                    kwargs["fixed_start"] = start
                    kwargs["fixed_end"] = end
                    return pn.widgets.EditableIntSlider, kwargs
                if start > end:
                    message = f"Invalid schema: {schema}"
                    raise ValueError(message)
                kwargs["start"] = start
                kwargs["end"] = end
        kwargs["size"] = "small"
        return pmui.IntInput, kwargs

    @override
    def _number_type(
        self,
        schema: Mapping[str, float],
    ) -> tuple[type, dict[str, Any]]:
        kwargs = _kwargs(schema)
        if step := schema.get("multipleOf"):
            kwargs["step"] = step
        start: np.float64 = np.maximum(
            math.nextafter(schema.get("exclusiveMinimum", _NINF), math.inf),
            schema.get("minimum", _NINF),
        )
        end: np.float64 = np.minimum(
            math.nextafter(schema.get("exclusiveMaximum", math.inf), _NINF),
            schema.get("maximum", math.inf),
        )
        # Pydantic doesn't check for NaN so let's handle it now
        if not (start <= end):
            message = f"Invalid schema: {schema}"
            raise ValueError(message)
        info = np.finfo(np.float64)
        match bool(start > info.min), bool(end < info.max):
            case True, True:
                if start < end and "helper_text" not in kwargs:
                    kwargs["fixed_start"] = start
                    kwargs["fixed_end"] = end
                    return pn.widgets.EditableFloatSlider, kwargs
                kwargs["start"] = start
                kwargs["end"] = end
            case True, False:
                kwargs["start"] = start
            case False, True:
                kwargs["end"] = end
            case False, False:
                pass
        kwargs["size"] = "small"
        return pmui.FloatInput, kwargs

    def _object_type(
        self,
        schema: Mapping[str, object],
    ) -> _WidgetType[type[pn.widgets.JSONEditor]]:
        del self
        return pn.widgets.JSONEditor, {"menu": False, "schema": schema}

    @override
    def _string_type(self, schema: Mapping[str, object]) -> _WidgetType[type]:
        match schema:
            case {"format": "date-time"}:
                return _pmui_pr_727(pmui.DatetimePicker, schema)
            case {"format": "date"}:
                return _pmui_pr_727(pmui.DatePicker, schema)
            case {"format": "time"}:
                widget_type, kwargs = _pmui_pr_727(pmui.TimePicker, schema)
                kwargs["clock"] = "24h"
                return widget_type, kwargs
            case _:
                kwargs = _kwargs(schema)
                kwargs["size"] = "small"
                if max_length := schema.get("maxLength"):
                    kwargs["max_length"] = max_length
                return pmui.TextInput, kwargs

    @override
    def _widget_type(
        self,
        prop: str,
        schema: Mapping[str, Any],
    ) -> _WidgetType:
        match schema:
            case {"type": _} | {"enum": _}:
                wtype, kwargs = cast(
                    "_WidgetType",
                    super()._widget_type(prop, schema),  # pyright: ignore[reportUnknownMemberType]
                )
            case {"anyOf": [first, *rest]}:
                wtype, kwargs = self._widget_type(prop, first)
                for subschema in rest:
                    t, kw = self._widget_type(prop, subschema)
                    if t != wtype or kw != kwargs:
                        wtype, kwargs = self._object_type(schema)
                        break
                else:
                    if "helper_text" in wtype.param:
                        kwargs |= _kwargs(schema)
            case _:
                wtype, kwargs = self._object_type(schema)
        kwargs["sizing_mode"] = "stretch_width"
        return wtype, kwargs


def _helper_text(schema: Mapping[str, Any]) -> str | None:
    return (desc := schema.get("description")) and inspect.cleandoc(desc)


def _integer_end(schema: Mapping[str, float], step: int) -> int | None:
    exclusive_maximum = schema.get("exclusiveMaximum")
    if exclusive_maximum is None:
        # try-except is faster when the key is likely to exist
        try:
            end = int(schema["maximum"])
        except KeyError:
            return None
    else:
        end = int(exclusive_maximum) - 1
        # get-if is faster when the key is unlikely to exist
        maximum = schema.get("maximum")
        if maximum is not None:
            end = min(end, int(maximum))
    return end - end % step


def _integer_start(schema: Mapping[str, float], step: int) -> int | None:
    exclusive_minimum = schema.get("exclusiveMinimum")
    if exclusive_minimum is None:
        try:
            start = int(schema["minimum"])
        except KeyError:
            return None
    else:
        start = int(exclusive_minimum) + 1
        minimum = schema.get("minimum")
        if minimum is not None:
            start = max(start, int(minimum))
    return -start % step + start


def _kwargs(schema: Mapping[str, object]) -> dict[str, object]:
    return {
        "helper_text": helper_text,
        "sx": {"white-space": "pre-wrap"},
    } if (helper_text := _helper_text(schema)) else {}


def _match(x: "Artist") -> bool:
    return isinstance(x, _PREFER_PNG)


def _pmui_pr_727(
    widget_type: _T,
    schema: Mapping[str, object],
) -> _WidgetType[_T]:
    if "size" not in widget_type.param:
        return widget_type, _kwargs(schema)
    # pmui #727 introduced `size` but broke `sizing_mode` and `sx`
    kwargs: dict[str, object] = {"size": "small"}
    if helper_text := _helper_text(schema):
        kwargs["helper_text"] = _base.summary(helper_text)
    return widget_type, kwargs


def _setup_notifications() -> _NotificationHandler | None:
    logger = logging.getLogger("_gandharva")
    logger.propagate = False
    for handler in logger.handlers:
        if isinstance(handler, _NotificationHandler):
            return None
    handler = _NotificationHandler()
    logger.addHandler(handler)
    return handler


_locks = weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, RLock]()
