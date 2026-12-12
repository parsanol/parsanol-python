"""The canonical gate and the reverse writer through the C ABI (parsanol
>= 1.8.1): RFC 8785 + sha256 and the emission templates are the engine's,
so the Python runtime reads back the cross-runtime identity instead of
porting it.

The INI fixture is the lutaml/lutaml grammar-lens grammar, baked once by the
oracle compiler (`fixtures/ini_bound.json`, source beside it): its canonical
JSON, digest and PUT are the pins every runtime reproduces.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from parsanol import (
    PargArtifact,
    canonical_available,
    canonical_json_rfc8785,
    canonical_sha256,
    render_templates,
)
from parsanol import _ffi
from parsanol._ffi import ParsanolError

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "ini_bound.json"

INI_INPUT = "[core]\nname = x\n[extra]\ndebug = true\n"
INI_CANONICAL_JSON = (
    '{"sections":[{"name":"core"},{"name":"extra"}],'
    '"settings":[{"key":"name","value":"x"},{"key":"debug","value":"true"}]}'
)
INI_CANONICAL_SHA256 = "1ae756ad64921bd8b26a7dbaa237bae4c8a6329b02bb6f86334830f90006b307"
INI_CANONICAL_PUT = "[core]\n[extra]\nname = x\ndebug = true\n"
INI_TEMPLATES = {"sections": "[{name}]\n", "settings": "{key} = {value}\n"}

INI_VALUES = {
    "sections": [{"name": "core"}, {"name": "extra"}],
    "settings": [
        {"key": "name", "value": "x"},
        {"key": "debug", "value": "true"},
    ],
}


def require_canonical() -> None:
    if not canonical_available():
        pytest.skip(
            "the loaded libparsanol lacks parsanol_parg_canonical_json "
            "(requires parsanol >= 1.8.1)"
        )


def json_text(value) -> str:
    return json.dumps(value, ensure_ascii=False)


@pytest.fixture(scope="module")
def artifact() -> PargArtifact:
    return PargArtifact(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def bound(artifact: PargArtifact) -> dict:
    """The engine's parse-and-bind: the same call the Rust and wasm tiers
    make, so the map under the gate is the map they canonicalize."""
    return _ffi.parse_and_bind(artifact.envelope_text, "main", INI_INPUT)


# ---------------------------------------------------------------------------
# The cross-runtime INI fixture.
# ---------------------------------------------------------------------------


def test_the_ini_parse_binds_the_fixture_map(bound: dict) -> None:
    require_canonical()
    assert bound == INI_VALUES


def test_the_ini_map_carries_the_pinned_canonical_identity(bound: dict) -> None:
    require_canonical()
    assert canonical_json_rfc8785(bound) == INI_CANONICAL_JSON
    assert canonical_sha256(bound) == INI_CANONICAL_SHA256


def test_the_map_order_does_not_move_the_identity() -> None:
    require_canonical()
    reordered = {"settings": INI_VALUES["settings"], "sections": INI_VALUES["sections"]}
    assert canonical_json_rfc8785(reordered) == INI_CANONICAL_JSON
    assert canonical_sha256(reordered) == INI_CANONICAL_SHA256


def test_a_canonical_map_is_a_fixed_point() -> None:
    require_canonical()
    assert canonical_json_rfc8785(json.loads(INI_CANONICAL_JSON)) == INI_CANONICAL_JSON


def test_a_rejected_input_raises_the_engine_diagnosis(artifact: PargArtifact) -> None:
    require_canonical()
    with pytest.raises(ParsanolError, match="Parse failed"):
        _ffi.parse_and_bind(artifact.envelope_text, "main", "[unclosed")


# ---------------------------------------------------------------------------
# RFC 8785 edges, through the wrapper.
# ---------------------------------------------------------------------------


def test_keys_sort_by_utf16_code_unit() -> None:
    require_canonical()
    # U+10000 leads with the 0xD800 surrogate, so it sorts BEFORE U+E000
    # under UTF-16 code units and after it under UTF-8 bytes.
    astral = {"\ue000": "b", "\U00010000": "a"}
    assert canonical_json_rfc8785(astral) == '{"\U00010000":"a","\ue000":"b"}'
    # BMP text sorts the same both ways: digits, then the case-sensitive
    # letter order.
    assert canonical_json_rfc8785({"a": 1, "Z": 2, "1": 3}) == '{"1":3,"Z":2,"a":1}'


def test_floats_take_the_ecmascript_spelling() -> None:
    require_canonical()
    # A float crosses as JSON text and the engine re-spells it: -0.0 loses
    # its sign, and the shortest round-trip digits keep the RFC's own.
    for value, want in [
        (100.0, "100"),
        (-0.0, "0"),
        (0.000001, "0.000001"),
        (1e-7, "1e-7"),
        (1e21, "1e+21"),
        (333333333.33333329, "333333333.3333333"),
        (-1.5e300, "-1.5e+300"),
    ]:
        assert canonical_json_rfc8785(value) == want, f"{value!r}"


def test_strings_take_the_minimal_escapes() -> None:
    require_canonical()
    # The short escapes, \u00xx for the other controls, raw UTF-8 for
    # everything else -- no \/ escaping, no \uXXXX for text.
    assert canonical_json_rfc8785("\b\f\n\r\t\"\\") == '"\\b\\f\\n\\r\\t\\"\\\\"'
    assert canonical_json_rfc8785("\x00\x1f") == '"\\u0000\\u001f"'
    assert canonical_json_rfc8785("/é😀") == '"/é😀"'


def test_integers_and_literals_stay_exact() -> None:
    require_canonical()
    assert (
        canonical_json_rfc8785([1, -2, 18446744073709551615, True, False, None])
        == "[1,-2,18446744073709551615,true,false,null]"
    )


def test_a_non_finite_float_refuses_cleanly() -> None:
    require_canonical()
    # NaN has no JSON spelling, so the engine's decode refuses the text: a
    # Python exception, never a silently non-canonical serialization.
    with pytest.raises(ParsanolError, match="not valid JSON"):
        canonical_json_rfc8785({"a": float("nan")})
    with pytest.raises(ParsanolError, match="not valid JSON"):
        canonical_sha256([float("inf")])


def test_malformed_text_refuses_at_the_door() -> None:
    require_canonical()
    with pytest.raises(ParsanolError, match="not valid JSON"):
        _ffi.canonical_json("{")


# ---------------------------------------------------------------------------
# The reverse writer.
# ---------------------------------------------------------------------------


def test_the_writer_renders_the_canonical_put(bound: dict) -> None:
    require_canonical()
    assert render_templates(bound, INI_TEMPLATES) == INI_CANONICAL_PUT


def test_get_put_round_trips_to_the_same_identity(artifact: PargArtifact) -> None:
    require_canonical()
    bound = _ffi.parse_and_bind(artifact.envelope_text, "main", INI_INPUT)
    rendered = render_templates(bound, INI_TEMPLATES)
    rebound = _ffi.parse_and_bind(artifact.envelope_text, "main", rendered)
    assert canonical_sha256(rebound) == INI_CANONICAL_SHA256


def test_the_writer_refuses_a_value_with_no_template() -> None:
    require_canonical()
    values = dict(INI_VALUES)
    values["orphan"] = None
    with pytest.raises(ParsanolError, match="no emission template for the attribute 'orphan'"):
        render_templates(values, INI_TEMPLATES)


def test_the_writer_refuses_an_absent_field() -> None:
    require_canonical()
    templates = {"sections": "[{no_such_field}]\n", "settings": "{key} = {value}\n"}
    with pytest.raises(ParsanolError) as raised:
        render_templates(INI_VALUES, templates)
    message = str(raised.value)
    assert "no_such_field" in message and "sections" in message


def test_the_writer_takes_the_map_order_as_the_output_order() -> None:
    require_canonical()
    values = {"b": 1, "a": 2}
    templates = {"b": "B<{value}>", "a": "A<{value}>"}
    assert render_templates(values, templates) == "B<1>A<2>"


def test_the_writer_renders_every_value_shape() -> None:
    require_canonical()
    values = {
        "none": None,
        "items": [{"name": "a"}, {"name": None}],
        "scalars": ["x", 7],
        "one": {"name": "n"},
        "text": "t",
        "count": 3,
        "flag": False,
        "empty": [],
    }
    templates = {
        "none": "N<{value}>",
        "items": "I<{name}>",
        "scalars": "S<{value}>",
        "one": "O<{name}>",
        "text": "T<{value}>",
        "count": "C<{value}>",
        "flag": "F<{value}>",
        "empty": "E<{value}>",
    }
    assert render_templates(values, templates) == "I<a>I<>S<x>S<7>O<n>T<t>C<3>F<false>"


def test_a_native_context_carries_the_same_doors(artifact: PargArtifact) -> None:
    require_canonical()
    context = _ffi.NativeContext()
    try:
        assert context.canonical_available()
        bound = context.parse_and_bind(artifact.envelope_text, "main", INI_INPUT)
        assert context.canonical_sha256(json_text(bound)) == INI_CANONICAL_SHA256
        assert (
            context.render_templates(json_text(bound), json_text(INI_TEMPLATES))
            == INI_CANONICAL_PUT
        )
    finally:
        context.close()


def test_pure_python_bindings_bind_group_subtrees_with_a_value_capture():
    """The Rust parity fix (parsanol-rs#915), Python side: a group whose
    subtree holds a capture named `value` (INI settings) must traverse —
    the leaf test is the full wire-leaf key set, not a `value` key.
    Repro: the pure-Python apply_bindings path bound empty elements and
    failed the artifact's own example tests."""
    artifact = PargArtifact(FIXTURE.read_text(encoding="utf-8"))
    from parsanol import apply_bindings
    bound = apply_bindings(artifact, "main", artifact.parse(INI_INPUT, "main"))
    assert bound == INI_VALUES
    run = artifact.run_tests()
    assert run.total == 4
    assert run.failures == []


def test_artifact_parse_and_bind_binds_in_one_engine_call():
    """The public artifact door (rs#911): parse + bind in one engine
    call — the same bound map the pure-Python layer computes, through
    the engine's own pairing."""
    artifact = PargArtifact(FIXTURE.read_text(encoding="utf-8"))
    if not artifact.bind_available():
        pytest.skip("the loaded libparsanol lacks parse_and_bind")
    bound = artifact.parse_and_bind(INI_INPUT, "main")
    assert bound == INI_VALUES


def test_artifact_canonical_and_writer_doors():
    """The artifact-level canonical gate and reverse writer (rs#915)."""
    artifact = PargArtifact(FIXTURE.read_text(encoding="utf-8"))
    if not artifact.canonical_available():
        pytest.skip("the loaded libparsanol lacks the canonical doors")
    bound = artifact.parse_and_bind(INI_INPUT, "main")
    assert artifact.canonical_json(bound) == INI_CANONICAL_JSON
    assert artifact.canonical_sha256(bound) == INI_CANONICAL_SHA256
    rendered = artifact.render_templates(
        bound, {"sections": "[{name}]\n", "settings": "{key} = {value}\n"}
    )
    assert rendered == INI_CANONICAL_PUT
    again = artifact.parse_and_bind(rendered, "main")
    assert artifact.canonical_sha256(again) == INI_CANONICAL_SHA256
