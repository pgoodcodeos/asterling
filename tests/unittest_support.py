from __future__ import annotations

import atexit
import inspect
import os
import shutil
import tempfile
import unittest
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

_SCOPED_FIXTURES: dict[tuple[str, str], object] = {}
_SCOPED_FINALIZERS: list[Callable[[], None]] = []
_TEMPORARY_DIRECTORIES: list[Path] = []
_MISSING = object()


class MonkeyPatch:
    """Small standard-library replacement for the patch operations used by this suite."""

    def __init__(self):
        self._patches: list[object] = []
        self._environment: dict[str, str | None] = {}

    def setattr(self, target, name, value=_MISSING) -> None:
        active_patch = patch(target, name) if value is _MISSING else patch.object(target, name, value)
        active_patch.start()
        self._patches.append(active_patch)

    def setenv(self, name: str, value: str) -> None:
        if name not in self._environment:
            self._environment[name] = os.environ.get(name)

        os.environ[name] = value

    def undo(self) -> None:
        for active_patch in reversed(self._patches):
            active_patch.stop()

        self._patches.clear()
        for name, previous in self._environment.items():
            if previous is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = previous

        self._environment.clear()


class TemporaryPathFactory:
    def mktemp(self, prefix: str) -> Path:
        path = Path(tempfile.mkdtemp(prefix=f"{prefix}-")).resolve()
        _TEMPORARY_DIRECTORIES.append(path)
        return path


def fixture(function=None, *, scope: str = "function"):
    def decorate(provider):
        provider._unittest_fixture_scope = scope
        return provider

    return decorate(function) if function is not None else decorate


def parametrize(names: str, values):
    parameter_names = tuple(name.strip() for name in names.split(","))

    def decorate(function):
        function._unittest_parameters = (parameter_names,
            tuple(value if isinstance(value, tuple) else (value,) for value in values))
        return function

    return decorate


@contextmanager
def raises(exception_type, match: str | None = None):
    assertion = unittest.TestCase()
    context = (
        assertion.assertRaisesRegex(exception_type, match)
        if match is not None
        else assertion.assertRaises(exception_type)
    )
    with context as caught:
        yield caught


class _Resources:
    def __init__(self, namespace: dict[str, object]):
        self.namespace = namespace
        self.cleanups: list[Callable[[], None]] = []
        self.values: dict[str, object] = {}

    def resolve(self, name: str):
        if name in self.values:
            return self.values[name]

        if name == "tmp_path":
            directory = tempfile.TemporaryDirectory()
            self.cleanups.append(directory.cleanup)
            value = Path(directory.name).resolve()
        elif name == "tmp_path_factory":
            value = TemporaryPathFactory()
        elif name == "monkeypatch":
            value = MonkeyPatch()
            self.cleanups.append(value.undo)
        else:
            provider = self.namespace.get(name)
            if not callable(provider) or not hasattr(provider, "_unittest_fixture_scope"):
                raise TypeError(f"Unknown unittest fixture: {name}")

            value = self._fixture_value(name, provider)

        self.values[name] = value
        return value

    def _fixture_value(self, name: str, provider: Callable):
        scope = provider._unittest_fixture_scope
        key = (provider.__module__, name)
        if scope != "function" and key in _SCOPED_FIXTURES:
            return _SCOPED_FIXTURES[key]

        arguments = {parameter: self.resolve(parameter) for parameter in inspect.signature(provider).parameters}
        provided = provider(**arguments)
        finalizer = None
        if isinstance(provided, Iterator):
            iterator = provided
            value = next(iterator)

            def finalize() -> None:
                try:
                    next(iterator)
                except StopIteration:
                    pass
                finally:
                    iterator.close()

            finalizer = finalize
        else:
            value = provided

        if scope == "function":
            if finalizer:
                self.cleanups.append(finalizer)
        else:
            _SCOPED_FIXTURES[key] = value
            if finalizer:
                _SCOPED_FINALIZERS.append(finalizer)

        return value

    def close(self) -> None:
        for cleanup in reversed(self.cleanups):
            cleanup()


def make_load_tests(namespace: dict[str, object]):
    """Build unittest cases from the suite's compact function-style tests."""

    class FunctionTests(unittest.TestCase):
        maxDiff = None

    for test_name, function in tuple(namespace.items()):
        if not test_name.startswith("test_") or not callable(function):
            continue

        parameters = getattr(function, "_unittest_parameters", None)
        cases = parameters[1] if parameters else ((),)
        parameter_names = parameters[0] if parameters else ()
        for case_index, case_values in enumerate(cases):
            method_name = test_name if len(cases) == 1 else f"{test_name}_{case_index + 1}"

            def run_test(self, function=function, parameter_names=parameter_names, case_values=case_values):
                resources = _Resources(namespace)
                supplied = dict(zip(parameter_names, case_values))
                try:
                    arguments = {
                        name: supplied[name] if name in supplied else resources.resolve(name)
                        for name in inspect.signature(function).parameters
                    }
                    function(**arguments)
                finally:
                    resources.close()

            run_test.__name__ = method_name
            setattr(FunctionTests, method_name, run_test)

    def load_tests(loader, standard_tests, pattern):
        return loader.loadTestsFromTestCase(FunctionTests)

    return load_tests


def _cleanup_scoped_resources() -> None:
    for finalizer in reversed(_SCOPED_FINALIZERS):
        finalizer()

    for directory in reversed(_TEMPORARY_DIRECTORIES):
        shutil.rmtree(directory, ignore_errors=True)


atexit.register(_cleanup_scoped_resources)
