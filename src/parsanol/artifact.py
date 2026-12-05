"""PargArtifact: checksum-verified artifact load and native parsing."""

from __future__ import annotations

import json

from . import _ffi
from .bindings import Bindings, canonical
from .canonical import normalize_edition, verify_checksum


def __getattr__(name: str):
    # `TestRun` lives in its own module: importing it here would import
    # `dataclasses` (and through it `inspect`) on every package import —
    # +2.3 MB RSS on the load leg, for a class only `run_tests` builds.
    # Resolves lazily (PEP 562), like the package's `__version__`.
    if name == "TestRun":
        from .test_run import TestRun
        return TestRun
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def apply_bindings(artifact: "PargArtifact", entry: str, shape) -> dict:
    """Apply an entry's bindings to a shaped tree (the `example` layer)."""
    return Bindings(artifact.envelope, entry).apply(shape)


class ParseFailed(Exception):
    """The input was rejected; `wire` carries the failure wire."""

    def __init__(self, wire: dict):
        self.wire = wire
        offset = wire.get("offset")
        expected = wire.get("expected") or []
        what = ", ".join(expected[:4]) if expected else "no further input"
        super().__init__(f"Failed to match at offset {offset}: expected {what}")


class PargArtifact:
    """A loaded parsanol-tree/v2 artifact.

    Load verifies the sha256 checksum over the canonicalized envelope and
    fails loudly on mismatch — never silently mis-parses. The check is the
    Python mirror (`canonical.verify_checksum`): construction loads no
    engine (the library loads at the first parse).
    """

    def __init__(self, envelope_text: str, *, library_path: str | Path | None = None,
                 native_context: _ffi.NativeContext | None = None):
        self.envelope_text = envelope_text
        envelope = json.loads(envelope_text)
        verify_checksum(envelope)
        level = normalize_edition(envelope.get("edition"))
        if level is None:
            raise ValueError(
                "artifact declares an edition this runtime does not know: "
                f"{envelope.get('edition')!r}"
            )
        self.edition_level = level
        self.envelope = envelope
        # The per-entry grammar wire, serialized on first use. The
        # envelope is read-only from here on: a caller that edits it
        # constructs a new artifact.
        self._grammar_wire: dict[str, str] = {}
        entries = envelope.get("entries") or {}
        default = envelope.get("default_entry")
        if default is None and entries:
            default = sorted(entries)[0]
        self.default_entry: str | None = default
        if library_path is not None and native_context is not None:
            raise ValueError("pass library_path or native_context, not both")
        if native_context is not None and not isinstance(native_context, _ffi.NativeContext):
            raise TypeError("native_context must be a NativeContext")
        self.native_context = (native_context if native_context is not None else
                               _ffi.NativeContext(library_path) if library_path is not None else None)
        self._native = self.native_context if self.native_context is not None else _ffi

    @classmethod
    def from_path(cls, path: str | Path, *, library_path: str | Path | None = None,
                  native_context: _ffi.NativeContext | None = None) -> "PargArtifact":
        from pathlib import Path

        return cls(Path(path).read_text(encoding="utf-8"), library_path=library_path,
                   native_context=native_context)

    # -- structure ---------------------------------------------------------

    @property
    def checksum(self) -> str | None:
        return self.envelope.get("checksum")

    @property
    def semantics_hash(self) -> str | None:
        """The semantics hash (ruby#377): stable across re-bakes by a
        newer compiler when the grammar is unchanged. None on artifacts
        baked before the field existed."""
        return self.envelope.get("semantics_hash")

    @property
    def edition(self) -> int:
        """The normalized edition level (1 = legacy shapes, 2 = named
        trees). Legacy spellings — "v1" / "v2" / "classic" / "1" / "2"
        — and an absent field normalize here; unknown values are
        rejected at load."""
        return self.edition_level

    def entry_names(self) -> list[str]:
        return sorted(self.envelope.get("entries") or {})

    def _entry(self, entry: str | None) -> tuple[str, dict]:
        entries = self.envelope.get("entries") or {}
        name = entry or self.default_entry
        if name is None or name not in entries:
            raise KeyError(f"unknown entry {name!r}")
        return name, entries[name]

    def _grammar_json(self, entry: str | None) -> str:
        """The entry's portable grammar wire, serialized once per entry.

        Every parse used to re-serialize it: on a 76 KB grammar that
        `json.dumps` was the whole call (14 ms of a 14 ms parse, with
        the FFI crossing at 1.2 us). The wire is only a transport
        encoding, so the cached text is the same string every time.
        """
        name, resolved = self._entry(entry)
        cached = self._grammar_wire.get(name)
        if cached is not None:
            return cached
        grammar = resolved.get("grammar")
        if grammar is None:
            raise KeyError(f"entry {entry!r} has no portable grammar")
        wire = json.dumps(grammar, separators=(",", ":"), sort_keys=True)
        self._grammar_wire[name] = wire
        return wire

    # -- parsing -----------------------------------------------------------

    def parse(self, input_text: str, entry: str | None = None):
        """Shaped tree (Python objects) or raises ParseFailed."""
        grammar_json = self._grammar_json(entry)
        shaped = self._native.parse_shaped(grammar_json, input_text)
        if shaped is None:
            raise ParseFailed(self._native.failure_wire(grammar_json, input_text))
        return shaped

    def parse_with_compatibility(self, input_text: str, entry: str | None = None, *,
                                 compatibility: str):
        """Explicit strict/Parslet shape; existing parse() remains strict.

        Parslet mode selects legacy memo ordering and causal rejected-subtree
        diagnostics, without fabricating recovery captures.
        """
        resolved, _ = self._entry(entry)
        result = self._native.parse_with_compatibility(
            self.envelope_text, resolved, input_text, compatibility)
        if not result["ok"]:
            if result["error"].get("category") in ("recursion_limit", "call_depth_limit"):
                raise _ffi.NativeResourceError(result["error"])
            raise ParseFailed(result["error"])
        return result["shape"]

    def parse_wire(self, input_text: str, entry: str | None = None) -> dict:
        """The failure wire for a rejected input (no exception)."""
        return self._native.failure_wire(self._grammar_json(entry), input_text)

    def recovery_supported(self) -> bool:
        """Whether the loaded engine exports the recovery ABI."""
        return self._native.recovery_available()

    def parse_recovering(self, input_text: str, entry: str | None = None) -> dict:
        """Best-effort recovery (never raises): `{ok: true, shape}` on
        success; `{ok: false, partial, error, resyncs, captures,
        consumed_upto}` on failure — the same envelope every other runtime
        returns, declared resync spans included. The envelope is
        checksum-verified engine-side. Requires parsanol >= 0.18.19."""
        self._entry(entry)  # entry validation before the FFI call
        return self._native.parse_recovering(self.envelope_text, entry, input_text)

    # -- constrained-decoding export ------------------------------------------

    def export(self, target: str, recovery: bool = False) -> str:
        """Lower the artifact to a constrained-decoder grammar form.

        target: "xgrammar" (EBNF `name ::= body`) or "llguidance"
        (Lark `name: body`, `start:` prologue); recovery lowers each
        declared resync pattern as an escape alternative at the
        repetition spine. Rust is the authoritative lowering — the
        Python runtime inherits it through the C ABI; an unsupported
        construct or a recursive grammar raises ParsanolError naming
        the construct. Requires parsanol >= 0.20.16 (check
        export_available()).
        """
        return _ffi.export_grammar(self.envelope_text, target, recovery)

    # -- generation (rs#459 slice 2) -----------------------------------------

    def generate(self, variant: str, bound: dict) -> str:
        """Emit a render variant against a bound attribute map — the
        graduated generation path ("parse in reverse"). `bound` is the
        flat string-keyed map (what apply_bindings produces; fields
        whose values are not String/Number/Bool emit nothing, matching
        every engine's interpreter). Rust is the authoritative
        lowering — the Python runtime inherits it through the C ABI.
        Requires parsanol >= 0.20.19 (check generate_available()).
        """
        return _ffi.generate_grammar(self.envelope_text, variant, json.dumps(bound))

    # -- embedded tests ------------------------------------------------------

    def run_tests(self, entry: str | None = None) -> TestRun:
        """Replay the artifact's embedded tests through the native engine.

        Phases: accept / reject / capture (grammar layer) / example
        (bindings layer) / shape (whole-tree layer) — the same five the
        Ruby and Rust runners evaluate.
        """
        from .test_run import TestRun

        name, _resolved = self._entry(entry)
        failures: list[str] = []
        skipped: list[str] = []
        total = 0
        for test in self.envelope.get("tests") or []:
            test_entry = test.get("entry") or name
            if test_entry != name:
                continue
            total += 1
            kind = test.get("kind")
            text = test.get("input") or ""
            label = f"{kind} {text!r}"
            if kind not in ("accept", "reject", "capture", "example", "shape"):
                skipped.append(f"{label}: {kind} not in the Python scope")
                continue
            try:
                tree = self.parse(text, name)
            except ParseFailed:
                if kind != "reject":
                    failures.append(f"{label}: expected a match, engine rejected")
                continue
            if kind == "reject":
                failures.append(f"{label}: expected rejection, engine matched")
                continue

            reduced = reduce_slices(tree)
            if kind == "capture":
                problems = _check_capture(reduced, test.get("expect") or {})
                failures.extend(f"{label}: {problem}" for problem in problems)
            elif kind == "example":
                problems = _check_example(self, name, reduced, test.get("expect") or {})
                failures.extend(f"{label}: {problem}" for problem in problems)
            elif kind == "shape":
                if canonical(reduced) != canonical(test.get("expect")):
                    failures.append(
                        f"{label}: shape mismatch: expected {test.get('expect')!r}, "
                        f"got {reduced!r}"
                    )
        return TestRun(total=total, failures=failures, skipped=skipped)


def _check_example(artifact: "PargArtifact", entry: str, reduced, expect: dict) -> list[str]:
    if not isinstance(expect, dict):
        return [f"example expectations must be an object, got {expect!r}"]
    try:
        bound = apply_bindings(artifact, entry, reduced)
    except Exception as error:  # bindings errors are test failures
        return [f"bindings failed: {error}"]
    problems: list[str] = []
    for key, want in expect.items():
        got = bound.get(key)
        if canonical(got) != canonical(want):
            problems.append(f"bound {key!r}: expected {want!r}, got {got!r}")
    return problems


_SLICE_KEYS = {"offset", "length", "line", "column", "value"}


def reduce_slices(tree):
    """Reduce slice wire objects ({offset, length, line, column, value}) to
    their text — the comparison form the capture-test semantics expect.
    Other dicts pass through untouched."""
    if isinstance(tree, dict):
        if set(tree) == _SLICE_KEYS:
            return tree["value"]
        return {key: reduce_slices(value) for key, value in tree.items()}
    if isinstance(tree, list):
        return [reduce_slices(item) for item in tree]
    return tree


def _check_capture(tree, expect: dict) -> list[str]:
    """Corpus capture semantics: collect named captures from anywhere in
    the flattened tree (first value wins) and compare presence + value."""
    problems: list[str] = []
    captures: dict = {}

    def walk(value) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                captures.setdefault(key, item)
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(tree)
    for key, want in expect.items():
        if key not in captures:
            problems.append(f"capture {key!r} missing from tree")
        elif captures[key] != want:
            problems.append(f"capture {key!r}: expected {want!r}, got {captures[key]!r}")
    return problems
