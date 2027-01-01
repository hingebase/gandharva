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

"""Gandharva: All-purpose data science application builder."""

__all__ = [
    "ApplicationBuilderError",
    "ApplicationRegisterError",
    "Coordinate",
    "DataArrayConfig",
    "Dataset",
    "DatasetConfig",
    "Error",
    "Field",
    "Gandharva",
    "gui_error_handler",
    "run",
]

from pandera.api.xarray.model_config import DataArrayConfig, DatasetConfig
from pandera.typing.xarray import Coordinate
from pydantic import Field

from . import typing as typing
from ._app import Gandharva
from ._runner import gui_error_handler, run
from .exceptions import (
    ApplicationBuilderError,
    ApplicationRegisterError,
    Error,
)
from .typing import Dataset
