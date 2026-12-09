import builtins
import importlib
import inspect
import io
import sys
import unittest
from unittest import mock

from smart_open import doctools, transport


class DocstringStdoutTests(unittest.TestCase):
    """The docstring builders run at import time and must leave sys.stdout alone."""

    def _stdout_seen_by_print(self, tweak):
        """Call ``tweak`` on a stub and return the sys.stdout value seen by each print call."""

        def stub():
            pass

        stub.__doc__ = doctools.PLACEHOLDER
        seen = []
        real_print = builtins.print

        def recording_print(*args, **kwargs):
            seen.append(sys.stdout)
            return real_print(*args, **kwargs)

        with mock.patch("builtins.print", recording_print):
            tweak(stub)

        assert stub.__doc__ != doctools.PLACEHOLDER
        return seen

    def test_tweak_open_docstring_does_not_rebind_stdout(self):
        """sys.stdout is process-global, so rebinding it diverts output from other threads."""
        sentinel = io.StringIO()
        with mock.patch("sys.stdout", sentinel):
            seen = self._stdout_seen_by_print(doctools.tweak_open_docstring)
        assert seen
        assert all(s is sentinel for s in seen)
        assert sentinel.getvalue() == ""

    def test_tweak_parse_uri_docstring_does_not_rebind_stdout(self):
        """sys.stdout is process-global, so rebinding it diverts output from other threads."""
        sentinel = io.StringIO()
        with mock.patch("sys.stdout", sentinel):
            seen = self._stdout_seen_by_print(doctools.tweak_parse_uri_docstring)
        assert seen
        assert all(s is sentinel for s in seen)
        assert sentinel.getvalue() == ""


class TransportMetadataTests(unittest.TestCase):
    """The docstrings are built from transport sources, without importing the transports."""

    def test_stand_in_matches_module(self):
        """Each built-in transport's stand-in has the same documented attributes as the module."""
        for module_name in transport._BUILTIN_TRANSPORTS:
            stand_in = doctools._read_transport_metadata(module_name)
            module = importlib.import_module(module_name)
            assert stand_in.__file__ == module.__file__
            assert (stand_in.__doc__ or "").split("\n")[0] == (module.__doc__ or "").split("\n")[0]
            assert inspect.cleandoc(stand_in.open.__doc__) == inspect.cleandoc(module.open.__doc__)
            for attr in ("SCHEME", "SCHEMES", "URI_EXAMPLES"):
                assert getattr(stand_in, attr, None) == getattr(module, attr, None), (module_name, attr)

    def test_parse_up_to_open_falls_back_to_whole_source(self):
        """Constants after ``open`` are still found."""
        source = 'def open():\n    """Doc."""\n\n\nSCHEME = "x"\n'
        tree = doctools._parse_up_to_open(source)
        assert [type(node).__name__ for node in tree.body] == ["FunctionDef", "Assign"]
