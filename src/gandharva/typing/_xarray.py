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

__all__ = ["Dataset"]

import contextlib
import importlib
import os
from typing import TYPE_CHECKING

import hvplot.xarray  # pyright: ignore[reportMissingTypeStubs]  # ruff: ignore[typing-only-third-party-import]
import pandera.typing.xarray as xr
import platformdirs

if TYPE_CHECKING:
    class Dataset[T](xr.Dataset[T]):
        @property
        def interactive(self) -> hvplot.xarray.XArrayInteractive: ...
else:
    with contextlib.suppress(ImportError):
        importlib.import_module("metpy")
    Dataset = xr.Dataset

os.environ.setdefault(
    "HYPOTHESIS_STORAGE_DIRECTORY",
    platformdirs.user_cache_dir("gandharva", appauthor=False),
)
