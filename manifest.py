#!/usr/bin/env python3
"""manifest.py — authoritative RoE(0x0E) list, named from the DIRECTORY, not a table.

The saved roe-2602-manifest.tsv carries 6 names that do not exist on disk: it was
built from a differently-decoded directory listing, so a name like
'Златосердие.h3m' is the mojibake of a real file. A name that does not resolve is
a map this pipeline would silently skip, so the list is REBUILT here from the same
criterion (payload version byte == 0x0E) over the real directory entries.
"""
import argparse, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import roe_h3m as R

DEFAULT_MAPS = '/home/nick/.wine32/drive_c/GOG Games/HoMM 3 Complete/Maps'
ROE_VERSION = 0x0E


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--maps', default=DEFAULT_MAPS)
    ap.add_argument('--out', required=True)
    a = ap.parse_args()
    names = sorted(n for n in os.listdir(a.maps) if n.lower().endswith('.h3m'))
    rows, bad = [], []
    for n in names:
        try:
            payload, _ = R.unwrap(open(os.path.join(a.maps, n), 'rb').read())
        except Exception as e:
            bad.append((n, str(e)[:60]))
            continue
        if R.version_of(payload) == ROE_VERSION:
            rows.append({'name': n, 'bytes': os.path.getsize(os.path.join(a.maps, n)),
                         'payload': len(payload)})
    json.dump(rows, open(a.out, 'w'), ensure_ascii=False)
    print(json.dumps({'h3m_files': len(names), 'roe': len(rows), 'unreadable': len(bad)}),
          file=sys.stderr)


if __name__ == '__main__':
    main()
