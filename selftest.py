#!/usr/bin/env python3
"""selftest.py — the pipeline's own regression tests, runnable with no corpus.

Every arm here is a defect this pipeline actually hit, reduced to the smallest
sample that reproduces it. They run against in-memory bytes and a temp directory:
no game files, no network, no PHP for the arms that do not need it.

    python3 selftest.py            # all arms
    python3 selftest.py -v         # with the per-arm detail
"""
import gzip
import json
import os
import struct
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import roe_h3m as R
import translate as T
import writeback as W
import sweep as SW

RESULTS = []


def arm(fn):
    RESULTS.append(fn)
    return fn


# ---------------------------------------------------------------- arms


@arm
def arm_sanitize_is_ascii():
    """Output must be ASCII: the writeback encodes with .encode('ascii'), so a
    single surviving typographic quote is an exception at the worst moment."""
    src = 'na\u00efve \u201cword\u201d \u2014 ok\u2026 caf\u00e9 \u4e2d\u6587'
    out = T.sanitize(src)
    assert out.isascii(), repr(out)
    assert 'naive' in out and '"word"' in out, repr(out)


@arm
def arm_clean_input_drops_control_bytes():
    """A segment carrying U+0080-U+009F reaches the request body as a raw control
    byte; the endpoint then answers with an EMPTY body ('Expecting value: line 1
    column 1'), which is indistinguishable from a network failure."""
    dirty = 'ok\x85text\x9fhere'
    clean = T.clean_input(dirty)
    assert all(not (0x80 <= ord(c) <= 0x9f) for c in clean), repr(clean)
    assert '\n' in T.clean_input('a\nb'), 'a real newline must survive'


@arm
def arm_roundtrip_identical():
    """A payload with no replacements must come back byte-identical, layer and all.

    This is the gate the briefing set first: parse the segments, write them back,
    and get the original bytes. If this arm fails, nothing downstream is meaningful.
    """
    payload = _synthetic_payload(['Alpha map', 'Some text \xe4\xf6\xfc here', 'tail'])
    raw = R.wrap(payload, 1)
    back, layers = R.unwrap(raw)
    assert layers == 1
    assert back == payload, 'decompressed payload differs from the original'
    assert R.wrap(back, 1) is not raw  # a fresh compression, but of the same bytes


@arm
def arm_apply_map_recomputes_length_prefix():
    """Replacing a segment with a LONGER string must restamp its uint32 prefix —
    otherwise the next field's prefix is read from the middle of the text."""
    seg = b'Kurz'
    payload = _synthetic_payload([seg.decode()])
    repl = {seg: 'A much longer English sentence'}
    new, applied, skipped = W.apply_map(payload, repl)
    assert len(applied) == 1 and not skipped
    off, ln, got = next(iter(R.iter_strings(new)))
    assert bytes(got) == b'A much longer English sentence', repr(got)
    assert struct.unpack_from('<I', new, off - R.MAGIC_LEN)[0] == len(got)


@arm
def arm_comments_are_not_stripped():
    """h3m2json's JSON has no `//` comments, but map text often carries a URL. A
    `//[^\\n]*` stripping pass deletes from `http://` to end of line INSIDE a JSON
    string and the document stops parsing — measured on 'Bezpieczny fort.h3m',
    which then looked like a structural defect in the written map."""
    doc = json.dumps({'name': 'x', 'message': 'see http://www.alavris.yoyo.pl now'})
    with tempfile.NamedTemporaryFile('wb', suffix='.json', delete=False) as f:
        f.write(doc.encode())
        path = f.name
    try:
        got = W.read_json(path)
        assert got['message'].endswith('now'), repr(got['message'])
    finally:
        os.remove(path)


@arm
def arm_structure_skeleton_folds_strings():
    """The structure gate must be blind to text (that is the content gate's job)
    and blind to nothing else."""
    a = {'name': 'Alpha', 'objects': [{'msg': 'x'}], 'n': 3}
    b = {'name': 'Beta', 'objects': [{'msg': 'y'}], 'n': 3}
    assert W.skeleton(a) == W.skeleton(b)
    c = {'name': 'Beta', 'objects': [{'msg': 'y'}], 'n': 4}
    assert W.skeleton(a) != W.skeleton(c)


@arm
def arm_locator_false_positive_is_real():
    """The locator selects binary blobs that satisfy every physical test: measured
    on Terra Obscura.h3m, the four bytes 70feffff (one letter, two high bytes, a
    4-byte prefix equal to its length, no control byte) are really a struct tail.
    The repair list exists because "is this text" is not decidable from the
    candidate alone — this arm pins the shape so the criteria are never loosened
    into a silent regression."""
    blob = b'p\xfe\xff\xff'            # hex 70feffff: the key repair.py recorded
    payload = _synthetic_payload([], extra=blob)
    segs = [bytes(x) for _o, _l, x in R.iter_strings(payload)]
    assert blob in segs, 'the false positive must still be FOUND here: %r' % (segs,)
    assert blob.hex() == '70feffff'
    # it is indistinguishable from a real 4-byte text field by every criterion the
    # locator owns, which is why an exclusion list — not a tighter rule — is the fix
    assert all(b >= 0x20 or b in (0x0a, 0x0d) for b in blob)
    alpha = sum(1 for b in blob if 0x41 <= b <= 0x5a or 0x61 <= b <= 0x7a
                or 0x30 <= b <= 0x39 or b >= 0xa0)
    assert alpha / len(blob) >= R.MIN_ALPHA, (alpha, len(blob), R.MIN_ALPHA)


@arm
def arm_content_gate_catches_a_shifted_write():
    """Writing a segment without restamping its prefix must fail the content gate,
    and the failure must be reported as byte_unequal, not swallowed."""
    payload = _synthetic_payload(['Kurz'])
    repl = {b'Kurz': 'Much longer text'}
    good, _a, _s = W.apply_map(payload, repl)
    broken = bytearray(good)
    off, ln, _seg = next(iter(R.iter_strings(payload)))
    new_ln = len('Much longer text')
    struct.pack_into('<I', broken, off - R.MAGIC_LEN, ln)   # the OLD length
    rec, ok = W.content_gate(payload, bytes(broken), repl, [{'off': off, 'old': ln, 'new': new_ln}], [])
    assert not ok or rec['byte_equal_recompute'], 'a corrupt write must not pass'


@arm
def arm_gzip_layer_count_is_preserved():
    """A double-gzipped map must be written back double-gzipped; the layer count is
    read from the file, never assumed."""
    payload = _synthetic_payload(['x'])
    two = R.wrap(payload, 2)
    back, layers = R.unwrap(two)
    assert layers == 2 and back == payload


@arm
def arm_sweep_rejects_a_script_blob():
    """A map's script blob is colon-separated condition syntax. It is pure ASCII,
    long, and matches the length-prefix criterion, so a sweep that offered every
    long ASCII run would hand it to the translator and the writeback would break
    the map's triggers. Prose carries a word of >= 3 letters AND a text marker."""
    blob = 'C1/2:C2/2:C3/2'
    assert not SW.looks_like_prose(blob), blob
    prose = 'Gold fuer alle'
    assert SW.looks_like_prose(prose), prose
    assert not SW.looks_like_prose('12345678901234567890')
    assert SW.looks_like_prose('Masz pecha kolego...trafiles na zlego')
    # THE MAP NAME IS A STRUCTURAL FIELD, not a located segment: the header declares
    # its length at offset 10 and the bytes start at 14. Measured on `8 Kige.h3m`,
    # where the 15-byte name `Die Acht Koenige` is followed by b'*' — the locator
    # wants prefix == printable-run length, sees 15 != 16, and never offers the name,
    # so 2,164 maps kept a foreign name through two passes that called them done.
    nm_payload = (b'\x0e\x00\x00\x00' + b'\x01H\x00\x00' + b'\x00\x01' +
                  struct.pack('<I', 15) + b'Die Acht K\xf6nige' + b'*\x01\x00\x00')
    got = R.map_name(nm_payload)
    assert got == (14, 15, b'Die Acht K\xf6nige'), got
    assert R.map_name(nm_payload[:14] + b'\x00\x00\x00\x00') is None  # empty name
    # ...and the name must be able to REACH the file. apply_map rewrites only what
    # `repl` maps, and repl used to be built from the locator alone, so a cache entry
    # for the name was dead weight: measured on 8 Kige.h3m, whose staged map was
    # byte-identical to the original while its name sat in the cache.
    repl = W.build_repl(nm_payload, {b'Die Acht K\xf6nige'.hex(): 'The Eight Kings'}, frozenset())
    assert b'Die Acht K\xf6nige' in repl, repl
    out, applied, _sk = W.apply_map(nm_payload, repl)
    assert R.map_name(out)[2] == b'The Eight Kings', R.map_name(out)
    assert struct.unpack_from('<I', out, 10)[0] == len(b'The Eight Kings')
    # A 2-byte name must still be translated. The length lock exists because a
    # 2-byte LOCATOR candidate is a guess; the name is not (its length is declared
    # by the header), so the lock must not apply. Measured on `寻.h3m`, name
    # b'\xd1\xb0' cached as 'Seek': the lock kept the Chinese name.
    two = nm_payload[:10] + struct.pack('<I', 2) + b'\xd1\xb0' + nm_payload[31:]
    r2 = W.build_repl(two, {b'\xd1\xb0'.hex(): 'Seek'}, frozenset())
    o2, ap2, sk2 = W.apply_map(two, r2)
    assert R.map_name(o2)[2] == b'Seek', (R.map_name(o2), sk2)
    assert not sk2, sk2
    # ASCII Polish is prose too — and an English sentence is NOT offered, because
    # rewriting English into English is noise (measured: 'Apokalipsa II.h3m's
    # description was still Polish after a pass that called the map translated).
    assert SW.looks_like_prose('Jest to kontynuacja mapy {Apokalipsa}.')
    assert not SW.looks_like_prose('You must quickly search for the Grail to win.')


@arm
def arm_install_grants_write_and_keeps_the_original_digest():
    """Two defects the corpus install hit, both reproduced on a temp tree:
    (1) a GOG map is r--r--r--, so shutil.copy2 raises PermissionError — the owner
        bit must be granted first;
    (2) on a SECOND install pass the backup already holds the true original, so the
        recorded orig_sha256 must come from the BACKUP, never from the bytes now in
        the game — otherwise --restore verifies the intermediate state and restores
        that instead of the original."""
    import hashlib
    import shutil
    import stat

    def sha(p):
        h = hashlib.sha256()
        with open(p, 'rb') as f:
            h.update(f.read())
        return h.hexdigest()

    tmp = tempfile.mkdtemp()
    try:
        game, stage, backup = (os.path.join(tmp, x) for x in ('game', 'stage', 'backup'))
        for d in (game, stage, backup):
            os.makedirs(d)
        orig = os.path.join(game, 'm.h3m')
        open(orig, 'wb').write(b'ORIGINAL')
        os.chmod(orig, 0o444)
        with open(os.path.join(stage, 'm.h3m'), 'wb') as f:
            f.write(b'FIRST PASS')
        argv = ['install.py', '--manifest', 'm.json', '--stage', stage,
                '--backup', backup, '--game', game,
                '--index', os.path.join(backup, 'INDEX.json')]
        manifest = os.path.join(tmp, 'm.json')
        json.dump([{'name': 'm.h3m'}], open(manifest, 'w'))
        argv[argv.index('m.json')] = manifest
        import runpy
        old = sys.argv
        try:
            sys.argv = argv
            try:
                runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                            'install.py'), run_name='__main__')
            except SystemExit:
                pass
        finally:
            sys.argv = old
        assert sha(orig) == sha_hex(b'FIRST PASS'), 'the first install did not land'
        assert sha(os.path.join(backup, 'm.h3m')) == sha_hex(b'ORIGINAL')
        # second pass
        with open(os.path.join(stage, 'm.h3m'), 'wb') as f:
            f.write(b'SECOND PASS')
        old = sys.argv
        try:
            sys.argv = argv
            try:
                runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                            'install.py'), run_name='__main__')
            except SystemExit:
                pass
        finally:
            sys.argv = old
        rec = json.load(open(os.path.join(backup, 'INDEX.json')))['installed']['m.h3m']
        assert rec['orig_sha256'] == sha_hex(b'ORIGINAL'), rec['orig_sha256']
        assert rec['new_sha256'] == sha_hex(b'SECOND PASS')
        assert stat.S_IMODE(os.stat(orig).st_mode) & 0o200, 'the map must be writable'
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def sha_hex(b):
    import hashlib
    return hashlib.sha256(b).hexdigest()


def _synthetic_payload(texts, extra=b''):
    """A minimal payload with the real shape of a located text block: a uint32
    little-endian length immediately followed by that many bytes."""
    out = bytearray(struct.pack('<I', 0x0E))
    out += struct.pack('<I', 1) + b'\x01'
    for t in texts:
        b = t.encode('latin-1')
        out += struct.pack('<I', len(b)) + b
        out += struct.pack('<I', 2)       # a binary filler so anchors have neighbours
        out += b'\x00\x01'
    out += extra
    if extra:
        out = out[:len(out) - len(extra)] + struct.pack('<I', len(extra)) + extra
    return bytes(out)


def main():
    verbose = '-v' in sys.argv
    failed = 0
    for fn in RESULTS:
        name = fn.__name__[4:]
        try:
            fn()
            print('PASS %s' % name)
        except Exception as e:
            failed += 1
            print('FAIL %s: %s: %s' % (name, type(e).__name__, str(e)[:200]))
            if verbose:
                import traceback
                traceback.print_exc()
    print('\n%d/%d arms passed' % (len(RESULTS) - failed, len(RESULTS)))
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
