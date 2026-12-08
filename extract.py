#!/usr/bin/env python3
"""extract.py — walk the RoE corpus, emit the unique foreign segments to translate.

Locating a text field is the length-prefix criterion only (uint32 LE immediately
before the bytes == byte count); no object structure is parsed (the h3mtxt fork
cannot read RoE at all — 40/40 maps, measured). Segments are keyed by their RAW
BYTES: the charset is a guess, the bytes are the file's own truth, so a key that
came from a mis-decoded string still matches the bytes it came from.
"""
import argparse, collections, os, sys, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, '/home/nick/workspace/h3m-i18n')
import roe_h3m as R
from langjudge_frozen import classify

DEFAULT_MAPS = '/home/nick/.wine32/drive_c/GOG Games/HoMM 3 Complete/Maps'
DEFAULT_MANIFEST = '/home/nick/work/h3m-i18n/roe-2602-manifest.tsv'
HIGH_MIN = 2   # < 2 high bytes -> ASCII, nothing to translate


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--maps', default=DEFAULT_MAPS)
    ap.add_argument('--manifest', default=DEFAULT_MANIFEST)
    ap.add_argument('--out', required=True, help='todo json: {"<hex>": {"text":..., "kind":..., "n":...}}')
    ap.add_argument('--stats', default=None)
    a = ap.parse_args()

    rows = [l.rstrip('\n').split('\t') for l in open(a.manifest, encoding='utf-8')][1:]
    seen = {}
    kinds = collections.Counter()
    maps_read = 0
    missing = []
    seg_total = 0
    for name, *_ in rows:
        fp = os.path.join(a.maps, name)
        if not os.path.exists(fp):
            missing.append(name)
            continue
        payload, _ = R.unwrap(open(fp, 'rb').read())
        maps_read += 1
        for off, ln, seg in R.iter_strings(payload):
            seg_total += 1
            if sum(1 for b in seg if b >= 0x80) < HIGH_MIN:
                continue
            key = bytes(seg).hex()
            if key in seen:
                seen[key]['n'] += 1
                continue
            kind, ratio = classify(seg.decode('latin-1'))
            kinds[kind] += 1
            if kind == 'ASCII':
                continue
            seen[key] = {'text': seg.decode('latin-1'), 'kind': kind,
                         'ratio': round(ratio, 3), 'n': 1}
    json.dump(seen, open(a.out, 'w'), ensure_ascii=False)
    st = {'maps_read': maps_read, 'maps_missing': len(missing), 'missing': missing,
          'segments_total': seg_total, 'unique_foreign': len(seen),
          'chars': sum(len(v['text']) for v in seen.values()),
          'kinds_unique': dict(kinds)}
    if a.stats:
        json.dump(st, open(a.stats, 'w'), ensure_ascii=False, indent=1)
    print(json.dumps(st), file=sys.stderr)


if __name__ == '__main__':
    main()
