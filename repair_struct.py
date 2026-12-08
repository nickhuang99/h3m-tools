#!/usr/bin/env python3
"""repair_struct.py — find the replacement that changes a map's OBJECT GRAPH.

repair.py answers "the map no longer parses". This answers the other half: the map
still parses, but h3m2json's object graph differs from the original's. Measured on
'Warmongers 2.h3m': the graph reports `/events[2]/players 8 -> 5` and
`/events[2]/resources/gold -5000 -> 2037999992` — one translated segment was in fact
a field of the event struct, and restamping its length prefix moved every byte after
it. That is the locator's false-positive family again, one level further out: the
criteria cannot tell a struct field from a four-letter word.

The method is the same deliberate one: try removing ONE replacement at a time and
re-read the object graph, keeping the exclusions that make it equal. Nothing is
guessed; a map with no single-culprit answer is reported withheld.
"""
import argparse, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import roe_h3m as R
from writeback import apply_map, php_json, skeleton

MAPS = '/home/nick/.wine32/drive_c/GOG Games/HoMM 3 Complete/Maps'


def render(name, work, cache, exclude, jsondir):
    src = os.path.join(MAPS, name)
    dst = os.path.join(work, 'rs-%s' % name)
    raw = open(src, 'rb').read()
    payload, layers = R.unwrap(raw)
    repl = {}
    for _o, _l, seg in R.iter_strings(payload):
        hx = bytes(seg).hex()
        if hx in exclude:
            continue
        if hx in cache:
            repl[bytes(seg)] = cache[hx]
    new, _a, _s = apply_map(payload, repl)
    open(dst, 'wb').write(R.wrap(new, layers))
    return src, dst, repl


def same_graph(src, dst, jsondir, tag):
    o, _e1 = php_json(src, os.path.join(jsondir, 'rs-%s-o.json' % tag))
    n, _e2 = php_json(dst, os.path.join(jsondir, 'rs-%s-n.json' % tag))
    for p in (os.path.join(jsondir, 'rs-%s-o.json' % tag),
              os.path.join(jsondir, 'rs-%s-n.json' % tag)):
        try:
            os.remove(p)
        except OSError:
            pass
    if o is None or n is None:
        return None
    return skeleton(o) == skeleton(n)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--cache', required=True)
    ap.add_argument('--work', required=True)
    ap.add_argument('--exclude', required=True)
    ap.add_argument('--json-dir', default='/tmp/rsjson')
    ap.add_argument('--out', required=True)
    ap.add_argument('files', nargs='+')
    a = ap.parse_args()
    os.makedirs(a.json_dir, exist_ok=True)
    cache = json.load(open(a.cache))
    exclude = set(json.load(open(a.exclude))) if os.path.exists(a.exclude) else set()
    report = {}
    for name in a.files:
        tag = name.replace(' ', '_')
        fixed = False
        for _round in range(30):
            src, dst, repl = render(name, a.work, cache, exclude, a.json_dir)
            ok = same_graph(src, dst, a.json_dir, tag)
            if ok:
                fixed = True
                break
            if ok is None:
                report[name] = {'fixed': False, 'why': 'a side failed to parse'}
                break
            hit = None
            for seg in sorted(repl, key=lambda s: (len(s), bytes(s))):
                trial = set(exclude) | {seg.hex()}
                s2, d2, _r2 = render(name, a.work, cache, trial, a.json_dir)
                if same_graph(s2, d2, a.json_dir, tag) is True:
                    hit = seg
                    break
            if hit is None:
                report[name] = {'fixed': False, 'why': 'no single culprit'}
                break
            exclude.add(hit.hex())
            report.setdefault(name, {'excluded': []})['excluded'].append(hit.hex())
        if fixed:
            report.setdefault(name, {'excluded': []})['fixed'] = True
        print('%s %s' % ('FIXED  ' if report.get(name, {}).get('fixed') else 'UNFIXED', name), flush=True)
    json.dump(sorted(exclude), open(a.exclude, 'w'), indent=0)
    json.dump(report, open(a.out, 'w'), indent=1)
    print(json.dumps({'total_excluded': len(exclude)}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
