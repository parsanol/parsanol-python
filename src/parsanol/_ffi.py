"""ctypes binding for the parsanol C ABI (libparsanol cdylib).

The C surface is the same pure-portable ABI the Ruby ffi tier drives:
`parsanol_parg_parse` returns the shaped tree as JSON on success (null on
failure), `parsanol_parg_error` returns the failure wire as JSON, and
`parsanol_parg_free` releases both. Nothing here interprets trees — that is
`parsanol.artifact`'s job.
"""

from __future__ import annotations

import ctypes
import threading
import json
import os

_LIB_NAMES = (
    "libparsanol.dylib",
    "libparsanol.so",
    "parsanol.dll",  # cargo emits no lib prefix on windows
    "libparsanol.dll",
)


class ParsanolError(RuntimeError):
    """The engine reported a hard error (registration, loading, ABI)."""

class NativeResourceError(ParsanolError):
    """A structured native rule-recursion guard, never a syntax refusal."""
    def __init__(self, wire: dict):
        self.wire = wire
        self.category = wire["category"]
        self.depth = wire["depth"]
        self.max_depth = wire["max_depth"]
        super().__init__(f"native parser {self.category}: depth {self.depth}, limit {self.max_depth}")



def _candidate_paths(library_path: str | Path | None = None) -> list[str]:
    # Deferred: pathlib (with importlib.util) cost ~3 ms of every cold
    # import, paid only when the library actually loads.
    from pathlib import Path

    if library_path is not None:
        return [str(library_path)]
    candidates: list[str] = []
    env = os.environ.get("PARSANOL_CDYLIB")
    if env:
        candidates.append(env)
    packaged = Path(__file__).resolve().parent / "lib"
    for name in _LIB_NAMES:
        candidates.append(str(packaged / name))
    for name in _LIB_NAMES:
        candidates.append(name)  # system loader search
    return candidates


_lib: ctypes.CDLL | None = None
_version: str | None = None


def _load_library(library_path: str | Path | None = None) -> tuple[ctypes.CDLL, str]:

    """Load and bind one library without changing the default context."""

    errors: list[str] = []
    lib: ctypes.CDLL | None = None
    for candidate in _candidate_paths(library_path):
        try:
            lib = ctypes.CDLL(candidate)
            break
        except OSError as error:  # noqa: PERF203 - small fixed list
            errors.append(f"{candidate}: {error}")
    if lib is None:
        raise ParsanolError(
            "libparsanol not found (build it with `cargo build -p parsanol-ffi "
            "--release` and point PARSANOL_CDYLIB at the dylib, or install a "
            "wheel that vendors it). Tried:\n  " + "\n  ".join(errors)
        )

    lib.parsanol_parg_parse.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    lib.parsanol_parg_parse.restype = ctypes.c_void_p
    lib.parsanol_parg_error.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    lib.parsanol_parg_error.restype = ctypes.c_void_p
    lib.parsanol_parg_free.argtypes = [ctypes.c_void_p]
    lib.parsanol_parg_free.restype = None
    # parsanol >= 0.18.19: the recovery export. Optional so an older cdylib
    # still loads; parse_recovering reports availability instead.
    if hasattr(lib, "parsanol_parg_parse_recovering"):
        lib.parsanol_parg_parse_recovering.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
        ]
        lib.parsanol_parg_parse_recovering.restype = ctypes.c_void_p
    # parsanol >= 1.5.45: the prepared-grammar ABI (decode and analyze a
    # grammar once, parse many inputs through the handle). Optional so an
    # older cdylib still loads; those keep the per-call grammar-wire path.
    if hasattr(lib, "parsanol_parg_grammar_prepare"):
        lib.parsanol_parg_grammar_prepare.argtypes = [ctypes.c_char_p]
        lib.parsanol_parg_grammar_prepare.restype = ctypes.c_void_p
        lib.parsanol_parg_parse_prepared.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        lib.parsanol_parg_parse_prepared.restype = ctypes.c_void_p
        lib.parsanol_parg_error_prepared.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        lib.parsanol_parg_error_prepared.restype = ctypes.c_void_p
        lib.parsanol_parg_grammar_free.argtypes = [ctypes.c_void_p]
        lib.parsanol_parg_grammar_free.restype = None
    # parsanol >= 1.7.0: the packed artifact (format v2) -- load a
    # verified artifact from bytes, prepare its entries into the handles
    # above, read its envelope, and pack a verified JSON artifact.
    # Optional so an older cdylib still loads; `packed_available()`
    # reports it instead.
    if hasattr(lib, "parsanol_parg_artifact_load"):
        lib.parsanol_parg_artifact_load.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
        lib.parsanol_parg_artifact_load.restype = ctypes.c_void_p
        lib.parsanol_parg_artifact_free.argtypes = [ctypes.c_void_p]
        lib.parsanol_parg_artifact_free.restype = None
        lib.parsanol_parg_artifact_prepare.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        lib.parsanol_parg_artifact_prepare.restype = ctypes.c_void_p
        lib.parsanol_parg_artifact_small_envelope_json.argtypes = [ctypes.c_void_p]
        lib.parsanol_parg_artifact_small_envelope_json.restype = ctypes.c_void_p
        lib.parsanol_parg_artifact_envelope_json.argtypes = [ctypes.c_void_p]
        lib.parsanol_parg_artifact_envelope_json.restype = ctypes.c_void_p
        lib.parsanol_parg_pack.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_size_t)]
        lib.parsanol_parg_pack.restype = ctypes.c_void_p
        lib.parsanol_parg_pack_free.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        lib.parsanol_parg_pack_free.restype = None
    # STATIC string — must never be freed (restype c_char_p copies it).
    lib.parsanol_version.argtypes = []
    lib.parsanol_version.restype = ctypes.c_char_p
    lib.parsanol_c_last_error.argtypes = []
    # STATIC string — must never be freed.
    lib.parsanol_c_last_error.restype = ctypes.c_char_p

    version = (lib.parsanol_version() or b"").decode("utf-8", errors="replace")
    return lib, version


class NativeContext:
    """An independent, lazily loaded C ABI library and its owned results.

    An explicit path is exclusive: failure never falls back to environment,
    packaged or system libraries. Sharing this object shares one native engine
    across artifacts without changing the module's default engine.
    """
    def __init__(self, library_path: str | Path | None = None):
        self.library_path = library_path
        self._lib: ctypes.CDLL | None = None
        self._version: str | None = None
        self._grammar_handles: dict[str, int] = {}
        self._handle_lock = threading.Lock()

    def load(self) -> ctypes.CDLL:
        if self._lib is None:
            self._lib, self._version = _load_library(self.library_path)
        return self._lib

    def engine_version(self) -> str:
        self.load()
        assert self._version is not None
        return self._version

    def grammar_handle(self, grammar_json: str) -> int | None:
        """The engine's decoded-and-analyzed form of one grammar wire.

        Prepared once per grammar and reused by every later parse, so the
        engine stops decoding the same grammar on each call. None when
        this library predates the ABI or refuses the text; callers then
        take the grammar-wire path.
        """
        lib = self.load()
        if not hasattr(lib, "parsanol_parg_grammar_prepare"):
            return None
        handle = self._grammar_handles.get(grammar_json)
        if handle is not None:
            return handle
        with self._handle_lock:
            handle = self._grammar_handles.get(grammar_json)
            if handle is None:
                pointer = lib.parsanol_parg_grammar_prepare(grammar_json.encode("utf-8"))
                if not pointer:
                    return None
                handle = int(pointer)
                self._grammar_handles[grammar_json] = handle
        return handle

    def close(self) -> None:
        """Release the prepared grammars. Safe to call more than once."""
        with self._handle_lock:
            handles, self._grammar_handles = self._grammar_handles, {}
        if handles and self._lib is not None:
            for handle in handles.values():
                self._lib.parsanol_parg_grammar_free(ctypes.c_void_p(handle))

    def __del__(self):
        try:
            self.close()
        except Exception:  # interpreter shutdown may have torn the library down
            pass

    def parse_shaped(self, grammar_json: str, input_text: str):
        return parse_shaped(grammar_json, input_text, context=self)

    def parse_with_compatibility(self, envelope_json, entry, input_text, compatibility):
        return parse_with_compatibility(envelope_json, entry, input_text, compatibility, context=self)

    def failure_wire(self, grammar_json: str, input_text: str) -> dict:
        return failure_wire(grammar_json, input_text, context=self)

    def recovery_available(self) -> bool:
        return recovery_available(context=self)

    def parse_recovering(self, envelope_json: str, entry: str | None, input_text: str) -> dict:
        return parse_recovering(envelope_json, entry, input_text, context=self)

    def export_grammar(self, artifact_json: str, target: str, recovery: bool = False) -> str:
        return export_grammar(artifact_json, target, recovery, context=self)

    def generate_grammar(self, artifact_json: str, variant: str, model_json: str) -> str:
        return generate_grammar(artifact_json, variant, model_json, context=self)

    # -- the packed artifact (format v2, parsanol >= 1.7.0) ---------------

    def packed_available(self) -> bool:
        return packed_available(context=self)

    def load_packed(self, data: bytes) -> int:
        return load_packed(data, context=self)

    def packed_artifact_free(self, handle: int) -> None:
        packed_artifact_free(handle, context=self)

    def packed_entry_handle(self, artifact: int, entry: str) -> int:
        return packed_entry_handle(artifact, entry, context=self)

    def packed_entry_free(self, handle: int) -> None:
        packed_entry_free(handle, context=self)

    def packed_envelope_json(self, artifact: int, *, whole: bool = False) -> str:
        return packed_envelope_json(artifact, whole=whole, context=self)

    def pack_artifact(self, envelope_text: str) -> bytes:
        return pack_artifact(envelope_text, context=self)

    def parse_shaped_prepared(self, handle: int, input_text: str):
        return parse_shaped_prepared(handle, input_text, context=self)

    def failure_wire_prepared(self, handle: int, input_text: str) -> dict:
        return failure_wire_prepared(handle, input_text, context=self)

    def mask_available(self) -> bool:
        return mask_available(context=self)

    def mask_open(self, artifact_json: str, entry: str | None = None,
                  vocab: list[tuple[int, str]] | None = None) -> int:
        return mask_open(artifact_json, entry, vocab, context=self)

    def mask_step(self, handle: int, prefix: str) -> bytes:
        return mask_step(handle, prefix, context=self)

    def mask_free(self, handle: int) -> None:
        mask_free(handle, context=self)

    def parse_and_bind(self, envelope_json: str, entry: str | None, input_text: str) -> dict:
        return parse_and_bind(envelope_json, entry, input_text, context=self)

    # -- the canonical gate and the reverse writer (>= 1.8.1) -----------

    def canonical_available(self) -> bool:
        return canonical_available(context=self)

    def canonical_json(self, value_json: str) -> str:
        return canonical_json(value_json, context=self)

    def canonical_sha256(self, value_json: str) -> str:
        return canonical_sha256(value_json, context=self)

    def render_templates(self, values_json: str, templates_json: str) -> str:
        return render_templates(values_json, templates_json, context=self)


def load() -> ctypes.CDLL:
    """Load the default engine once, preserving existing lookup behavior."""
    global _lib, _version
    if _lib is None:
        _lib, _version = _load_library()
    return _lib


def engine_version() -> str:
    """The parsanol crate version compiled into the loaded cdylib."""
    load()
    assert _version is not None
    return _version


def _last_error(*, context: NativeContext | None = None) -> str:
    lib = context.load() if context is not None else load()
    pointer = lib.parsanol_c_last_error()
    if not pointer:
        return ""
    return pointer.decode("utf-8", errors="replace")


def _take_owned(pointer: int | None, *, context: NativeContext | None = None):
    """Read and free an owned result through the same library that created it."""
    lib = context.load() if context is not None else load()
    if not pointer:
        raise ParsanolError(_last_error(context=context) or "null result with no error text")
    try:
        return ctypes.string_at(pointer).decode("utf-8", errors="replace")
    finally:
        lib.parsanol_parg_free(ctypes.c_void_p(pointer))


_grammar_handles: dict[str, int] = {}
_grammar_lock = threading.Lock()


def _prepared_grammar(grammar_json: str, lib: ctypes.CDLL, *,
                      context: NativeContext | None) -> int | None:
    """The handle for one grammar wire, prepared on first use.

    None on a library without the prepared-grammar ABI or when the engine
    refuses the text: the caller then takes the grammar-wire path.
    """
    if context is not None:
        return context.grammar_handle(grammar_json)
    handle = _grammar_handles.get(grammar_json)
    if handle is not None:
        return handle
    with _grammar_lock:
        handle = _grammar_handles.get(grammar_json)
        if handle is None:
            if not hasattr(lib, "parsanol_parg_grammar_prepare"):
                return None
            pointer = lib.parsanol_parg_grammar_prepare(grammar_json.encode("utf-8"))
            if not pointer:
                return None
            handle = int(pointer)
            _grammar_handles[grammar_json] = handle
    return handle


def parse_shaped(grammar_json: str, input_text: str, *, context: NativeContext | None = None) -> dict | list | str | None:
    """Shaped (parsanol-shape) tree as Python objects; None on rejection."""
    lib = context.load() if context is not None else load()
    handle = _prepared_grammar(grammar_json, lib, context=context)
    if handle is not None:
        return parse_shaped_prepared(handle, input_text, context=context)
    pointer = lib.parsanol_parg_parse(grammar_json.encode("utf-8"), input_text.encode("utf-8"))
    if not pointer:
        return None
    return json.loads(_take_owned(pointer, context=context))


def parse_with_compatibility(envelope_json: str, entry: str, input_text: str,
                             compatibility: str, *, context: NativeContext | None = None) -> dict:
    """Explicit strict/Parslet parsing; requires the additive native policy ABI.

    Unknown policies and unsupported engines fail rather than silently falling
    back to a different parsing or diagnostic contract.
    """
    if compatibility not in ("strict", "parslet"):
        raise ValueError("compatibility must be 'strict' or 'parslet'")
    for label, value in (("artifact", envelope_json), ("entry", entry), ("input", input_text)):
        if not isinstance(value, str):
            raise TypeError(f"{label} must be a str")
        if "\x00" in value:
            raise ValueError(f"{label} must not contain NUL")
    lib = context.load() if context is not None else load()
    if not hasattr(lib, "parsanol_parg_parse_with_compatibility"):
        raise ParsanolError("native engine does not expose explicit parsing compatibility")
    parse = lib.parsanol_parg_parse_with_compatibility
    parse.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32]
    parse.restype = ctypes.c_void_p
    pointer = parse(envelope_json.encode("utf-8"), entry.encode("utf-8"),
                    input_text.encode("utf-8"), int(compatibility == "parslet"))
    result = json.loads(_take_owned(pointer, context=context))
    if not isinstance(result, dict) or not isinstance(result.get("ok"), bool):
        raise ParsanolError("invalid native compatibility result envelope")
    return result


def failure_wire(grammar_json: str, input_text: str, *, context: NativeContext | None = None) -> dict:
    """The failure wire (offset, expected, ...) for a rejected input."""
    lib = context.load() if context is not None else load()
    handle = _prepared_grammar(grammar_json, lib, context=context)
    if handle is not None:
        return failure_wire_prepared(handle, input_text, context=context)
    pointer = lib.parsanol_parg_error(grammar_json.encode("utf-8"), input_text.encode("utf-8"))
    if not pointer:
        raise ParsanolError(_last_error(context=context) or "failure wire unavailable")
    result = json.loads(_take_owned(pointer, context=context))
    return result if isinstance(result, dict) else {}


def parse_shaped_prepared(handle: int, input_text: str, *, context: NativeContext | None = None):
    """`parse_shaped` through a prepared-grammar handle the CALLER owns
    (`packed_entry_handle`, or `parsanol_parg_grammar_prepare`): the
    tree as Python objects, None on rejection."""
    lib = context.load() if context is not None else load()
    pointer = lib.parsanol_parg_parse_prepared(ctypes.c_void_p(handle), input_text.encode("utf-8"))
    if not pointer:
        return None
    return json.loads(_take_owned(pointer, context=context))


def failure_wire_prepared(handle: int, input_text: str, *, context: NativeContext | None = None) -> dict:
    """The failure wire (offset, expected, ...) through a prepared-grammar
    handle the caller owns."""
    lib = context.load() if context is not None else load()
    pointer = lib.parsanol_parg_error_prepared(ctypes.c_void_p(handle), input_text.encode("utf-8"))
    if not pointer:
        raise ParsanolError(_last_error(context=context) or "failure wire unavailable")
    result = json.loads(_take_owned(pointer, context=context))
    return result if isinstance(result, dict) else {}


def parse_and_bind(envelope_json: str, entry: str | None, input_text: str, *,
                   context: NativeContext | None = None) -> dict:
    """Parse `input_text` against a checksum-verified artifact envelope and
    apply the entry's bindings in one engine call: the bound attribute map.
    Raises ParsanolError on a rejected input or an artifact/entry error,
    carrying the engine's own diagnosis."""
    lib = context.load() if context is not None else load()
    if not hasattr(lib, "parsanol_parg_parse_and_bind"):
        raise ParsanolError(
            "the loaded libparsanol lacks parsanol_parg_parse_and_bind"
        )
    parse = lib.parsanol_parg_parse_and_bind
    parse.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p]
    parse.restype = ctypes.c_void_p
    pointer = parse(
        envelope_json.encode("utf-8"),
        (entry.encode("utf-8") if entry is not None else None),
        input_text.encode("utf-8"),
    )
    if not pointer:
        raise ParsanolError(_last_error(context=context) or "parse and bind unavailable")
    result = json.loads(_take_owned(pointer, context=context))
    return result if isinstance(result, dict) else {}


# The packed artifact (format v2): the file opens with these bytes.
PACKED_MAGIC = b"PARGBIN1"


def packed_available(*, context: NativeContext | None = None) -> bool:
    """Whether the loaded cdylib carries the packed-artifact ABI (>= 1.7.0)."""
    return hasattr(context.load() if context is not None else load(), "parsanol_parg_artifact_load")


def _require_packed(lib: ctypes.CDLL) -> None:
    if not hasattr(lib, "parsanol_parg_artifact_load"):
        raise ParsanolError(
            "native engine does not carry the packed-artifact ABI (parsanol >= 1.7.0)"
        )


def load_packed(data: bytes, *, context: NativeContext | None = None) -> int:
    """Load a packed artifact: the engine verifies one sha256 over the
    bytes and the envelope checks, and decodes only the small envelope.
    Returns the owned artifact handle -- `packed_artifact_free` releases
    it. Raises ParsanolError on a refused file (the digest, the format,
    the envelope checks)."""
    lib = context.load() if context is not None else load()
    _require_packed(lib)
    buffer = bytes(data)
    pointer = lib.parsanol_parg_artifact_load(buffer, len(buffer))
    if not pointer:
        raise ParsanolError(
            _last_error(context=context) or "packed artifact refused with no error text"
        )
    return int(pointer)


def packed_artifact_free(handle: int, *, context: NativeContext | None = None) -> None:
    """Release an artifact handle from `load_packed`, exactly once."""
    lib = context.load() if context is not None else load()
    lib.parsanol_parg_artifact_free(ctypes.c_void_p(handle))


def packed_entry_handle(artifact: int, entry: str, *, context: NativeContext | None = None) -> int:
    """An entry of a loaded packed artifact as a prepared-grammar handle;
    the entry's grammar decodes here, once. `packed_entry_free` releases it."""
    lib = context.load() if context is not None else load()
    pointer = lib.parsanol_parg_artifact_prepare(ctypes.c_void_p(artifact), entry.encode("utf-8"))
    if not pointer:
        raise ParsanolError(
            _last_error(context=context) or f"packed entry {entry!r} refused with no error text"
        )
    return int(pointer)


def packed_entry_free(handle: int, *, context: NativeContext | None = None) -> None:
    """Release a handle from `packed_entry_handle`, exactly once."""
    lib = context.load() if context is not None else load()
    lib.parsanol_parg_grammar_free(ctypes.c_void_p(handle))


def packed_envelope_json(artifact: int, *, whole: bool = False,
                         context: NativeContext | None = None) -> str:
    """The loaded packed artifact's envelope as JSON text: without the
    entry grammar bodies (`whole=False`), or the whole tree -- on a
    packed artifact every body decodes for it."""
    lib = context.load() if context is not None else load()
    read = (lib.parsanol_parg_artifact_envelope_json if whole
            else lib.parsanol_parg_artifact_small_envelope_json)
    return _take_owned(read(ctypes.c_void_p(artifact)), context=context)


def pack_artifact(envelope_text: str, *, context: NativeContext | None = None) -> bytes:
    """Verify a JSON artifact with the engine's own JSON load, then pack
    it (format v2). Deterministic: the same artifact packs to the same
    bytes. Raises ParsanolError when the JSON artifact does not verify."""
    lib = context.load() if context is not None else load()
    _require_packed(lib)
    length = ctypes.c_size_t(0)
    pointer = lib.parsanol_parg_pack(envelope_text.encode("utf-8"), ctypes.byref(length))
    if not pointer:
        raise ParsanolError(
            _last_error(context=context) or "packing refused with no error text"
        )
    try:
        return ctypes.string_at(pointer, length.value)
    finally:
        lib.parsanol_parg_pack_free(ctypes.c_void_p(pointer), length.value)


def recovery_available(*, context: NativeContext | None = None) -> bool:
    """Whether the loaded cdylib exports the recovery ABI (>= 0.18.19)."""
    return hasattr(context.load() if context is not None else load(), "parsanol_parg_parse_recovering")


def parse_recovering(
    envelope_json: str, entry: str | None, input_text: str, *, context: NativeContext | None = None
) -> dict:
    """The recovery envelope for an artifact envelope (checksum verified
    engine-side). Requires a cdylib with the recovery export."""
    lib = context.load() if context is not None else load()
    if not hasattr(lib, "parsanol_parg_parse_recovering"):
        raise ParsanolError(
            "the loaded libparsanol lacks parsanol_parg_parse_recovering "
            "(requires parsanol >= 0.18.19)"
        )
    pointer = lib.parsanol_parg_parse_recovering(
        envelope_json.encode("utf-8"),
        (entry.encode("utf-8") if entry is not None else None),
        input_text.encode("utf-8"),
    )
    if not pointer:
        raise ParsanolError(_last_error(context=context) or "recovery envelope unavailable")
    result = json.loads(_take_owned(pointer, context=context))
    return result if isinstance(result, dict) else {}


def export_available(*, context: NativeContext | None = None) -> bool:
    """Whether the loaded cdylib exports the constrained-decoder export
    ABI (requires parsanol >= 0.20.16, the Rust-authoritative export)."""
    lib = context.load() if context is not None else load()
    return hasattr(lib, "parsanol_parg_export")


def export_grammar(artifact_json: str, target: str, recovery: bool = False,
                   *, context: NativeContext | None = None) -> str:
    """Lower a checksum-verified artifact to a constrained-decoder
    grammar form: target "xgrammar" (EBNF `name ::= body`) or
    "llguidance" (Lark `name: body`, `start:` prologue); `recovery`
    lowers each declared resync pattern as an escape alternative at the
    repetition spine. Rust is the authoritative lowering — the Python
    runtime inherits it through this C-ABI surface instead of a
    per-language port. An unsupported construct or a recursive grammar
    raises ParsanolError naming the construct.
    """
    lib = context.load() if context is not None else load()
    if not hasattr(lib, "parsanol_parg_export"):
        raise ParsanolError(
            "the loaded libparsanol lacks parsanol_parg_export "
            "(requires parsanol >= 0.20.16)"
        )
    export = lib.parsanol_parg_export
    export.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    export.restype = ctypes.c_void_p
    pointer = export(
        artifact_json.encode("utf-8"),
        target.encode("utf-8"),
        1 if recovery else 0,
    )
    if not pointer:
        raise ParsanolError(_last_error(context=context) or "export unavailable")
    return _take_owned(pointer, context=context)


def generate_available(*, context: NativeContext | None = None) -> bool:
    """Whether the loaded cdylib exports the generation ABI (requires
    parsanol >= 0.20.19, the graduated generation path)."""
    lib = context.load() if context is not None else load()
    return hasattr(lib, "parsanol_parg_generate")


def generate_grammar(artifact_json: str, variant: str, model_json: str,
                     *, context: NativeContext | None = None) -> str:
    """Emit a render variant against a bound attribute map (rs#459
    slice 2 — the graduated generation path). `model_json` is the bound
    map as JSON text (what parse produces). Rust is the authoritative
    lowering — the Python runtime inherits it through this C-ABI
    surface instead of a per-language renderer.
    """
    lib = context.load() if context is not None else load()
    if not hasattr(lib, "parsanol_parg_generate"):
        raise ParsanolError(
            "the loaded libparsanol lacks parsanol_parg_generate "
            "(requires parsanol >= 0.20.19)"
        )
    generate = lib.parsanol_parg_generate
    generate.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p]
    generate.restype = ctypes.c_void_p
    pointer = generate(
        artifact_json.encode("utf-8"),
        variant.encode("utf-8"),
        model_json.encode("utf-8"),
    )
    if not pointer:
        raise ParsanolError(_last_error(context=context) or "generate unavailable")
    return _take_owned(pointer, context=context)


def mask_available(*, context: NativeContext | None = None) -> bool:
    """Whether the loaded cdylib exports the constrained-decoding mask
    ABI (rs#530: parsanol_mask_open/step/free)."""
    lib = context.load() if context is not None else load()
    return hasattr(lib, "parsanol_mask_open")


def mask_open(artifact_json: str, entry: str | None = None,
              vocab: list[tuple[int, str]] | None = None,
              *, context: NativeContext | None = None) -> int:
    """Open a constrained-decoding mask handle over a checksum-verified
    artifact entry and a tokenizer vocabulary (rs#530). `entry` may be
    None for the artifact's default entry; `vocab` is a list of
    (token id, decoded text) pairs and may be None to derive the
    vocabulary from the artifact's terminals (ids 1..n). Returns an
    opaque handle (free with mask_free); raises ParsanolError naming the
    failure (bad checksum, unknown entry, bad vocabulary).
    """
    lib = context.load() if context is not None else load()
    if not hasattr(lib, "parsanol_mask_open"):
        raise ParsanolError(
            "the loaded libparsanol lacks parsanol_mask_open (rs#530 mask ABI)"
        )
    if vocab is not None:
        if not vocab:
            raise ValueError("vocab must be a non-empty list of (id, text) pairs")
        seen: set[int] = set()
        for token_id, _text in vocab:
            if not isinstance(token_id, int) or isinstance(token_id, bool):
                raise TypeError("vocab ids must be ints")
            if token_id in seen:
                raise ValueError(f"duplicate token id {token_id} in vocab")
            seen.add(token_id)
        vocab_wire = json.dumps(
            [{"id": token_id, "text": text} for token_id, text in vocab],
            ensure_ascii=False,
        ).encode("utf-8")
    else:
        vocab_wire = None
    open_fn = lib.parsanol_mask_open
    open_fn.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p]
    open_fn.restype = ctypes.c_void_p
    handle = open_fn(
        artifact_json.encode("utf-8"),
        (entry.encode("utf-8") if entry is not None else None),
        vocab_wire,
    )
    if not handle:
        raise ParsanolError(_last_error(context=context) or "mask handle unavailable")
    return handle


def mask_step(handle: int, prefix: str, *, context: NativeContext | None = None) -> bytes:
    """The next-step token bitmask at `prefix` (the consumed text so
    far), in the llguidance wire format: bit i of word i/32 (packed
    little-endian u32 words) = token i allowed. The bytes legitimately
    contain interior NULs — this returns the exact wire length, never
    stopping at a NUL. The buffer is freed engine-side before returning.
    """
    lib = context.load() if context is not None else load()
    if not hasattr(lib, "parsanol_mask_step"):
        raise ParsanolError(
            "the loaded libparsanol lacks parsanol_mask_step (rs#530 mask ABI)"
        )
    step = lib.parsanol_mask_step
    step.argtypes = [
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.c_size_t,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_size_t),
    ]
    step.restype = ctypes.c_int
    data = prefix.encode("utf-8")
    out = ctypes.c_void_p()
    out_len = ctypes.c_size_t()
    rc = step(ctypes.c_void_p(handle), data, len(data),
              ctypes.byref(out), ctypes.byref(out_len))
    if rc != 0:
        raise ParsanolError(_last_error(context=context)
                            or f"mask step failed (rc={rc})")
    try:
        return ctypes.string_at(out, out_len.value)
    finally:
        lib.parsanol_parg_free(ctypes.c_void_p(out.value))


def mask_free(handle: int, *, context: NativeContext | None = None) -> None:
    """Release a mask handle from mask_open. A freed handle must never
    be stepped again."""
    lib = context.load() if context is not None else load()
    if not hasattr(lib, "parsanol_mask_free"):
        raise ParsanolError(
            "the loaded libparsanol lacks parsanol_mask_free (rs#530 mask ABI)"
        )
    free = lib.parsanol_mask_free
    free.argtypes = [ctypes.c_void_p]
    free.restype = None
    free(ctypes.c_void_p(handle))


# The canonical gate and the reverse writer (engine >= 1.8.1): RFC 8785 and
# the emission templates are the engine's, so no runtime ports either. A
# value map crosses as JSON text in both directions.


def canonical_available(*, context: NativeContext | None = None) -> bool:
    """Whether the loaded cdylib exports the canonical-gate and
    reverse-writer ABI (requires parsanol >= 1.8.1)."""
    lib = context.load() if context is not None else load()
    return hasattr(lib, "parsanol_parg_canonical_json")


def canonical_json(value_json: str, *, context: NativeContext | None = None) -> str:
    """The RFC 8785 (JCS) canonical JSON of one value tree, JSON text in
    and canonical text out. NOT the artifact checksum's canonicalization
    (`parsanol.canonical`): this one sorts keys by UTF-16 code unit and
    spells floats the ECMAScript way. Raises ParsanolError when the text is
    not one JSON value."""
    lib = context.load() if context is not None else load()
    if not hasattr(lib, "parsanol_parg_canonical_json"):
        raise ParsanolError(
            "the loaded libparsanol lacks parsanol_parg_canonical_json "
            "(requires parsanol >= 1.8.1)"
        )
    canonical = lib.parsanol_parg_canonical_json
    canonical.argtypes = [ctypes.c_char_p]
    canonical.restype = ctypes.c_void_p
    pointer = canonical(value_json.encode("utf-8"))
    if not pointer:
        raise ParsanolError(
            _last_error(context=context) or "canonical JSON unavailable"
        )
    return _take_owned(pointer, context=context)


def canonical_sha256(value_json: str, *, context: NativeContext | None = None) -> str:
    """The lowercase hex sha256 of `canonical_json`: the canonical gate a
    runtime checks its own value map against."""
    lib = context.load() if context is not None else load()
    if not hasattr(lib, "parsanol_parg_canonical_sha256"):
        raise ParsanolError(
            "the loaded libparsanol lacks parsanol_parg_canonical_sha256 "
            "(requires parsanol >= 1.8.1)"
        )
    digest = lib.parsanol_parg_canonical_sha256
    digest.argtypes = [ctypes.c_char_p]
    digest.restype = ctypes.c_void_p
    pointer = digest(value_json.encode("utf-8"))
    if not pointer:
        raise ParsanolError(
            _last_error(context=context) or "canonical digest unavailable"
        )
    return _take_owned(pointer, context=context)


def render_templates(values_json: str, templates_json: str, *,
                     context: NativeContext | None = None) -> str:
    """Render a value map through the emission templates keyed by its
    attributes (both as JSON text), in the map's own order. Raises
    ParsanolError when a value has no template or a template names a field
    the captures do not carry: the writer never drops a value silently."""
    lib = context.load() if context is not None else load()
    if not hasattr(lib, "parsanol_parg_render_templates"):
        raise ParsanolError(
            "the loaded libparsanol lacks parsanol_parg_render_templates "
            "(requires parsanol >= 1.8.1)"
        )
    render = lib.parsanol_parg_render_templates
    render.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    render.restype = ctypes.c_void_p
    pointer = render(values_json.encode("utf-8"), templates_json.encode("utf-8"))
    if not pointer:
        raise ParsanolError(
            _last_error(context=context) or "render unavailable"
        )
    return _take_owned(pointer, context=context)
