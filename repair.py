#!/usr/bin/env python3
"""repair.py — find the false-positive segments that break a map's structure.

The locator's criterion is physical (a uint32 length prefix equal to the byte run
that follows, an alpha ratio, and a text anchor nearby), so it CAN select a binary
blob: measured on Terra Obscura.h3m, the four bytes b'p\\xfe\\xff\\xff\\xff' pass
every test — 4-byte prefix, two high bytes, one ASCII letter, no control byte — and
it is really the tail of a structure field. Translating it to a longer string adds
a byte to the middle of the object graph and the map stops parsing.

So "which candidates are text" is not decidable from the candidate alone. This tool
does not guess: it REMOVES one candidate at a time from a failing map's replacement
set and re-reads the map, keeping the exclusions that make it parse. The exclusions
are written to a shared file the writeback then honours, so the map ships with every
genuine text replacement applied and the false positive untouched.
"""
import argparse, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import roe_h3m as R
from writeback import apply_map, php_json, skeleton


def read_structure(src, dst, jsondir, tag):
    o, e1 = php_json(src, os.path.join(jsondir, 'rp-%s-o.json' % tag))
    n, e2 = php_json(dst, os.path.join(jsondir, 'rp-%s-n.json' % tag))
    for p in (os.path.join(jsondir, 'rp-%s-o.json' % tag),
              os.path.join(jsondir, 'rp-%s-n.json' % tag)):
        try:
            os.remove(p)
        except OSError:
            pass
    return (o is not None and n is not None and skeleton(o) == skeleton(n)), (e1 or e2)


def try_map(name, maps, work, cache, exclude, jsondir):
    src = os.path.join(maps, name)
    dst = os.path.join(work, 'repair-%s' % name)
    raw = open(src, 'rb').read()
    payload, layers = R.unwrap(raw)
    repl = {}
    for _o, _l, seg in R.iter_strings(payload):
        hx = bytes(seg).hex()
        if hx in cache and hx not in exclude:
            repl[bytes(seg)] = cache[hx]
    new_payload, applied, skipped = apply_map(payload, repl)
    open(dst, 'wb').write(R.wrap(new_payload, layers))
    ok, err = read_structure(src, dst, jsondir, name.replace(' ', '_'))
    return ok, err, payload, layers, repl


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--cache', required=True)
    ap.add_argument('--maps', default='/home/nick/.wine32/drive_c/GOG Games/HoMM 3 Complete/Maps')
    ap.add_argument('--work', required=True)
    ap.add_argument('--exclude', required=True, help='json list of segment hex keys, ACCUMULATED')
    ap.add_argument('--json-dir', default='/tmp')
    ap.add_argument('files', nargs='+')
    a = ap.parse_args()
    cache = json.load(open(a.cache))
    exclude = set(json.load(open(a.exclude))) if os.path.exists(a.exclude) else set()
    t0_keys = sorted(exclude)
    report = {}
    for name in a.files:
        found = []
        for _round in range(24):
            ok, err, payload, layers, repl = try_map(name, a.maps, a.work, cache, exclude, a.json_dir)
            if ok:
                break
            # the shortest mapped segments are the likeliest false positives (a real
            # text field is rarely 4 bytes), so they are sacrificed first
            cand = sorted(repl, key=lambda s: (len(s), bytes(s)))
            hit = None
            for seg in cand:
                if seg.hex() in exclude:
                    continue
                trial = set(exclude) | {seg.hex()}
                ok2, _e2, _p, _l, _r = try_map(name, a.maps, a.work, cache, trial, a.json_dir)
                if ok2:
                    hit = seg
                    break
            if hit is None:
                # no single exclusion fixes it: drop every short candidate at once
                shorts = [s for s in cand if len(s) <= 8 and s.hex() not in exclude]
                if not shorts:
                    report[name] = {'fixed': False, 'err': (err or '')[-160:]}
                    break
                for s in shorts:
                    exclude.add(s.hex())
                    found.append(s.hex())
                continue
            exclude.add(hit.hex())
            found.append(hit.hex())
        else:
            report[name] = {'fixed': False, 'err': 'rounds exhausted'}
            continue
        if name not in report:
            report[name] = {'fixed': True, 'excluded': found}
        print('%s %s' % ('FIXED' if report[name].get('fixed') else 'UNFIXED', name), flush=True)
    json.dump(sorted(exclude), open(a.exclude, 'w'), indent=0)
    json.dump(report, open(a.exclude + '.report.json', 'w'), indent=1)
    print(json.dumps({'newly_excluded': sorted(exclude - set(t0_keys)), 'total': len(exclude)}), flush=True)
    return 0 if all(v.get('fixed') or 'err' not in v for v in report.values()) else 1


if __name__ == '__main__':
    sys.exit(main())
