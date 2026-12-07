"""The packed artifact (format v2, engine >= 1.7.0): the same artifact as
bytes -- one digest over the file, a load that decodes only the small
envelope, an entry's grammar decoding at its first parse -- and every
read identical to the JSON load's."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from parsanol import PargArtifact, _ffi
from parsanol.artifact import ParseFailed

def _edition_2_artifacts() -> list[Path]:
    """Every artifact fixture the engine's own JSON load accepts: an
    envelope declaring edition 2 (edition 1 was removed engine-side)."""
    found = []
    for path in sorted((Path(__file__).parent / 'fixtures').rglob('*.json')):
        value = json.loads(path.read_text(encoding='utf-8'))
        if isinstance(value, dict) and 'entries' in value and value.get('edition') in (2, '2', 'v2'):
            found.append(path)
    return found


FIXTURES = _edition_2_artifacts()
assert len(FIXTURES) >= 4, "expected the artifact fixtures beside the test"

pytestmark = pytest.mark.skipif(
    not _ffi.packed_available(),
    reason='the loaded engine predates the packed artifact ABI (parsanol 1.7.0)')


def load_json(path: Path) -> PargArtifact:
    return PargArtifact(path.read_text(encoding='utf-8'))


def assert_same_reads(reference: PargArtifact, packed: PargArtifact) -> None:
    """Every read a consumer makes: the structure, and every embedded
    test case parsed through the artifact."""
    assert packed.is_packed and not reference.is_packed
    assert packed.envelope == reference.envelope
    assert packed.checksum == reference.checksum
    assert packed.semantics_hash == reference.semantics_hash
    assert packed.edition == reference.edition
    assert packed.entry_names() == reference.entry_names()
    assert packed.default_entry == reference.default_entry
    for case in reference.envelope.get('tests', []):
        entry, text = case.get('entry'), case['input']
        if case['kind'] == 'reject':
            with pytest.raises(ParseFailed):
                reference.parse(text, entry)
            with pytest.raises(ParseFailed):
                packed.parse(text, entry)
            # The failure wire is defined for a rejected input only.
            assert packed.parse_wire(text, entry) == reference.parse_wire(text, entry)
            continue
        assert packed.parse(text, entry) == reference.parse(text, entry), (entry, text)


@pytest.mark.parametrize('path', FIXTURES, ids=[str(p.relative_to(Path(__file__).parent / 'fixtures')) for p in FIXTURES])
def test_a_packed_artifact_reads_like_its_json(path: Path):
    reference = load_json(path)
    packed = PargArtifact.from_bytes(PargArtifact.pack(path.read_text(encoding='utf-8')))
    assert_same_reads(reference, packed)
    assert packed.run_tests().failures == reference.run_tests().failures


def test_packing_is_deterministic_and_both_loads_repack_the_same_bytes():
    text = (FIXTURES[0].parent / 'constrain_json.json').read_text(encoding='utf-8')
    bytes_ = PargArtifact.pack(text)
    assert PargArtifact.pack(text) == bytes_
    assert load_json(FIXTURES[0].parent / 'constrain_json.json').to_bytes() == bytes_
    assert PargArtifact.from_bytes(bytes_).to_bytes() == bytes_
    assert bytes_.startswith(_ffi.PACKED_MAGIC)


def test_from_path_loads_whichever_format_the_file_is(tmp_path: Path):
    source = FIXTURES[0].parent / 'constrain_isbn.json'
    text = source.read_text(encoding='utf-8')
    (tmp_path / 'a.json').write_text(text, encoding='utf-8')
    (tmp_path / 'a.pargc').write_bytes(PargArtifact.pack(text))
    reference = load_json(source)
    # the sibling is not older than the JSON: it is what the JSON path loads
    as_json_path = PargArtifact.from_path(tmp_path / 'a.json')
    as_packed = PargArtifact.from_path(tmp_path / 'a.pargc')
    assert as_json_path.is_packed and as_packed.is_packed
    assert_same_reads(reference, as_packed)
    # without the sibling the same path loads the JSON
    (tmp_path / 'a.pargc').unlink()
    assert not PargArtifact.from_path(tmp_path / 'a.json').is_packed


def test_a_tampered_byte_refuses_at_load():
    bytes_ = bytearray(PargArtifact.pack((FIXTURES[0].parent / 'constrain_isbn.json').read_text(encoding='utf-8')))
    bytes_[-1] ^= 0x01
    with pytest.raises(_ffi.ParsanolError):
        PargArtifact.from_bytes(bytes(bytes_))


def test_a_json_load_verifies_through_the_engine_and_matches_the_mirror():
    text = FIXTURES[0].read_text(encoding='utf-8')
    auto = PargArtifact(text)
    mirror = PargArtifact(text, verify='mirror')
    assert auto.envelope == mirror.envelope
    assert auto.small_envelope == mirror.small_envelope
    with pytest.raises(ValueError, match='verify'):
        PargArtifact(text, verify='junk')


def test_a_tampered_json_refuses_under_both_verify_modes():
    text = (FIXTURES[0].parent / 'constrain_isbn.json').read_text(encoding='utf-8')
    damaged = text.replace('sha256:', 'sha256:0', 1)
    with pytest.raises(ValueError, match='checksum'):
        PargArtifact(damaged)
    with pytest.raises(ValueError, match='checksum'):
        PargArtifact(damaged, verify='mirror')


def test_an_edition_1_artifact_loads_when_the_engine_refuses_it():
    """The engine's load refuses edition 1, so `verify='auto'` falls back
    to the mirror -- which is exactly what keeps edition-1 fixtures
    loading in a runtime that has the engine."""
    text = (Path(__file__).parent / 'fixtures' / 'editions' / 'base.json').read_text(encoding='utf-8')
    assert PargArtifact(text, verify='mirror').edition == 1
    assert PargArtifact(text).edition == 1


def test_an_edition_1_artifact_cannot_be_packed():
    """The Python mirror still loads edition 1; the engine's own load --
    which every packing runs first -- does not. The boundary is the
    engine's, and `pack` reports it rather than packing what it cannot
    verify."""
    text = (Path(__file__).parent / 'fixtures' / 'editions' / 'base.json').read_text(encoding='utf-8')
    assert PargArtifact(text).edition == 1
    with pytest.raises(_ffi.ParsanolError, match='edition'):
        PargArtifact.pack(text)


def test_json_text_is_not_a_packed_artifact():
    text = (Path(__file__).parent / 'fixtures' / 'packed' / 'atomic_skip.json').read_text(encoding='utf-8')
    with pytest.raises(ValueError, match='not a packed artifact'):
        PargArtifact.from_bytes(text.encode('utf-8'))
    # (That fixture is edition 1: the engine's load refuses it, so it is
    # not a packable artifact -- `test_an_edition_1_artifact_cannot_be_packed`.)
    # An unverified JSON artifact never packs: the engine runs its JSON
    # load first.
    with pytest.raises(_ffi.ParsanolError):
        PargArtifact.pack(text.replace('sha256:', 'sha256:0', 1))


def test_the_whole_envelope_materializes_once_and_equals_the_json_tree():
    source = FIXTURES[0].parent / 'constrain_json.json'
    reference = load_json(source)
    packed = PargArtifact.from_bytes(PargArtifact.pack(source.read_text(encoding='utf-8')))
    # A load decodes the small envelope alone: the bodies stay in the
    # file's blocks, and nothing has assembled the tree.
    assert 'grammar' not in packed.small_envelope['entries'][packed.default_entry]
    assert packed._whole is None
    # The whole envelope reads exactly like the JSON load's, and assembles
    # once: the same tree and the same text come back from then on.
    assert packed.envelope == reference.envelope
    assert 'grammar' in packed.envelope['entries'][packed.default_entry]
    assert json.loads(packed.envelope_text) == reference.envelope
    assert packed.envelope is packed.envelope
    assert packed.envelope_text is packed.envelope_text
    # The small view stays the small view.
    assert 'grammar' not in packed.small_envelope['entries'][packed.default_entry]
    assert packed.small_envelope is not packed.envelope
    # A JSON load has one envelope, and it is both views.
    assert reference.small_envelope is reference.envelope


def test_a_json_path_prefers_its_packed_sibling_when_it_is_not_older(tmp_path):
    reference = load_json(FIXTURES[0])
    text = reference.envelope_text
    packed = PargArtifact.pack(text)
    json_path = tmp_path / 'demo.artifact.json'
    packed_path = json_path.with_suffix('.pargc')
    json_path.write_text(text, encoding='utf-8')
    packed_path.write_bytes(packed)
    now = time.time()
    os.utime(json_path, (now, now))
    os.utime(packed_path, (now, now))
    assert PargArtifact.from_path(json_path).is_packed
    # a JSON re-baked after the pack outranks the stale sibling
    os.utime(json_path, (now + 60, now + 60))
    assert not PargArtifact.from_path(json_path).is_packed
    # a sibling without the packed magic is ignored
    packed_path.write_text(text, encoding='utf-8')
    os.utime(packed_path, (now, now))
    assert not PargArtifact.from_path(json_path).is_packed


def test_an_unknown_entry_is_refused_before_the_engine():
    packed = PargArtifact.from_bytes(
        PargArtifact.pack((Path(__file__).parent / 'fixtures' / 'packed' / 'atomic_skip.json').read_text(encoding='utf-8')))
    with pytest.raises(KeyError):
        packed.parse('x', 'no-such-entry')


def test_close_releases_the_handles_once_and_names_the_closed_state():
    packed = PargArtifact.from_bytes(
        PargArtifact.pack((Path(__file__).parent / 'fixtures' / 'packed' / 'atomic_skip.json').read_text(encoding='utf-8')))
    case = next(c for c in packed.small_envelope['tests'] if c['kind'] == 'accept')
    packed.parse(case['input'], case['entry'])
    packed.close()
    packed.close()
    # The data stays readable; a further parse names the released handles.
    assert packed.is_packed
    assert packed.entry_names()
    with pytest.raises(_ffi.ParsanolError, match='closed'):
        packed.parse('x', case['entry'])


def test_an_explicit_context_carries_the_packed_abi():
    context = _ffi.NativeContext(None)
    source = Path(__file__).parent / 'fixtures' / 'packed' / 'atomic_skip.json'
    text = source.read_text(encoding='utf-8')
    packed = PargArtifact.from_bytes(PargArtifact.pack(text, native_context=context),
                                      native_context=context)
    assert packed.native_context is context
    assert packed.entry_names() == load_json(source).entry_names()
    packed.close()
    context.close()
