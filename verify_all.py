#!/usr/bin/env python3
"""verify_all.py — re-verify every staged RoE map against its ORIGINAL corpus file.

Two gates, per map, read from disk (not from writeback's in-memory state):
  STRUCTURE — h3m2json reads the staged file; its normalized skeleton (every string
              folded to '<S>') must equal the original's.
  CONTENT   — recompute the expected payload from the ORIGINAL in memory and require
              the staged bytes to equal it; then require every segment the mapping
              did not touch to be byte-identical at its shifted offset, and every
              touched one to be ASCII.

The originals are the corpus files, which this pipeline never writes: that is why
"original backup" needs no copy.
"""
import argparse, json, os, sys, time
from multiprocessing import Pool
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import roe_h3m as R
from writeback import apply_map, build_repl, content_gate, php_json, skeleton

CACHE, MAPS, STAGE, JSONDIR, MODE, EXCLUDE = None, None, None, None, 'both', frozenset()
FALLBACK = None


def one(name):
    rec = {'file': name}
    src = os.path.join(MAPS, name)
    if not os.path.exists(src) and FALLBACK:
        alt = os.path.join(FALLBACK, name)
        if os.path.exists(alt):
            src = alt
    stg = os.path.join(STAGE, name)
    try:
        if not os.path.exists(stg):
            rec.update(status='MISSING')
            return rec
        orig_raw = open(src, 'rb').read()
        payload, layers = R.unwrap(orig_raw)
        staged_raw = open(stg, 'rb').read()
        staged, slayers = R.unwrap(staged_raw)
        repl = build_repl(payload, CACHE, EXCLUDE)
        if not repl:
            rec.update(status='OK-NOFOREIGN' if staged == payload else 'FAIL-UNTOUCHED-MAP',
                       layers_ok=slayers == layers)
            return rec
        _np, applied, skipped = apply_map(payload, repl)
        cg, cg_ok = content_gate(payload, staged, repl, applied, skipped)
        rec.update(translated=len(applied), content=cg, content_ok=cg_ok,
                   layers_ok=(slayers == layers))
        if MODE == 'content':
            rec['status'] = 'OK' if (cg_ok and slayers == layers) else 'FAIL'
            return rec
        tag = str(abs(hash(name)) % (10 ** 12))
        oj = os.path.join(JSONDIR, 'va-%s-o.json' % tag)
        nj = os.path.join(JSONDIR, 'va-%s-n.json' % tag)
        o, e1 = php_json(src, oj)
        n, e2 = php_json(stg, nj)
        for p in (oj, nj):
            try:
                os.remove(p)
            except OSError:
                pass
        struct_ok = o is not None and n is not None and skeleton(o) == skeleton(n)
        rec.update(structure=struct_ok, structure_err=(e1 or e2))
        if o is None:
            rec['status'] = ('OK-CONTENTONLY' if (cg_ok and slayers == layers) else 'FAIL')
            rec['structure_err'] = e1
            return rec
        rec['status'] = 'OK' if (struct_ok and cg_ok and slayers == layers) else 'FAIL'
    except Exception as e:
        rec.update(status='ERROR', why='%s: %s' % (type(e).__name__, str(e)[:200]))
    return rec


def init(cache, maps, stage, jsondir, mode, exclude=frozenset(), fallback=None):
    global CACHE, MAPS, STAGE, JSONDIR, MODE, EXCLUDE, FALLBACK
    CACHE, MAPS, STAGE, JSONDIR, MODE, EXCLUDE = cache, maps, stage, jsondir, mode, exclude
    FALLBACK = fallback


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--cache', required=True)
    ap.add_argument('--manifest', required=True)
    ap.add_argument('--stage', required=True)
    ap.add_argument('--maps', default='/home/nick/.wine32/drive_c/GOG Games/HoMM 3 Complete/Maps')
    ap.add_argument('--result', required=True)
    ap.add_argument('--json-dir', default='/tmp')
    ap.add_argument('--jobs', type=int, default=24)
    ap.add_argument('--fallback-maps', default=None,
                    help='where the ORIGINAL lives when --maps does not hold it')
    ap.add_argument('--mode', choices=['both', 'content'], default='both')
    ap.add_argument('--exclude', default='')
    a = ap.parse_args()
    cache = json.load(open(a.cache))
    exclude = frozenset(json.load(open(a.exclude))) if a.exclude and os.path.exists(a.exclude) else frozenset()
    names = [m['name'] for m in json.load(open(a.manifest))]
    print('verify maps=%d mode=%s' % (len(names), a.mode), flush=True)
    res, t0 = {}, time.time()
    with Pool(a.jobs, initializer=init,
              initargs=(cache, a.maps, a.stage, a.json_dir, a.mode, exclude,
                        a.fallback_maps)) as pool:
        for i, rec in enumerate(pool.imap_unordered(one, names, chunksize=4), 1):
            res[rec['file']] = rec
            if rec['status'] not in ('OK', 'OK-NOFOREIGN', 'OK-CONTENTONLY'):
                print('!! %s %s %s' % (rec['status'], rec['file'],
                      json.dumps({k: v for k, v in rec.items()
                                  if k in ('why', 'structure_err', 'content')},
                                 ensure_ascii=False)[:300]), flush=True)
            if i % 500 == 0:
                print('progress %d/%d %.0fs' % (i, len(names), time.time() - t0), flush=True)
    json.dump(res, open(a.result, 'w'), ensure_ascii=False)
    from collections import Counter
    c = Counter(r['status'] for r in res.values())
    fails = sum(v for k, v in c.items() if not k.startswith('OK'))
    print('DONE %s FAIL=%d %.0fs' % (dict(c), fails, time.time() - t0), flush=True)
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
