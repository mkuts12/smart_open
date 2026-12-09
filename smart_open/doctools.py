#
# Copyright (C) 2019 Radim Rehurek <me@radimrehurek.com>
#
# This code is distributed under the terms and conditions
# from the MIT License (MIT).
#

"""Common functions for working with docstrings.

For internal use only.
"""

from __future__ import annotations

import ast
import contextlib
import functools
import importlib
import importlib.util
import inspect
import io
import re
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

from . import compression, transport

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

#
# Python 3.13+ automatically trims docstrings (like inspect.cleandoc),
# so we need to adjust the placeholder and indentation accordingly.
#
if sys.version_info >= (3, 13):
    PLACEHOLDER = "smart_open/doctools.py magic goes here"
    LPAD = ""
else:
    PLACEHOLDER = "    smart_open/doctools.py magic goes here"
    LPAD = "    "

_TRANSPORT_OPEN = re.compile(r"^def open\(", re.MULTILINE)
_NEXT_TOP_LEVEL_LINE = re.compile(r"^[^\s#)]", re.MULTILINE)


def extract_kwargs(docstring: str | None) -> list[list[Any]]:
    """Extract keyword argument documentation from a Google-style ``Args:`` section.

    Args:
        docstring: The docstring to extract keyword arguments from.

    Returns:
        A list of ``[name, type, description_lines]`` triples. ``type`` is
        always an empty string since Google-style docstrings in this codebase
        don't carry argument types, and ``description_lines`` is a list of
        lines.

    Note:
        The implementation expects:

        1. The parameters are under an ``Args:`` header
        2. Argument lines start with 4 spaces of indent (``    name: desc``)
        3. Continuation lines for a description are indented with 8 spaces
        4. The ``Args:`` section ends with an empty line or another section header.

    Example:
        >>> docstring = '''The foo function.
        ... Args:
        ...     bar: This parameter is the bar.
        ...     baz: This parameter is the baz.
        ...
        ... '''
        >>> kwargs = extract_kwargs(docstring)
        >>> kwargs[0]
        ['bar', '', ['This parameter is the bar.']]
    """
    if not docstring:
        return []

    lines = inspect.cleandoc(docstring).split("\n")

    for idx, line in enumerate(lines):
        if line.rstrip() == "Args:":
            lines = lines[idx + 1 :]
            break
    else:
        return []

    kwargs: list[list[Any]] = []
    for line in lines:
        if not line.strip():  # stop at the first empty line encountered
            break
        # Argument line: 4-space indent, then ``name: description``.
        if line.startswith("    ") and not line.startswith("        "):
            stripped = line[4:]
            if ":" not in stripped:
                continue
            name, desc = stripped.split(":", 1)
            kwargs.append([name.strip(), "", [desc.strip()] if desc.strip() else []])
            continue
        # Continuation line for the previous arg: 8-space (or deeper) indent.
        if line.startswith("        ") and kwargs:
            kwargs[-1][-1].append(line.strip())

    return kwargs


def to_docstring(kwargs: list[Any], lpad: str = "") -> str:
    """Reconstruct a docstring from keyword argument info.

    Basically reverses :func:`extract_kwargs`.

    Args:
        kwargs: Output from the :func:`extract_kwargs` function.
        lpad: Padding string (from the left).

    Returns:
        The docstring snippet documenting the keyword arguments.

    Example:
        >>> kwargs = [
        ...     ("bar", "str, optional", ["This parameter is the bar."]),
        ...     ("baz", "int, optional", ["This parameter is the baz."]),
        ... ]
        >>> print(to_docstring(kwargs), end="")
        bar: str, optional
            This parameter is the bar.
        baz: int, optional
            This parameter is the baz.
    """
    buf = io.StringIO()
    for name, type_, description in kwargs:
        if type_:
            buf.write(f"{lpad}{name}: {type_}\n")
        else:
            buf.write(f"{lpad}{name}:\n")
        for line in description:
            buf.write(f"{lpad}    {line}\n")
    return buf.getvalue()


def extract_examples_from_readme(indent: str | None = None) -> str:
    """Extract examples from this project's README.md file.

    Args:
        indent: Prepend each line with this string.  Should contain some number
            of spaces.

    Returns:
        The examples as a single string.

    Note:
        Quite fragile, depends on the example markers and the fenced code block
        inside the README.md file.
    """
    if indent is None:
        indent = LPAD
    readme_path = Path(__file__).resolve().parent.parent / "README.md"
    try:
        text = readme_path.read_text(encoding="utf-8")
        body = text.split("<!-- doctools_before_examples -->", 1)[1]
        body = body.split("<!-- doctools_after_examples -->", 1)[0]
        # keep only the contents of the ```python ... ``` fenced code block
        body = body.split("```python", 1)[1].rsplit("```", 1)[0]
        lines = body.strip("\n").split("\n")
        return "".join(indent + line + "\n" for line in lines)
    except Exception:  # noqa: BLE001  # README parsing is best-effort; any failure falls back gracefully
        return indent + "See README.md"


def _parse_up_to_open(source: str) -> ast.Module:
    """Parse a transport's source up to the end of ``open``, as parsing all of ``s3.py`` costs MBs of memory.

    Falls back to the whole source when the cut is not valid Python or drops ``SCHEME``/``SCHEMES``.
    """
    match = _TRANSPORT_OPEN.search(source)
    end = _NEXT_TOP_LEVEL_LINE.search(source, match.end()) if match else None
    if end:
        with contextlib.suppress(SyntaxError):
            tree = ast.parse(source[: end.start()])
            names = {
                t.id
                for n in tree.body
                if isinstance(n, ast.Assign)
                for t in n.targets
                if isinstance(t, ast.Name)
            }
            if names & {"SCHEME", "SCHEMES"}:
                return tree
    return ast.parse(source)


@functools.cache
def _read_transport_metadata(module_name: str) -> ModuleType | None:
    """Read a transport's documented attributes from its source, as importing it would import its cloud SDK.

    The stand-in module has ``__file__``, ``__doc__``, ``open.__doc__`` and the literal ``SCHEME``,
    ``SCHEMES`` and ``URI_EXAMPLES``. Without readable source, the transport is imported instead.
    """
    spec = importlib.util.find_spec(module_name)
    origin = spec.origin if spec else None
    try:
        source = Path(origin).read_text(encoding="utf-8") if origin else None
    except (OSError, ValueError):
        source = None
    if source is None:
        try:
            return importlib.import_module(module_name)
        except ImportError:
            return None

    tree = _parse_up_to_open(source)
    stand_in = ModuleType(module_name, ast.get_docstring(tree, clean=False))
    stand_in.__dict__.update(__file__=origin, open=SimpleNamespace(__doc__=None))
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "open":
            stand_in.__dict__["open"].__doc__ = ast.get_docstring(node, clean=False)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in ("SCHEME", "SCHEMES", "URI_EXAMPLES"):
                    with contextlib.suppress(ValueError):
                        stand_in.__dict__[target.id] = ast.literal_eval(node.value)
    return stand_in


def _iter_transports() -> Iterator[tuple[str, ModuleType]]:
    """Yield ``(scheme, module)`` for each transport, with a stand-in for each one that is not imported yet."""
    stand_ins: dict[str, ModuleType | None] = {}
    schemes = {**transport._REGISTRY, **transport._LAZY}  # noqa: SLF001  # intra-package coupling
    for scheme, module in sorted(schemes.items()):
        if isinstance(module, str):
            if module not in stand_ins:
                stand_ins[module] = _read_transport_metadata(module)
            module = stand_ins[module]  # noqa: PLW2901  # swap the name for its stand-in
            if module is None or getattr(module, "MISSING_DEPS", False):
                continue
        yield scheme, module


def tweak_open_docstring(f: Callable[..., Any]) -> None:
    """Inject transport, compression and example sections into ``f``'s docstring."""
    buf = io.StringIO()
    seen = set()

    root_path = Path(__file__).parent.parent
    body_pad = LPAD + "    "

    print(f"{LPAD}Transports:", file=buf)
    print(file=buf)
    for scheme, submodule in _iter_transports():
        if scheme == transport.NO_SCHEME or submodule in seen:
            continue
        seen.add(submodule)

        try:
            schemes = submodule.SCHEMES
        except AttributeError:
            schemes = [scheme]

        relpath = Path(cast("str", submodule.__file__)).relative_to(root_path)
        heading = "{} ({})".format("/".join(schemes), relpath)
        print(f"{body_pad}{heading}", file=buf)
        print(f"{body_pad}{'~' * len(heading)}", file=buf)
        print(f"{body_pad}{(submodule.__doc__ or '').split(chr(10))[0]}", file=buf)
        print(file=buf)

        kwargs = extract_kwargs(submodule.open.__doc__)
        if kwargs:
            print(to_docstring(kwargs, lpad=body_pad), file=buf)

    print(f"{LPAD}Examples:", file=buf)
    print(file=buf)
    print(extract_examples_from_readme(indent=body_pad), file=buf)

    print(f"{LPAD}Codecs:", file=buf)
    print(file=buf)
    print(f"{body_pad}smart_open supports transparent compression and decompression for files", file=buf)
    print(f"{body_pad}with the following extensions:", file=buf)
    print(file=buf)
    for extension in compression.get_supported_extensions():
        print(f"{body_pad}* {extension}", file=buf)
    print(file=buf)
    print(f"{body_pad}The codec is selected based on the file extension.", file=buf)

    #
    # The docstring can be None if -OO was passed to the interpreter.
    #
    if f.__doc__:
        f.__doc__ = f.__doc__.replace(PLACEHOLDER, buf.getvalue())


def tweak_parse_uri_docstring(f: Callable[..., Any]) -> None:
    """Inject supported schemes and example URIs into ``f``'s docstring."""
    buf = io.StringIO()
    seen = set()
    schemes = []
    examples = []

    for scheme, submodule in _iter_transports():
        if scheme == transport.NO_SCHEME or submodule in seen:
            continue

        seen.add(submodule)

        with contextlib.suppress(AttributeError):
            examples.extend(submodule.URI_EXAMPLES)

        try:
            schemes.extend(submodule.SCHEMES)
        except AttributeError:
            schemes.append(scheme)

    body_pad = LPAD + "    "

    print(f"{LPAD}Schemes:", file=buf)
    print(file=buf)
    for scheme in schemes:
        print(f"{body_pad}* {scheme}", file=buf)
    print(file=buf)
    print(f"{LPAD}Examples:", file=buf)
    print(file=buf)
    for example in examples:
        print(f"{body_pad}* {example}", file=buf)

    if f.__doc__:
        f.__doc__ = f.__doc__.replace(PLACEHOLDER, buf.getvalue())
