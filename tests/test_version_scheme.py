"""A runtime version IS the engine version plus a one-character runtime
revision (engine 1.6.0 -> 1.6.0.0; a runtime-only fix -> 1.6.0.1). The
engine is the one this package loads; every runtime -- this package, the
ruby gem, the npm packages -- versions this way.
"""
from __future__ import annotations

import re

import pytest

import parsanol
from parsanol import _ffi


def test_the_wheel_version_is_the_engine_version_plus_one_character():
    try:
        engine = _ffi.engine_version()
    except Exception as error:  # noqa: BLE001 - no native engine in this environment
        pytest.skip(f"the native engine is not available: {error}")
    version = parsanol.__version__
    assert re.fullmatch(r"\d+\.\d+\.\d+", engine), engine
    assert re.fullmatch(r"\d+\.\d+\.\d+\.[0-9]", version), version
    assert version[:-2] == engine, (version, engine)
