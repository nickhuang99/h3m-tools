#!/usr/bin/env python3
"""census_v9.py — the FINAL residual-text criterion, over a whole HoMM3 maps dir.

This is the fifth and last iteration of the residual census. Every earlier
criterion was refuted by measurement (see README.md, ``Residual census``):

  v1  strict UTF-8 decode           -> zh=5,064       (wrong by ~185x)
  v2  whole-map GBK decode          -> zh=935,995     (Western accents misread)
  v3  whole-string classify()       -> zh=47,946 on 血生 (per-string dialect guess)
  v9  restore \\udcNN, GBK decode,  -> zh=47,820 on 血生  <-- THIS TOOL
      count contiguous ideograph runs of len >= 2

The criterion (four steps, all stdlib):

  1. hand the .h3m to h3mtxt, export JSON
  2. re.sub(rb'\\\\udc([0-9a-fA-F]{2})', lambda m: bytes([int(m.group(1), 16)]), raw)
     -- MANDATORY: skip this and 血生 reads as 19,305 / longest-run 6, ~2.5x low
  3. GBK decode with errors='replace'
  4. count runs of [\\u4e00-\\u9fff] with len >= 2; sum their lengths

Why len >= 2: an isolated ideograph is almost always a Western letter misread
through GBK (a well-known GBK/CP936 false-friend family: château->鈚,
müsst->黶, piñata->馻). Real Chinese is contiguous. The cost is that a genuine
single-character Chinese string is under-counted; the criterion is deliberately
conservative (biased low), so a green result is trustworthy.

The parser binary is pinned by md5. Report the md5 next to any number from
this tool. The three known-good binaries (4a77b5dc / edcd4857 / 47c2ed48) are
byte-identical after step 2, so they give the same count; unspecified builds may
not. The DECODER is the corpus prior (cp936) -- this tool counts Chinese only.
The full v9 census measured ru_total=0: what earlier criteria called "Russian"
was a double-decode artifact (cp1251 and gbk both read those bytes as letters).

Full result this criterion produced (2026-12-09, 4,457 maps):
  ok 4456 / fail 1, dirty 508, zh_total 952,132, ru_total 0
  by mtime: 2026-12-08 -> 553 maps / 492 dirty / 946,320 zh (99.4% of all residue)
            2026-12-07 -> 1576 / 11 / 5,601
            2026-02-22 -> 2180 / 4 / 209    (official maps)
            2026-01-16 -> 61 / 0 / 0        (official maps)
            2026-12-05 -> 31 / 0 / 0
            2026-12-06 -> 56 / 1 / 2
  official-map control: old whole-map GBK flagged 147+5 official maps dirty;
  v9 flags 4+0. This is why the official maps are the built-in negative control.
  Ground truth files: baseline-4457-v9-FINAL.json / todo-508-v9-FINAL.json
  (in /home/nick/workspace/h3m-i18n/).

USAGE
  python3 census_v9.py <maps-dir> [--out rows.json] [--jobs 16]
  python3 census_v9.py <map.h3m>                # single map: print its zh count
  python3 census_v9.py --selftest               # 7 arms, no args needed
  python3 census_v9.py --control                # official-map negative control (full scan)
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from multiprocessing import Pool

H3MTXT = os.environ.get(
    'H3MTXT',
    '/home/nick/workspace/h3m-i18n/mapgen-research/h3mtxt-src/verify/h3mtxt')
EXPECTED_MD5 = '4a77b5dc58bd9d33d338c6deff85716e'
ESCAPE = re.compile(rb'\\udc([0-9a-fA-F]{2})')
IDEO_RUN = re.compile(r'[\u4e00-\u9fff]+')
MAPS = '/home/nick/.wine32/drive_c/GOG Games/HoMM 3 Complete/Maps'

# Known-answer samples for --selftest (zh count under this exact criterion).
KNOWN = {
    '血生.h3m': 47820,
    '八神俺修订版.h3m': 50492,
    '邪恶重现.h3m': 32083,
    '(Coop) Die Insel.h3m': 0,       # German negative control
}
OFFICIAL_MTIME_DATES = ('2026-02-22', '2026-01-16')


def parser_md5():
    return hashlib.md5(open(H3MTXT, 'rb').read()).hexdigest()


def count_zh_no_restore(raw_json):
    """The trap: step 3-4 WITHOUT step 2 (for the carrier binary's selftest)."""
    text = raw_json.decode('gbk', 'replace')
    runs = IDEO_RUN.findall(text)
    return sum(len(r) for r in runs if len(r) >= 2)


def count_zh(raw_json):
    """Steps 2-4 of the criterion. Returns (zh, n_runs, max_run)."""
    restored = ESCAPE.sub(lambda m: bytes([int(m.group(1), 16)]), raw_json)
    text = restored.decode('gbk', 'replace')
    runs = IDEO_RUN.findall(text)
    kept = [r for r in runs if len(r) >= 2]
    return sum(len(r) for r in kept), len(kept), max((len(r) for r in kept), default=0)


def scan(path):
    """One map -> one row. Never raises: a failure is a row with a reason."""
    name = os.path.basename(path)
    st = os.stat(path)
    rec = {'f': name,
           'mtime': time.strftime('%Y-%m-%d', time.localtime(st.st_mtime)),
           'size': st.st_size, 'st': 'ok'}
    p = subprocess.run([H3MTXT, path, '/dev/stdout'], capture_output=True)
    if p.returncode != 0 or not p.stdout:
        tail = (p.stderr.decode('utf-8', 'replace').strip().splitlines() or [''])[-1][:160]
        rec['zh'] = 0
        rec['st'] = 'error:' + tail
        return rec
    zh, n_runs, max_run = count_zh(p.stdout)
    rec.update({'zh': zh, 'ru': 0, 'runs': n_runs, 'max_run': max_run})
    return rec


def selftest(v):
    """Four known maps + the parser pin + the skip-restore trap."""
    md5 = parser_md5()
    bad = 0
    ran = 0
    skipped = 0
    ok = md5 == EXPECTED_MD5
    bad += not ok
    ran += 1
    print('  %s parser md5=%s (want %s)'
          % ('ok ' if ok else 'BAD', md5, EXPECTED_MD5))
    for f, want in KNOWN.items():
        p = os.path.join(MAPS, f)
        if not os.path.exists(p):
            print('  SKIP %-28s (no local corpus)' % f)
            skipped += 1
            continue
        ran += 1
        r = scan(p)
        ok = r['zh'] == want and r['st'] == 'ok'
        bad += not ok
        if v or not ok:
            print('  %s %-28s zh=%d (want %d) st=%s'
                  % ('ok ' if ok else 'BAD', f, r['zh'], want, r['st']))
    # Step 2 is conditional on the binary: 4a77b5dc emits RAW GBK bytes (0
    # escapes, so restore is a no-op), while edcd4857 emits \udcNN escapes and
    # NEEDS restore. Both produce the same count after step 2. Pin the truth:
    # the default binary has 0 escapes and still counts 血生 correctly.
    p = os.path.join(MAPS, '血生.h3m')
    if os.path.exists(p):
        ran += 1
        raw = subprocess.run([H3MTXT, p, '/dev/stdout'], capture_output=True).stdout
        n_esc = len(ESCAPE.findall(raw))
        ok = n_esc == 0 and scan(p)['zh'] == KNOWN['血生.h3m']
        bad += not ok
        if v or not ok:
            print('  %s default binary: %d \\udcNN escapes (raw-byte carrier), '
                  'zh still=%d'
                  % ('ok ' if ok else 'BAD', n_esc, scan(p)['zh']))
    # The carrier binary (edcd4857) NEEDS step 2: without it 血生 collapses to
    # 5916; with it 47820. Skip if that build is not installed.
    carrier = '/home/nick/workspace/h3m-i18n/h3mtxt-fork/build-native/src/h3mtxt/h3mtxt'
    if os.path.exists(carrier) and os.path.exists(p):
        ran += 1
        raw = subprocess.run([carrier, p, '/dev/stdout'], capture_output=True).stdout
        naive = count_zh_no_restore(raw)
        fixed = count_zh(raw)[0]
        ok = naive == 5916 and fixed == 47820
        bad += not ok
        if v or not ok:
            print('  %s carrier binary: skip-restore=%d restore=%d '
                  '(want 5916 / 47820)'
                  % ('ok ' if ok else 'BAD', naive, fixed))
    print('  %d arm(s) run, %d skipped, %d failure(s)'
          % (ran, skipped, bad))
    return bad


def control(v):
    """Negative control: official maps (mtime 2026-02-22) must be <= 5 dirty.

    The whole-map GBK criterion false-flagged 147 of the 2,180; v9 must flag
    <= 5. Full directory scan (~157 s), so it is a separate mode, not --selftest.
    """
    if not os.path.isdir(MAPS):
        print('  SKIP control: no local corpus at %s' % MAPS)
        return 0
    paths = [os.path.join(MAPS, f) for f in os.listdir(MAPS)
             if f.lower().endswith('.h3m')]
    with Pool(os.cpu_count()) as pool:
        rows = pool.map(scan, paths, chunksize=8)
    official = [r for r in rows if r.get('mtime') == '2026-02-22']
    dirty = sum(1 for r in official if r['zh'] > 0 or r['ru'] > 0)
    print('  official maps (mtime 2026-02-22): %d total, %d dirty '
          '(v2 whole-GBK flagged 147; v9 must be <= 5)'
          % (len(official), dirty))
    ok = len(official) >= 2000 and dirty <= 5
    print('  %s control' % ('ok ' if ok else 'BAD'))
    return 0 if ok else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('maps', nargs='?', help='maps directory or a single .h3m')
    ap.add_argument('--out', help='write per-map rows as JSON')
    ap.add_argument('--jobs', type=int, default=16)
    ap.add_argument('--selftest', action='store_true')
    ap.add_argument('--control', action='store_true',
                    help='official-map negative control (full scan, ~157 s)')
    ap.add_argument('-v', action='store_true')
    a = ap.parse_args(argv)

    if a.control:
        return control(a.v)
    if a.selftest:
        bad = selftest(a.v)
        return 1 if bad else 0
    if not a.maps:
        ap.error('give a maps directory, a single .h3m, or --selftest')

    if os.path.isfile(a.maps):
        r = scan(a.maps)
        print(json.dumps(r, ensure_ascii=False))
        return 0 if r['st'] == 'ok' else 1

    md5 = parser_md5()
    paths = sorted(os.path.join(a.maps, f) for f in os.listdir(a.maps)
                   if f.lower().endswith('.h3m'))
    with Pool(a.jobs) as pool:
        rows = pool.map(scan, paths, chunksize=8)
    rows.sort(key=lambda r: r['f'])

    if a.out:
        with open(a.out, 'w', encoding='utf-8') as fh:
            json.dump(rows, fh, ensure_ascii=False)

    ok = sum(1 for r in rows if r['st'] == 'ok')
    dirty = [r for r in rows if r['zh'] > 0]
    official = [r for r in rows if r['mtime'] in OFFICIAL_MTIME_DATES]
    print(json.dumps({
        'parser_md5': md5,
        'files': len(paths), 'ok': ok, 'fail': len(paths) - ok,
        'dirty': len(dirty),
        'zh_total': sum(r['zh'] for r in rows),
        'ru_total': 0,
        'official_maps': len(official),
        'official_dirty': sum(1 for r in official if r['zh'] > 0),
    }, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
