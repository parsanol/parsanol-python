"""The load leg's import diet: `import parsanol` pulls neither `dataclasses`
(+2.3 MB RSS through `inspect`, 2026-12-03) nor the canonical mirror's
`hashlib` (+2.1 MB through OpenSSL); `TestRun` stays a dataclass, resolved
lazily like the package's `__version__`."""
from __future__ import annotations

import dataclasses
import json
import subprocess
import sys
from pathlib import Path

import pytest

import parsanol
from parsanol import PargArtifact

FIXTURE = Path(__file__).parent / 'fixtures/editions/base.json'
HEAVY = ('dataclasses', 'inspect', 'hashlib')


def imported_after(code: str) -> list[str]:
    """Which of the heavy stdlib modules a fresh interpreter imported
    after running `code`."""
    probe = (
        "import json, sys, parsanol\n"
        f"{code}\n"
        "print(json.dumps(sorted(m for m in %r if m in sys.modules)))\n"
    ) % (HEAVY,)
    done = subprocess.run([sys.executable, '-c', probe], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_import_pulls_neither_dataclasses_nor_openssl():
    assert imported_after('pass') == []


def test_testrun_resolves_lazily_and_stays_a_dataclass():
    run = parsanol.TestRun
    assert dataclasses.is_dataclass(run)
    assert [field.name for field in dataclasses.fields(run)] == ['total', 'failures', 'skipped']
    assert run(total=1, failures=[], skipped=['a']).ok
    assert not run(total=1, failures=['x'], skipped=[]).ok
    assert dataclasses.asdict(run(total=1, failures=[], skipped=[])) == {
        'total': 1, 'failures': [], 'skipped': []}
    assert parsanol.artifact.TestRun is run  # the module it used to live in


def test_run_tests_still_builds_a_testrun():
    run = PargArtifact.from_path(FIXTURE).run_tests()
    assert isinstance(run, parsanol.TestRun)
    assert dataclasses.asdict(run).keys() == {'total', 'failures', 'skipped'}


def test_the_mirror_verifies_once_an_artifact_loads():
    # The deferred `hashlib` inside `checksum_hex`: a tampered envelope
    # still fails the gate at load, with the mirror's message.
    envelope = json.loads(FIXTURE.read_text())
    envelope['tampered'] = 1  # a key the producer did not seal
    with pytest.raises(ValueError, match='checksum mismatch'):
        PargArtifact(json.dumps(envelope))
    assert PargArtifact.from_path(FIXTURE).entry_names()  # the sealed one loads
