# h3mtxt JSON byte-carrier — the patch and how to land it

`h3mtxt-json-byte-carrier.patch` re-applies the `\udcNN` byte-transport carrier to
a `h3mtxt` tree that descends from upstream `bf3d55b` but never received the
carrier commit. The carrier itself lives in the **`h3mtxt` fork** (`959dc6c` /
`1b915cf`, branch `dev-master`, upstream `git@github.com:alexanderbelous/h3mtxt.git`).
That fork is a separate repo — see the top-level README — because it is a ~50 MB
C++ tree with its own upstream; this patch is the pointer that says *which* binary
the tools here expect.

## Apply

Target tree: a checkout of the h3mtxt source at `5d53103` (or any descendant that
has not itself touched the five files below). Paths below are relative to this
repo's root; substitute the actual source-tree path on your machine.

```bash
cd /path/to/h3mtxt-src
git apply --check /path/to/h3m-tools/patches/h3mtxt-json-byte-carrier.patch
git apply         /path/to/h3m-tools/patches/h3mtxt-json-byte-carrier.patch
cmake -S . -B build-carrier -DCMAKE_BUILD_TYPE=Release
cmake --build build-carrier -j 16
```

Five files, and nothing else:

```
src/h3mtxt/JsonCommon/JsonByteString.h                        (new, 190 lines)
src/h3mtxt/JsonCommon/CMakeLists.txt                          (+1)
src/h3mtxt/Medea/JsonWriterImpl.cpp                           (writeString)
src/h3mtxt/H3JsonReader/H3JsonReaderBase/H3JsonReaderBase.cpp  (string read)
src/h3mtxt/h3mtxt.cpp                                         (-h contract paragraph)
```

## Verify

`verify-json-byte-carrier.sh` applies the patch to a COPY of the source tree,
builds it, and measures strict-UTF-8 legality, payload-identical round trip and
the `-h` paragraph — with an unpatched binary as the control:

```bash
./verify-json-byte-carrier.sh \
  --src /path/to/h3mtxt-src \
  --maps /path/to/sample-maps \
  --work /path/to/verify-run \
  --limit 40 \
  --control-binary /path/to/h3mtxt-src/verify/h3mtxt
```

## What the patch deliberately does NOT include

- The fork's `--no-comments` flag and `setCommentsEnabled` plumbing — a separate
  defect (RFC 8259 has no comments, so `json.loads` rejects every h3mtxt document
  with or without legal UTF-8).
- The fork's GCC-13 build commits and `tools/edit_map.py` — the mapgen tree
  already compiles under the host's GCC 12.3, and neither touches the carrier.

## Contract this restores

A byte `0xNN >= 0x80` that cannot take part in a valid UTF-8 sequence is written
as the lone-low-surrogate escape `\udcNN`, and read back as exactly that byte;
control bytes with no short escape become `\u00NN`; everything else is verbatim.
The escape namespace (U+D800..U+DFFF) cannot be produced by legal UTF-8, so the
mapping is injective and a genuinely-UTF-8 document is never rewritten. No code
page is guessed and no byte is ever replaced — an unrepresentable byte is an error
naming its offset and hex value.

## Why the binary must be pinned in every measurement

The carrier changes how illegal bytes surface in h3mtxt's JSON. Two forks from the
same upstream `bf3d55b` behave differently: one carries `\udcNN` escapes (legal
UTF-8, byte identity preserved), the other emits **raw GBK bytes that are not
legal UTF-8**. Counting Chinese in their output with the same decoder gives figures
that differ by orders of magnitude — and two runs that agree can still be wrong if
they share the same decoder. Always record the exact parser binary (md5) alongside
any residual count.
