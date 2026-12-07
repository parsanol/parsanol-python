# parsanol (Python)

Python runtime for **PARG artifacts** — checksummed `parsanol-tree/v2`
envelopes that Ruby, Rust, WebAssembly, TypeScript, and now Python all
parse identically.

The engine is the real one: this package drives `libparsanol` (the
pure-portable C ABI cdylib, the same binary the Ruby ffi tier ships) via
`ctypes`. No second parser, no reimplementation.

```sh
pip install parsanol
```

Each platform wheel **vendors** the cdylib, and the full conformance
suite runs on every wheel platform at build time (the emulated legs
included):

| platform | tag | proof |
|---|---|---|
| Linux x86_64 (glibc) | manylinux_2_35 | full suite, native runner |
| Linux aarch64 (glibc) | manylinux_2_35 | full suite, native arm runner |
| Linux aarch64 (musl) | musllinux_1_2 | full suite, native arm runner |
| Linux i686 (glibc) | manylinux_2_35 | full suite under qemu |
| Linux armv7l (musl) | musllinux_1_2 | full suite under qemu |
| Linux ppc64le | manylinux_2_35 | full suite under qemu |
| Linux s390x | manylinux_2_35 | big-endian; full suite under qemu |
| Linux riscv64 | manylinux_2_35 | full suite under qemu |
| macOS x86_64 + arm64 | macosx_11_0_universal2 | lipo'd engine; native runners |
| Windows x64 / ARM64 / x86 | win_amd64 / win_arm64 / win32 | full suite, native runner |

There is no sdist — the Rust sources are a submodule of the
repository, not of the archive, so a source install could never load
the engine. Point a locally built library at the runtime with
`PARSANOL_CDYLIB=/path/to/libparsanol`.

```python
from parsanol import PargArtifact

artifact = PargArtifact.from_path("demo.artifact.json")  # verifies sha256
tree = artifact.parse("iso 12345", "identifier")         # shaped tree
run = artifact.run_tests()                               # embedded tests replayed
```

On rejection, `parse` raises `ParseFailed` carrying the engine's failure
wire (`offset`, ranked positions, expected set).

### Packed artifacts (format v2, engine >= 1.7.0)

The JSON artifact is the source of truth. The engine can also carry the
same artifact as bytes: one sha256 over the file, and a load that decodes
only the small envelope -- an entry's grammar decodes at that entry's
first parse. On the largest real artifact (364 KB) the engine's load drops
from 4.44 ms to 0.32 ms; every read is the JSON load's. The gain is larger
in Python, because a JSON load spends nearly all of its time in the Python
canonical verification: on that artifact (process CPU, one development
host) the load drops from 49.7 ms to 0.89 ms, and the load plus a first
parse from 53.0 ms to 6.9 ms.

```python
from parsanol import PargArtifact

# Produce: the engine verifies the JSON artifact with its own JSON load,
# then packs it. Deterministic -- the same artifact, the same bytes.
data = PargArtifact.pack(open("demo.artifact.json").read())

# Load from bytes: the engine verifies the digest over them.
artifact = PargArtifact.from_bytes(data)
assert artifact.is_packed

# Or let the file decide: from_path loads whichever format it is.
artifact = PargArtifact.from_path("demo.artifact.pargc")   # or .json
```

- Only an artifact that passed the engine's JSON verification is ever
  packed, so a packed file's provenance is its JSON's; the canonical
  checksum rides inside (`artifact.checksum`).
- `parse` and `parse_wire` go through the entry's prepared grammar, decoded
  once. `artifact.envelope` is the whole tree, exactly the JSON load's: on a
  packed load it assembles once, on its first read. `artifact.small_envelope`
  is the view a load decodes (no grammar bodies); the accessors -- `entry_names`,
  `checksum`, `edition`, `run_tests`, the bindings -- read that view and never
  assemble the tree. `export`, `generate`, `parse_with_compatibility` and
  `parse_recovering` take the whole artifact.
- `artifact.to_bytes()` answers the bytes a packed load came from; a JSON
  load packs the text it was loaded from (a sealed artifact is verified
  against its exact bytes, so it is the original text that packs).
- `artifact.close()` releases the native handles early (`__del__` does it
  too); the data stays readable, a further parse names the closed state.
- A packed file requires edition 2 -- the engine's own load rule. The
  Python mirror still reads edition-1 JSON artifacts; those cannot pack
  (`PargArtifact.pack` reports the engine's refusal).
- `PargArtifact.from_path("<stem>.json")` prefers the `<stem>.pargc`
  beside it when it exists and is not older than the JSON (equal mtimes
  count -- the bake writes both at once). A stale sibling is skipped: a
  JSON re-baked without packing keeps loading as JSON, and so does a
  sibling that does not open with the packed magic.
- A JSON load verifies through the engine when it is reachable:
  `PargArtifact.pack` is the engine's own JSON load, and it runs in a
  fraction of the pure-Python canonical walk (tens of milliseconds
  become a few). `verify="mirror"` keeps the construction engine-free;
  so does an engine that is absent or refuses the artifact -- the
  mirror walk then verifies (and raises on a genuine mismatch), so a
  load accepts exactly what it accepted before. Edition-1 artifacts,
  which the engine refuses, keep loading through the mirror.
- An older engine (before 1.7.0) keeps every JSON path; `_ffi.packed_available()`
  says whether the loaded library carries the packed ABI.

The format, the C ABI and the measurement:
[parsanol-rs: docs/PACKED-ARTIFACTS.md](https://github.com/parsanol/parsanol-rs/blob/main/docs/PACKED-ARTIFACTS.md).

## Releases

parsanol is one product on **four runtimes**: **rs** (crates.io +
`@parsanol/wasm` + release binaries), **ruby** (rubygems), **python**
(PyPI, this package), and **typescript** (npm, `parsanol` — the
wasm-backed runtime). **Every engine update releases all four
together**; a release that ships some runtimes and not the rest is
incomplete.

## Status and honest boundaries (v0.1)

| Capability | State |
|---|---|
| Artifact load + sha256 verification | **works** — the canonical-form port is byte-exact against the reference compiler (all 39 corpus checksums verify) |
| Native parse (shaped tree, slice wire) | **works** |
| Packed artifacts (format v2): `pack`, `from_bytes`, `from_path` on either format | **works** (engine >= 1.7.0) |
| Failure wire | **works** |
| Embedded tests: accept / reject / capture | **works** — all 155 corpus cases replay with zero failures |
| Embedded tests: example / shape | **works** — the bindings/flattening port landed ([ticket 0003](docs/tickets/0003-bindings-and-flattening.md)) |
| `parse_recovering` | not yet — needs a C-ABI export ([ticket 0002](docs/tickets/0002-recovery-export.md)) |
| Dynamic / runtime-state artifacts | rejected upstream by contract (Ruby-tier) |
| Wheels on PyPI | **published** — platform wheels with the vendored cdylib; a post-publish audit replays the corpus through the wheel installed from PyPI ([ticket 0001](docs/tickets/0001-packaging.md)) |

## Development

```sh
cargo build -p parsanol-ffi --release          # in parsanol-rs
export PARSANOL_CDYLIB=$RS/target/release/libparsanol.dylib
ln -s ../parsanol-rs/corpus corpus             # for the corpus gate
python3 -m pip install -e . pytest
python3 -m pytest tests -q
```

The corpus gate (`tests/test_corpus.py`) pins the size: 155 cases,
zero skips — when it moves, this repo moves with it deliberately.

## Explicit native libraries

`PargArtifact.from_path(path, library_path="/absolute/path/to/library")` uses
an independent native context. It never changes the process environment or
the default runtime, and an invalid explicit path never falls back to another
library. The library loads lazily on the first native operation.

To share one engine between artifacts, create `NativeContext(library_path)`
and pass `native_context=context` to their constructors or `from_path`. Each
context binds its own parse, error, recovery and free functions; every owned
result is freed through the context that created it, including read failures.
`context.engine_version()` identifies that engine. Pass either `library_path`
or `native_context`. Existing constructors and module-level functions keep
their default lookup and singleton behavior.
