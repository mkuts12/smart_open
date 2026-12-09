#
# Copyright (C) 2020 Radim Rehurek <me@radimrehurek.com>
#
# This code is distributed under the terms and conditions
# from the MIT License (MIT).
#
"""Maintains a registry of transport mechanisms.

The main entrypoint is :func:`get_transport`.  See also :file:`EXTENDING.md`.

"""

from __future__ import annotations

import importlib
import logging
import threading
from typing import TYPE_CHECKING

import smart_open.local_file

if TYPE_CHECKING:
    from types import ModuleType

logger = logging.getLogger(__name__)

NO_SCHEME = ""

_REGISTRY: dict[str, ModuleType] = {NO_SCHEME: smart_open.local_file}
_ERRORS: dict[str, str] = {}

# Imported on first use of one of their schemes, so importing smart_open does not import every cloud SDK.
_BUILTIN_TRANSPORTS: dict[str, tuple[str, ...]] = {
    "smart_open.azure": ("azure",),
    "smart_open.ftp": ("ftp", "ftps"),
    "smart_open.gcs": ("gcs", "gs"),
    "smart_open.hdfs": ("hdfs", "viewfs"),
    "smart_open.http": ("http", "https"),
    "smart_open.s3": ("s3", "s3n", "s3a"),
    "smart_open.ssh": ("ssh", "scp", "sftp"),
    "smart_open.webhdfs": ("webhdfs",),
}
_LAZY: dict[str, str] = {}
_LAZY_LOCK = threading.RLock()
_MISSING_DEPS_ERROR = """You are trying to use the %(module)s functionality of smart_open
but you do not have the correct %(module)s dependencies installed. Try:

    pip install smart_open[%(module)s]

"""


def register_transport(submodule: str | ModuleType) -> None:
    """Register a submodule as a transport mechanism for ``smart_open``.

    This module **must** have:

        - `SCHEME` attribute (or `SCHEMES`, if the submodule supports multiple schemes)
        - `open` function
        - `open_uri` function
        - `parse_uri' function

    Once registered, you can get the submodule by calling :func:`get_transport`.

    """
    if isinstance(submodule, str):
        module_name = submodule
        try:
            submodule = importlib.import_module(submodule)
        except ImportError:
            return
    else:
        module_name = submodule.__name__
    # Save only the last module name piece
    module_name = module_name.rsplit(".")[-1]

    if hasattr(submodule, "SCHEME"):
        schemes = [submodule.SCHEME]
    elif hasattr(submodule, "SCHEMES"):
        schemes = submodule.SCHEMES
    else:
        msg = f"{submodule!r} does not have a .SCHEME or .SCHEMES attribute"
        raise ValueError(msg)

    for f in ("open", "open_uri", "parse_uri"):
        assert hasattr(submodule, f), f"{submodule!r} is missing {f!r}"  # noqa: S101  # internal precondition; misuse should crash loudly

    for scheme in schemes:
        _load_lazy(scheme)
        assert scheme not in _REGISTRY  # noqa: S101  # internal precondition; misuse should crash loudly
        if getattr(submodule, "MISSING_DEPS", False):
            _ERRORS[scheme] = module_name
        else:
            _REGISTRY[scheme] = submodule


def get_transport(scheme: str) -> ModuleType:
    """Get the submodule that handles transport for the specified scheme.

    This submodule must have been previously registered via :func:`register_transport`.

    """
    if scheme not in _REGISTRY and scheme not in _ERRORS:
        _load_lazy(scheme)
    if scheme in _ERRORS:
        raise ImportError(_MISSING_DEPS_ERROR % {"module": _ERRORS[scheme]})
    if scheme in _REGISTRY:
        return _REGISTRY[scheme]
    expected = _supported_schemes()
    readme_url = "https://github.com/piskvorky/smart_open/blob/master/README.md"
    message = (
        "Unable to handle scheme {scheme!r}, expected one of {expected!r}. "
        "Extra dependencies required by {scheme!r} may be missing. "
        "See <{readme_url}> for details.".format(**locals())
    )
    raise NotImplementedError(message)


def _load_lazy(scheme: str) -> None:
    """Import and register the built-in transport for ``scheme``, if it is still pending."""
    with _LAZY_LOCK:
        module_name = _LAZY.get(scheme)
        if module_name is None:
            return
        pending = [s for s, m in _LAZY.items() if m == module_name]
        for s in pending:
            del _LAZY[s]
        try:
            register_transport(module_name)
        except BaseException:
            _LAZY.update(dict.fromkeys(pending, module_name))  # retry, and re-raise, on next use
            raise


def _supported_schemes() -> tuple[str, ...]:
    """Return the schemes of the built-in transports whose dependencies are installed, importing them all."""
    with _LAZY_LOCK:
        for scheme in list(_LAZY):
            _load_lazy(scheme)
        builtin_modules = {smart_open.local_file.__name__, *_BUILTIN_TRANSPORTS}
        return tuple(sorted(s for s, m in _REGISTRY.items() if m.__name__ in builtin_modules))


def __getattr__(name: str) -> tuple[str, ...]:
    """Compute ``SUPPORTED_SCHEMES`` on first access (PEP 562), as it imports every built-in transport."""
    if name == "SUPPORTED_SCHEMES":
        globals()[name] = _supported_schemes()
        return globals()[name]
    msg = f"module {__name__!r} has no attribute {name!r}"
    raise AttributeError(msg)


register_transport(smart_open.local_file)
_LAZY.update({scheme: name for name, schemes in _BUILTIN_TRANSPORTS.items() for scheme in schemes})
