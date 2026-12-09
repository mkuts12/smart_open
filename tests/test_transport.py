import importlib
import subprocess
import sys
import textwrap
import types
import unittest

import pytest

import smart_open
from smart_open import transport
from smart_open.transport import get_transport, register_transport


class TransportTest(unittest.TestCase):
    """Tests for Transport."""

    def test_registry_requires_declared_schemes(self):
        """Registry requires declared schemes."""
        with pytest.raises(ValueError, match=r"does not have a \.SCHEME or \.SCHEMES attribute"):
            register_transport("tests.fixtures.no_schemes_transport")

    def test_registry_errors_on_double_register_scheme(self):
        """Registry errors on double register scheme."""
        register_transport("tests.fixtures.good_transport")
        with pytest.raises(AssertionError):
            register_transport("tests.fixtures.good_transport")

    def test_registry_errors_get_transport_for_module_with_missing_deps(self):
        """Registry errors get transport for module with missing deps."""
        register_transport("tests.fixtures.missing_deps_transport")
        with pytest.raises(ImportError):
            get_transport("missing")


def _run_python(code):
    """Run ``code`` in a fresh interpreter, so ``sys.modules`` starts empty, and return its stdout."""
    cmd = [sys.executable, "-c", textwrap.dedent(code)]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)  # noqa: S603  # our own test code
    assert result.returncode == 0, result.stderr
    return result.stdout


class LazyTransportTest(unittest.TestCase):
    """Built-in transports, and their cloud SDKs, are imported only when a scheme needs them."""

    def test_import_does_not_import_other_transports(self):
        """Importing smart_open and smart_open.s3 leaves the other transports and their SDKs alone."""
        out = _run_python("""
            import sys
            import smart_open
            import smart_open.s3
            unwanted = ("smart_open.azure", "smart_open.gcs", "smart_open.ssh", "smart_open.http",
                        "smart_open.webhdfs", "smart_open.ftp", "smart_open.hdfs",
                        "azure", "google.cloud", "paramiko", "requests")
            print(sorted(m for m in unwanted if m in sys.modules))
        """)
        assert out.strip() == "[]"

    def test_scheme_imports_only_its_transport(self):
        """Opening a scheme imports its transport and no other."""
        out = _run_python("""
            import sys
            from smart_open.transport import get_transport
            print(get_transport("viewfs").__name__, get_transport("hdfs").__name__)
            print("smart_open.azure" in sys.modules, "smart_open.s3" in sys.modules)
        """)
        assert out.split() == ["smart_open.hdfs", "smart_open.hdfs", "False", "False"]

    def test_concurrent_first_use(self):
        """Threads that use a scheme for the first time at once all get its transport."""
        out = _run_python("""
            import concurrent.futures
            from smart_open.transport import get_transport
            with concurrent.futures.ThreadPoolExecutor(16) as pool:
                names = set(pool.map(lambda s: get_transport(s).__name__, ["ftp", "ftps"] * 30))
            print(sorted(names))
        """)
        assert out.strip() == "['smart_open.ftp']"

    def test_submodule_attribute_access(self):
        """``import smart_open`` still gives access to ``smart_open.s3`` and the other transports."""
        out = _run_python("""
            import smart_open
            print(smart_open.s3.iter_bucket.__module__, smart_open.azure.SCHEME)
        """)
        assert out.split() == ["smart_open.s3", "azure"]

    def test_parse_uri_for_every_scheme(self):
        """parse_uri works for each built-in scheme."""
        for scheme in (
            "azure",
            "ftp",
            "ftps",
            "gcs",
            "gs",
            "hdfs",
            "viewfs",
            "http",
            "https",
            "s3",
            "s3a",
            "s3n",
        ):
            assert smart_open.parse_uri(f"{scheme}://host/path/key").scheme == scheme
        for scheme in ("ssh", "scp", "sftp", "webhdfs"):
            assert smart_open.parse_uri(f"{scheme}://user@host:22/path/key").scheme == scheme

    def test_builtin_table_matches_modules(self):
        """The scheme table used for lazy loading matches each module's SCHEME/SCHEMES."""
        for module_name, schemes in transport._BUILTIN_TRANSPORTS.items():
            module = importlib.import_module(module_name)
            assert tuple(getattr(module, "SCHEMES", None) or (module.SCHEME,)) == schemes, module_name

    def test_supported_schemes(self):
        """SUPPORTED_SCHEMES lists the built-in schemes whose dependencies are installed."""
        expected = {transport.NO_SCHEME, "file"}
        for module_name, schemes in transport._BUILTIN_TRANSPORTS.items():
            if not getattr(importlib.import_module(module_name), "MISSING_DEPS", False):
                expected.update(schemes)
        assert tuple(sorted(expected)) == transport.SUPPORTED_SCHEMES
        from smart_open.transport import SUPPORTED_SCHEMES  # the from-import form

        assert SUPPORTED_SCHEMES == transport.SUPPORTED_SCHEMES

    def test_register_builtin_scheme_twice(self):
        """Registering another module for a built-in scheme still fails, as it did when it was eager."""
        module = types.ModuleType("my_ftp")
        module.SCHEME = "ftp"
        module.open = module.open_uri = module.parse_uri = lambda *_: None
        with pytest.raises(AssertionError):
            register_transport(module)

    def test_missing_deps_error(self):
        """A scheme whose dependencies are missing raises the same ImportError as before."""
        out = _run_python("""
            import sys
            sys.modules["boto3"] = None  # makes "import boto3" raise ImportError
            import smart_open
            from smart_open import transport
            try:
                smart_open.open("s3://bucket/key")
            except ImportError as e:
                print(str(e) == transport._MISSING_DEPS_ERROR % {"module": "s3"})
            print("s3" in transport.SUPPORTED_SCHEMES)
        """)
        assert out.split() == ["True", "False"]

    def test_failed_import_is_retried(self):
        """A transport whose import fails is retried on next use, instead of becoming an unknown scheme."""
        out = _run_python("""
            from unittest import mock
            from smart_open.transport import get_transport
            with mock.patch("importlib.import_module", side_effect=RuntimeError("boom")):
                try:
                    get_transport("ftp")
                except RuntimeError as e:
                    print(e)
            print(get_transport("ftps").__name__)
        """)
        assert out.split() == ["boom", "smart_open.ftp"]
