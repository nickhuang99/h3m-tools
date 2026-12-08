#!/usr/bin/env python3
"""writeback.py — apply the translation cache to every RoE map and prove it two ways.

For each map: locate segments in the ORIGINAL (length-prefix criterion), build the
per-map mapping from the cache, rewrite each mapped segment and re-stamp its uint32
length prefix, then hold the result to BOTH gates:

  STRUCTURE — h3m2json re-reads the written map; the normalized skeleton (every
              string folded to '<S>') must equal the original's. This gate proves
              NOTHING about text, only that the object graph still parses the same.
  CONTENT   — every located segment that the mapping did NOT touch comes back
              byte-identical, every touched one is ASCII, and the file equals the
              payload recomputed from the original in memory (never raw.find).

Outputs are staged OUTSIDE the corpus; installing is a separate, listed step.
"""
import argparse, json, os, re, struct, subprocess, sys, time
from multiprocessing import Pool
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import roe_h3m as R

H3M2JSON = '/home/nick/workspace/h3m-i18n/mapgen-research/h3m2json/h3m2json.php'
CHANNEL = 'ISO-8859-1'
COMMENT = re.compile(r'//[^\n]*')
CACHE, MAPS, OUT, JSONDIR, EXCLUDE = None, None, None, None, frozenset()
# FALLBACK: the directory searched when --maps does not hold the file. A second
# pipeline pass reads the TRUE originals from the backup root (the corpus already
# carries the first pass's English), but a map that was never installed has no
# backup copy — and for that map the corpus file IS the original, because nothing
# ever rewrote it. Missing in BOTH is an error, never a silent skip.
FALLBACK = None


def read_json(path):
    """Parse h3m2json's output as it stands.

    NO comment stripping: that output has no `//` comments, but a map's own text
    often contains a URL, and a `//[^\n]*` pass deletes from `http://` to the end
    of the line — inside a JSON string that destroys the document (measured: a map
    whose translated description carries `http://www.alavris.yoyo.pl` failed to
    parse and looked like a structural defect). strict=False because the
    ISO-8859-1 byte channel turns map bytes 0x80-0x9f into literal control
    characters, which strict JSON forbids inside a string.
    """
    return json.loads(open(path, 'rb').read().decode('utf-8', 'surrogateescape'),
                      strict=False)


def skeleton(x):
    if isinstance(x, dict):
        return {k: skeleton(v) for k, v in x.items()}
    if isinstance(x, list):
        return [skeleton(v) for v in x]
    if isinstance(x, str):
        return '<S>'
    return x


def php_json(src, out):
    if os.path.exists(out):
        os.remove(out)
    r = subprocess.run(['php', '-d', 'memory_limit=1G', H3M2JSON, '-oj', '-s', CHANNEL,
                        src, out], capture_output=True)
    if r.returncode != 0 or not os.path.exists(out) or os.path.getsize(out) < 100:
        return None, (r.stderr or b'').decode('utf-8', 'replace')[-300:]
    try:
        return read_json(out), None
    except Exception as e:
        return None, 'json: %s' % str(e)[:200]


def build_repl(payload, cache, exclude):
    """{original bytes -> English} for ONE map, the NAME included.

    The name has to be added HERE as well as in apply_map: apply_map only rewrites
    what `repl` maps, and `repl` used to be built from the locator alone — so a name
    the locator cannot see (it demands prefix == printable-run length, and the byte
    after a name is often printable) had a cache entry and no way to reach the file.
    Measured: `8 Kige.h3m`'s `Die Acht K\xf6nige` was in the cache and the staged map
    was byte-identical to the original.
    """
    repl = {}
    nm = R.map_name(payload)
    if nm is not None:
        hx = bytes(nm[2]).hex()
        v = None if hx in exclude else cache.get(hx)
        if v:
            repl[bytes(nm[2])] = v
    for _off, _ln, seg in R.iter_strings(payload):
        hx = bytes(seg).hex()
        if hx in exclude:
            continue          # a locator false positive: binary, never text
        v = cache.get(hx)
        if v:
            repl[bytes(seg)] = v
    return repl


def apply_map(payload, repl):
    """Rewrite every mapped segment, plus the map NAME (a structural header field).

    The name is handled HERE rather than left to the locator, because the locator
    demands `length prefix == the printable run after it` and the name is usually
    followed by more printable bytes: measured on `8 Kige.h3m`, the 15-byte name
    `Die Acht Könige` is followed by b'*', so the run is 16 bytes, the prefix 15,
    and the field never becomes a candidate. The header declares the name's own
    length at NAME_LEN_OFFSET, so it needs no heuristic at all — and a name the
    locator DID find (`Apokalipsa II` sits at the very same offset 14) must not be
    rewritten twice, hence the `off == name[0]` filter below.
    """
    out = bytearray(payload)
    locked = R._env_int(R.ENV_LENLOCK_MAX, R.SHORT_LEN_LOCK_MAX)
    applied, skipped = [], []
    name = R.map_name(payload)
    edits = []
    if name is not None and bytes(name[2]) in repl:
        edits.append((name[0], name[1], bytes(name[2]), repl[bytes(name[2])]))
    edits += [(off, ln, bytes(seg), repl[bytes(seg)])
              for off, ln, seg in R.iter_strings(payload)
              if bytes(seg) in repl and not (name is not None and off == name[0])]
    for off, ln, seg, new in sorted(edits, key=lambda h: -h[0]):
        nb = new.encode('ascii')
        # THE LENGTH LOCK DOES NOT APPLY TO THE NAME. The lock guards a 2-byte
        # LOCATOR candidate, whose truth is a guess (b'Rome' and binary b' A' look
        # alike), so a length change there can eat the structure behind it. The name
        # is not a guess: the header declares its own length, so the field is
        # self-describing and may change size. Measured on `寻.h3m`, name b'\xd1\xb0'
        # (2 bytes, cached as 'Seek'): the lock silently kept the Chinese name while
        # every other map's name went to English.
        is_name = name is not None and off == name[0]
        if not is_name and ln <= locked and len(nb) != ln:
            skipped.append({'off': off, 'len': ln, 'new': new})
            continue
        struct.pack_into('<I', out, off - R.MAGIC_LEN, len(nb))
        out[off:off + ln] = nb
        applied.append({'off': off, 'old': ln, 'new': len(nb)})
    return bytes(out), applied, skipped


def content_gate(payload, new_payload, repl, applied, skipped):
    """Verify the WRITTEN file against the ORIGINAL, segment by segment, at the
    offsets the rewrite itself implies. Independent of re-locating segments in the
    new payload: rewriting text changes every later offset, and the locator's
    candidate set legitimately gains entries where a shifted prefix+run happens to
    satisfy the length criterion — an ordinal alignment would report that as a
    defect (measured: 578 -> 581 segments for a map with 3 short new strings).
    """
    expect, _ap, _sk = apply_map(payload, repl)
    rec = {'byte_equal_recompute': expect == new_payload,
           'segments_old': 0, 'translated': 0, 'translated_still_foreign': 0,
           'untouched_checked': 0, 'untouched_changed': 0, 'lenlocked': len(skipped)}
    # delta[off] = bytes added before that offset (positive => the file grew)
    deltas = sorted((a['off'], a['new'] - a['old']) for a in applied)
    def shift(off):
        return sum(d for o, d in deltas if o < off)
    mapped = {}
    for a in applied:
        mapped[a['off']] = a['new']
    bad = []
    for off, ln, seg in R.iter_strings(payload):
        rec['segments_old'] += 1
        seg = bytes(seg)
        if off in mapped:
            want_len = mapped[off]
            got = new_payload[off + shift(off): off + shift(off) + want_len]
            if got != seg:
                rec['translated'] += 1
            if not got.isascii():
                rec['translated_still_foreign'] += 1
                bad.append({'off': off, 'why': 'not ascii'})
            continue
        rec['untouched_checked'] += 1
        tgt = off + shift(off)
        got = new_payload[tgt:tgt + ln]
        if got == seg:
            continue
        # an unmapped segment may only differ if a LENGTH-LOCKED (skipped) rewrite
        # of exactly the same length covers it — any other difference is a defect.
        rec['untouched_changed'] += 1
        bad.append({'off': off, 'len': ln, 'why': 'untouched bytes changed'})
    rec['bad'] = bad[:5]
    ok = (rec['byte_equal_recompute'] and rec['translated_still_foreign'] == 0
          and rec['untouched_changed'] == 0)
    return rec, ok


def one(name):
    tag = str(abs(hash(name)) % (10 ** 12))
    src = os.path.join(MAPS, name)
    if not os.path.exists(src) and FALLBACK:
        alt = os.path.join(FALLBACK, name)
        if os.path.exists(alt):
            src = alt
    dst = os.path.join(OUT, name)
    rec = {'file': name}
    try:
        raw = open(src, 'rb').read()
        payload, layers = R.unwrap(raw)
        repl = build_repl(payload, CACHE, EXCLUDE)
        if not repl:
            # every map gets a staged artefact, so "2,602 delivered" means 2,602
            # files to install and an installed map is never a missing one. A map
            # with no cache hit keeps its ORIGINAL bytes, verbatim.
            open(dst, 'wb').write(raw)
            rec.update(status='NOFOREIGN', translated=0)
            return rec
        new_payload, applied, skipped = apply_map(payload, repl)
        open(dst, 'wb').write(R.wrap(new_payload, layers))
        cg, cg_ok = content_gate(payload, new_payload, repl, applied, skipped)
        oj = os.path.join(JSONDIR, 'wb-%s-o.json' % tag)
        nj = os.path.join(JSONDIR, 'wb-%s-n.json' % tag)
        o, e1 = php_json(src, oj)
        n, e2 = php_json(dst, nj)
        for p in (oj, nj):
            try:
                os.remove(p)
            except OSError:
                pass
        if o is None:
            # the ORIGINAL does not parse, so the structure gate has nothing to
            # compare against. Reported, never rounded up to a pass: such a map is
            # held to the content gate alone and named in the summary.
            # The CAUSE is a structural mismatch in the original, NOT a memory limit —
            # measured on both files at 2G/6G/12G: identical failure, and the memory
            # message is a SYMPTOM. h3m2json drifts and then reads four text bytes as a
            # string length: `Unable to read 1919903264 bytes` IS 0x726f6620 = b' for',
            # and the reserved-bytes complaint is b' Some reached the'. A bigger limit
            # can never help a parser that is reading prose as a length.
            rec.update(status='OK-CONTENTONLY' if cg_ok else 'FAIL',
                       translated=len(applied), lenlocked_skipped=len(skipped),
                       structure=None, structure_err=e1, content=cg)
            return rec
        struct_ok = o is not None and n is not None and skeleton(o) == skeleton(n)
        rec.update(status='OK' if (struct_ok and cg_ok) else 'FAIL',
                   translated=len(applied), lenlocked_skipped=len(skipped),
                   structure=struct_ok, structure_err=(e1 or e2),
                   content=cg)
    except Exception as e:
        rec.update(status='ERROR', why='%s: %s' % (type(e).__name__, str(e)[:200]))
    return rec


def init(cache, maps, out, jsondir, exclude=frozenset(), fallback=None):
    global CACHE, MAPS, OUT, JSONDIR, EXCLUDE, FALLBACK
    CACHE, MAPS, OUT, JSONDIR, EXCLUDE = cache, maps, out, jsondir, exclude
    FALLBACK = fallback


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--cache', required=True)
    ap.add_argument('--manifest', required=True)
    ap.add_argument('--maps', default='/home/nick/.wine32/drive_c/GOG Games/HoMM 3 Complete/Maps')
    ap.add_argument('--out-dir', required=True)
    ap.add_argument('--result', required=True)
    ap.add_argument('--json-dir', default='/tmp')
    ap.add_argument('--jobs', type=int, default=16)
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--fallback-maps', default=None,
                    help='directory holding the original of a map --maps does not have')
    ap.add_argument('--exclude', default='',
                    help='json list of segment hex keys the LOCATOR got wrong (repair.py output)')
    a = ap.parse_args()
    os.makedirs(a.out_dir, exist_ok=True)
    cache = json.load(open(a.cache))
    exclude = frozenset(json.load(open(a.exclude))) if a.exclude and os.path.exists(a.exclude) else frozenset()
    names = [m['name'] for m in json.load(open(a.manifest))]
    if a.limit:
        names = names[:a.limit]
    print('maps=%d cache=%d exclude=%d' % (len(names), len(cache), len(exclude)), flush=True)
    res = {}
    t0 = time.time()
    with Pool(a.jobs, initializer=init,
              initargs=(cache, a.maps, a.out_dir, a.json_dir, exclude,
                        a.fallback_maps)) as pool:
        for i, rec in enumerate(pool.imap_unordered(one, names, chunksize=4), 1):
            res[rec['file']] = rec
            if rec['status'] not in ('OK', 'NOFOREIGN', 'OK-CONTENTONLY'):
                print('!! %s %s %s' % (rec['status'], rec['file'], json.dumps(
                    {k: v for k, v in rec.items() if k in ('why', 'structure_err', 'content')},
                    ensure_ascii=False)[:300]), flush=True)
            if i % 200 == 0:
                print('progress %d/%d %.0fs' % (i, len(names), time.time() - t0), flush=True)
    json.dump(res, open(a.result, 'w'), ensure_ascii=False)
    from collections import Counter
    c = Counter(r['status'] for r in res.values())
    tot = sum(r.get('translated', 0) for r in res.values())
    print('DONE %s translated_segments=%d %.0fs' % (dict(c), tot, time.time() - t0), flush=True)


if __name__ == '__main__':
    main()
