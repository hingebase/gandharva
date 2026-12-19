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

__all__ = ["alert", "gui_error_handler", "reset_contextbar", "to_panel"]

import dataclasses
import functools
import html
import itertools
import json
import pathlib
import re
import sys
import tempfile
import traceback
from typing import cast, override

import fastapi.encoders
import holoviews as hv  # pyright: ignore[reportMissingTypeStubs]
import matplotlib.figure as mfigure
import matplotlib.pyplot as plt
import pandas as pd
import panel as pn
import pydantic
import starlette.exceptions
from matplotlib import animation
from panel.pane import HTML, DataFrame

from gandharva import _utils
from gandharva._typing import Gandharva

from . import _common

_ANSI_ESCAPE = re.compile(r"\033\[[0-9;]*m")  # Taken from pn.io.handlers
_SPACES = re.compile(r"  +")


def alert(obj: object, *, title: str | None = None) -> pn.ui.Alert:
    return pn.ui.Alert(
        obj,
        margin=5,
        severity="error",
        sizing_mode="stretch_width",
        title=title,
    )


def gui_error_handler(exc: Exception) -> pn.ui.Alert:
    return _gui_error_handler_impl(exc, {id(exc)})


@functools.singledispatch
def _gui_error_handler_impl(exc: Exception, _seen: set[int]) -> pn.ui.Alert:
    exc_type = type(exc)
    exc_traceback = exc.__traceback__
    te = traceback.TracebackException(
        exc_type,
        exc,
        exc_traceback,
        compact=True,
    )
    te.exceptions = None
    te.stack.__class__ = _StackSummary
    pane = alert(
        pn.pane.HTML(_html_escape(_ANSI_ESCAPE.sub("", "".join(te.format())))),
        title=exc_type.__name__ if exc_traceback else None,
    )
    if isinstance(exc, ExceptionGroup):
        for child in cast("ExceptionGroup", exc).exceptions:
            ptr = id(child)
            if ptr in _seen:
                child_pane = alert("...")
            else:
                _seen.add(ptr)
                child_pane = _gui_error_handler_impl(child, _seen)
            pane.append(child_pane)
    return pane


@_gui_error_handler_impl.register
def _(exc: starlette.exceptions.HTTPException, _seen: set[int]) -> pn.ui.Alert:
    content = cast("object", exc.detail)
    if not isinstance(content, str):
        content = json.dumps(content, ensure_ascii=False, indent=2)
    return alert(pn.pane.HTML(_html_escape(content)))


@_gui_error_handler_impl.register
def _(
    exc: fastapi.exceptions.RequestValidationError,
    _seen: set[int],
) -> pn.ui.Alert:
    title, content = str(exc).split(":\n", 1)
    return alert(pn.pane.HTML(_html_escape(content)), title=title)


@_gui_error_handler_impl.register
def _(exc: pydantic.ValidationError, _seen: set[int]) -> pn.ui.Alert:
    title, content = str(exc).split("\n", 1)
    return alert(pn.pane.HTML(_html_escape(content)), title=title)


@_gui_error_handler_impl.register
def _(exc: _utils.AbortedError, _seen: set[int]) -> pn.ui.Alert:
    return alert(pn.pane.HTML(_html_escape(str(exc))))


@_gui_error_handler_impl.register(_utils.ReturnThePanelWrappedInThisError)
def _(
    exc: _utils.ReturnThePanelWrappedInThisError[pn.ui.Alert],
    _seen: set[int],
) -> pn.ui.Alert:
    return exc.obj


def reset_contextbar(contextbar: pn.rx, contextbar_open: pn.rx) -> None:
    contextbar.rx.value = []
    contextbar_open.rx.value = False


@functools.singledispatch
def to_panel(
    value: object,
    app: type[Gandharva],
    contextbar: pn.rx,
    contextbar_open: pn.rx,
) -> pn.viewable.Viewable:
    reset_contextbar(contextbar, contextbar_open)
    data = fastapi.encoders.jsonable_encoder(value)
    return _RichDisplay(app).element(data)


@to_panel.register
def _(
    value: pn.viewable.Viewable,
    app: type[Gandharva],
    contextbar: pn.rx,
    contextbar_open: pn.rx,
) -> pn.viewable.Viewable:
    del app
    reset_contextbar(contextbar, contextbar_open)
    return value


@to_panel.register
def _(
    value: hv.core.Dimensioned,
    app: type[Gandharva],
    contextbar: pn.rx,
    contextbar_open: pn.rx,
) -> pn.viewable.Viewable:
    del app
    if info := _utils.undisplayable_info(value, html=True):
        return alert(pn.pane.HTML(info), title="TypeError")
    pane = pn.ui.HoloViews(
        value,
        widget_layout=pn.ui.Column,
        widget_location="top",
    )
    if column := pane.widget_box:
        contextbar.rx.value = [column]
        contextbar_open.rx.value = True
    else:
        reset_contextbar(contextbar, contextbar_open)
    return pane


@to_panel.register
def _(
    value: animation.TimedAnimation,
    app: type[Gandharva],
    contextbar: pn.rx,
    contextbar_open: pn.rx,
) -> pn.pane.Video:
    del app
    reset_contextbar(contextbar, contextbar_open)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        p = pathlib.Path(tmp, "plot.mp4")
        value.save(p, writer="ffmpeg", codec="libopenh264")
        return pn.pane.Video(object=p.read_bytes())


@to_panel.register
def _(
    value: mfigure.Figure,
    app: type[Gandharva],
    contextbar: pn.rx,
    contextbar_open: pn.rx,
) -> pn.pane.Matplotlib:
    try:
        reset_contextbar(contextbar, contextbar_open)
        kwargs = dict(app.panel_matplotlib_params(value), object=value)
    finally:
        plt.close(value)  # https://panel.holoviz.org/reference/panes/Matplotlib.html#using-the-matplotlib-pyplot-interface
    return pn.pane.Matplotlib(**kwargs)


@dataclasses.dataclass
class _RichDisplay(_common.RichDisplay[HTML, DataFrame]):
    app: type[Gandharva]

    @override
    def text(self, data: str) -> HTML:
        kwargs = dict(self.app.panel_html_params(), object=_html_escape(data))
        return HTML(**kwargs)

    @override
    def long_table(self, data: _common.LongTable) -> DataFrame:
        df = pd.DataFrame(list(data), dtype=object)
        return self._dataframe(df, header=False)

    @override
    def wide_table(self, data: _common.WideTable) -> DataFrame:
        columns = sorted(set(itertools.chain.from_iterable(data)))
        df = pd.DataFrame.from_records(data, columns=columns)
        return self._dataframe(df, header=True)

    def _dataframe(
        self,
        df: pd.DataFrame,
        *,
        header: bool = False,
    ) -> DataFrame:
        kwargs = dict(
            self.app.panel_dataframe_params(),
            header=header,
            object=df,
        )
        return DataFrame(**kwargs)


class _StackSummary(traceback.StackSummary):
    if sys.version_info >= (3, 13):
        def _should_show_carets(self, *_args: object, **_: object) -> bool:
            del self
            return False
    else:
        @override
        def format_frame_summary(
            self,
            frame_summary: traceback.FrameSummary,
        ) -> str:
            frame_summary.colno = frame_summary.end_colno = None
            return super().format_frame_summary(frame_summary)


def _escape_spaces(m: re.Match[str]) -> str:
    return "&nbsp;" * len(m.group(0))


def _html_escape(text: str) -> str:
    # Preserve single spaces since `&nbsp;` prevents line wrapping
    return _SPACES.sub(_escape_spaces, html.escape(text)).replace("\n", "<br>")
