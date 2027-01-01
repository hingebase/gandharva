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

"""Exception definitions."""

__all__ = [
    "ApplicationBuilderError",
    "ApplicationRegisterError",
    "Error",
]


class Error(Exception):
    """Base class for known run-time exceptions in Gandharva."""


class ApplicationBuilderError(Error):
    """Fail to build a Gandharva application."""


class ApplicationRegisterError(Error):
    """Fail to register a sub-application."""


class InternalWarning(RuntimeWarning, Error):  # ruff: ignore[exception-class-without-error-suffix]
    """Potential bug in Gandharva or its dependencies.

    This exception is not exposed in the main `gd` namespace.
    """
