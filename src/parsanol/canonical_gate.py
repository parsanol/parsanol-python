"""RFC 8785 (JCS) canonicalization and the canonical gate over it, through
the engine's own implementation (parsanol >= 1.8.1): every runtime hands the
engine the same value map and reads back the same bytes.

This is NOT the artifact checksum's canonicalization (`parsanol.canonical`,
the compiler's byte-exact payload with the B6 float form). The gate's
identity sorts object keys by UTF-16 code unit -- which is not codepoint
order -- and spells floats the ECMAScript way (`-0.0` canonicalizes to `0`).
"""

from __future__ import annotations

import json

from . import _ffi


def canonical_json(value) -> str:
    """The RFC 8785 canonical JSON of a value tree: dict, list, str, int,
    float, bool and None, as `json.loads` spells them.

    The value crosses to the engine as JSON text (`json.dumps`), so a float
    arrives in its shortest round-trip spelling and the engine re-spells it
    the ECMAScript way. A non-JSON value -- NaN, infinity, a lone surrogate
    -- refuses rather than serializing into something no other runtime
    reproduces.
    """
    return _ffi.canonical_json(json.dumps(value, ensure_ascii=False))


def canonical_sha256(value) -> str:
    """The lowercase hex sha256 of `canonical_json(value)`: the canonical
    gate a runtime checks its own value map against."""
    return _ffi.canonical_sha256(json.dumps(value, ensure_ascii=False))
