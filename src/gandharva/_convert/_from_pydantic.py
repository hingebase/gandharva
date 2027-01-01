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

__all__ = ["from_pydantic_field"]

import posixpath
import types
from collections.abc import Callable
from typing import Protocol, assert_never, cast, get_args, get_origin

import pandera.xarray as pa
import pydantic.fields
import pydantic_core
import xarray as xr
from upath import UPath


def from_pydantic_field(
    source: object,
    validator: "_Validator",
    target: pydantic.fields.FieldInfo,
) -> tuple[object, Callable[[], object] | None]:
    ann = cast("object", target.annotation)
    if isinstance(ann, types.GenericAlias):
        origin = get_origin(ann)
        if issubclass(origin, xr.Dataset):
            match get_args(ann):
                case [type() as model] if issubclass(model, pa.DatasetModel):
                    return _upath_to_xarray(source, validator, model)
                case _:
                    return _upath_to_xarray(source, validator)
    elif isinstance(ann, type):
        if issubclass(ann, xr.Dataset):
            return _upath_to_xarray(source, validator)
        if False:  # More types may be added in the future
            assert_never(ann)
    return source, None


class _Validator(Protocol):
    # More overloads may be added in the future
    def __call__(self, source: UPath, /) -> UPath: ...


def _upath_to_xarray(
    source: object,
    validator: _Validator,
    target: type[pa.DatasetModel] | None = None,
) -> tuple[xr.Dataset, Callable[[], object]]:
    if not isinstance(source, UPath):
        raise TypeError
    source = validator(source)
    if _zarr_json(source).is_file():
        if storage_options := source.storage_options:
            storage_options = dict(storage_options)
        else:
            storage_options = None
        data = xr.open_zarr(  # pyright: ignore[reportUnknownMemberType]
            str(source),
            chunks=None,
            consolidated=False,
            storage_options=storage_options,
            zarr_format=3,
        )
    else:
        if source.storage_options:
            raise NotImplementedError
        data = xr.open_dataset(  # pyright: ignore[reportUnknownMemberType]
            str(source),
            engine="netcdf4",
            auto_complex=True,
        )
    cleanup = data.close
    if target:
        try:
            data = target.validate(data)
        except:
            cleanup()
            raise
    return data, cleanup


def _zarr_json(source: UPath) -> UPath:
    if source.protocol:
        url = pydantic_core.Url(str(source))
        if (host := url.host) and (path := url.path):
            url = pydantic_core.Url.build(
                scheme=url.scheme,
                username=url.username,
                password=url.password,
                host=host,
                port=url.port,
                # https://github.com/pydantic/pydantic-core/pull/1173
                path=posixpath.join(path.lstrip("/"), "zarr.json"),
                query=url.query,
                fragment=url.fragment,
            )
            return UPath(str(url), **source.storage_options)
    return source / "zarr.json"
