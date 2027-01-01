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
from holoviews.core.options import AbbreviatedException  # pyright: ignore[reportMissingTypeStubs]
from matplotlib import animation
from panel.pane import HTML
from panel.ui import Alert, Traceback
from panel.viewable import Viewable

from gandharva import _utils
from gandharva._typing import Gandharva

from . import _common


def alert(obj: object, *, title: str | None = None) -> Alert:
    return Alert(
        obj,
        margin=5,
        severity="error",
        sizing_mode="stretch_width",
        title=title,
    )


@functools.singledispatch
def gui_error_handler(exc: Exception) -> Alert | Traceback:
    return Traceback(exc, expanded=True)


@gui_error_handler.register
def _(exc: ExceptionGroup) -> Alert:
    te = traceback.TracebackException(
        type(exc),
        exc,
        exc.__traceback__,
        compact=True,
    )
    te.exceptions = None
    inner = Traceback("".join(te.format()), expanded=True)
    # ruff: disable[private-member-access]
    pane = alert(inner, title=inner._title)  # pyright: ignore[reportPrivateUsage]
    inner._title = ""  # pyright: ignore[reportPrivateUsage]
    # ruff: enable[private-member-access]
    pane += map(gui_error_handler, exc.exceptions)
    return pane


@gui_error_handler.register
def _(exc: starlette.exceptions.HTTPException) -> Traceback:
    message = cast("object", exc.detail)
    if not isinstance(message, str):
        message = json.dumps(message, ensure_ascii=False, indent=2)
    return Traceback(message=message)


@gui_error_handler.register
def _(exc: fastapi.exceptions.RequestValidationError) -> Traceback:
    title, message = str(exc).split(":\n", 1)
    return Traceback(title=title, message=message)


@gui_error_handler.register
def _(exc: pydantic.ValidationError) -> Traceback:
    title, message = str(exc).split("\n", 1)
    return Traceback(title=title, message=message)


@gui_error_handler.register
def _(exc: AbbreviatedException) -> Alert | Traceback:
    return gui_error_handler(exc.value)


@gui_error_handler.register
def _(exc: _utils.AbortedError) -> Traceback:
    return Traceback(message=str(exc))


@gui_error_handler.register(_utils.ReturnThePanelWrappedInThisError)
def _(exc: _utils.ReturnThePanelWrappedInThisError[Alert]) -> Alert:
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
) -> Viewable:
    reset_contextbar(contextbar, contextbar_open)
    data = fastapi.encoders.jsonable_encoder(value)
    return _RichDisplay(app).element(data)


@to_panel.register
def _(
    value: Viewable,
    app: type[Gandharva],
    contextbar: pn.rx,
    contextbar_open: pn.rx,
) -> Viewable:
    del app
    reset_contextbar(contextbar, contextbar_open)
    return value


@to_panel.register
def _(
    value: hv.core.Dimensioned,
    app: type[Gandharva],
    contextbar: pn.rx,
    contextbar_open: pn.rx,
) -> Viewable:
    del app
    if info := _utils.undisplayable_info(value, html=True):
        return alert(HTML(info), title="TypeError")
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
class _RichDisplay(_common.RichDisplay[HTML, pn.pane.DataFrame, pn.ui.Table]):
    app: type[Gandharva]

    @override
    def text(self, data: str) -> HTML:
        kwargs = dict(self.app.panel_html_params(), object=html.escape(data))
        return HTML(**kwargs)

    @override
    def long_table(self, data: _common.LongTable) -> pn.pane.DataFrame:
        df = pd.DataFrame(list(data), dtype=object)
        kwargs = dict(
            self.app.panel_dataframe_params(),
            header=False,
            object=df,
        )
        return pn.pane.DataFrame(**kwargs)

    @override
    def wide_table(self, data: _common.WideTable) -> pn.ui.Table:
        columns = sorted(set(itertools.chain.from_iterable(data)))
        df = pd.DataFrame.from_records(data, columns=columns)
        kwargs = dict(self.app.panel_table_params(df), object=df)
        return pn.ui.Table(**kwargs)
