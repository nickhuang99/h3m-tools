#!/usr/bin/env python3
"""census_test.py — the census's regression arms, runnable with no corpus.

Every arm is a defect the census hit for real, reduced to the smallest sample
that reproduces it. The classifier arms are planted byte strings; the contract
arms run the real scanner over six maps from the local install, and are SKIPPED
(with a printed reason) when that install is absent.

    python3 census_test.py            # all arms
    python3 census_test.py -v         # with the per-arm detail
"""
import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import census_h3m as C

MAPS = '/home/nick/.wine32/drive_c/GOG Games/HoMM 3 Complete/Maps'
RESULTS = []


def arm(fn):
    RESULTS.append(fn)
    return fn


# ---------------------------------------------------------------- classifier
CLASSIFIER_ARMS = [
    # (label, original bytes, expected class, expected ru, expected zh)
    ('ru-prose', 'Великий полководец пришёл с севера и разбил врага'.encode('cp1251'),
     'cp1251', 42, 0),
    ('ru-upper', 'ТЫ ПОГИБНЕШЬ'.encode('cp1251'), 'west', 0, 0),
    ('zh-prose', '伟大的屠龙英雄来我们这里了'.encode('gbk'), 'cp936', 0, 13),
    ('zh-name', '宝物'.encode('gbk'), 'cp936', 0, 2),
    ('zh-one', '龙'.encode('gbk'), 'cp936', 0, 1),
    # 7 CJK chars of which 4 are ideographs (3 full-width '！'): pure-ideograph
    # share 0.571 dropped this string out of cp936 until CJK punctuation counted
    ('cjk-punct', b'\xb5\xe7\xc4\xd4\xd7\xf7\xb1\xd7\xa3\xa1\xa3\xa1\xa3\xa1',
     'cp936', 0, 4),
    # mixed English + Chinese in ONE string: an even-run test keeps it cp936, a
    # high-byte DENSITY test dropped it
    ('mixed-en-zh', b'Dong \xb6\xad\xcf\xcd', 'cp936', 0, 2),
    ('latin1-tail', b'Luzary \xc2\xc0\xba\xf3', 'cp936', 0, 2),
    ('de-sentence', 'Ihr müsst euch eine Insel teilen'.encode('latin-1'), 'west', 0, 0),
    ('de-word', 'müsst'.encode('latin-1'), 'west', 0, 0),
    ('fr', 'château'.encode('latin-1'), 'west', 0, 0),
    ('ascii', b'Trabant', 'ascii', 0, 0),
    # short strings are ambiguous BY MEASUREMENT: the same bytes decode to a
    # clean Russian word and to clean ideographs, and no byte test separates
    # 'Клан' from the gbk pair that is also two ideographs
    ('amb-ru', 'Клан'.encode('cp1251'), 'ambiguous', 0, 0),
    ('amb-zh', '骑兵'.encode('gbk'), 'ambiguous', 0, 0),
]


@arm
def classifier_arms(v):
    bad = 0
    for label, raw, want_cls, want_ru, want_zh in CLASSIFIER_ARMS:
        cls, ru, zh, west = C.classify(raw)
        if cls == 'ambiguous':
            ru, zh = 0, 0           # the caller books an ambiguous string to cp936
        ok = (cls == want_cls and ru == want_ru and zh == want_zh)
        bad += not ok
        if v or not ok:
            print('  %s %-12s want=%-9s %d/%d got=%-9s %d/%d west=%d %r'
                  % ('ok ' if ok else 'BAD', label, want_cls, want_ru, want_zh,
                     cls, ru, zh, west, raw[:28]))
    return bad


@arm
def gzip_and_uncompressed_both_parse(v):
    """A stored-uncompressed map must not be called broken.

    An earlier run handed every map through gzip.open() and published 34 maps as
    'BadGzipFile' damage; they parse fine. This arm pins the fix: the scanner
    calls h3mtxt directly on the file, whatever container it uses.
    """
    bad = 0
    for f, kind in (('Gold.h3m', 'stored-uncompressed'), ('16Squares.h3m', 'gzip')):
        p = os.path.join(MAPS, f)
        if not os.path.exists(p):
            print('  SKIP %-28s (no local corpus)' % f)
            continue
        with open(p, 'rb') as fh:
            head = fh.read(4)
        r = C.scan(p)
        ok = r['st'] == 'ok'
        bad += not ok
        if v or not ok:
            print('  %s %-28s %-19s head=%s st=%s'
                  % ('ok ' if ok else 'BAD', f, kind, head.hex(), r['st'][:40]))
    return bad


@arm
def cp936_text_is_counted_as_chinese(v):
    """The corpus is cp936; a strict-UTF-8 reading loses it."""
    p = os.path.join(MAPS, '牛头怪的迷宫.h3m')
    if not os.path.exists(p):
        print('  SKIP cp936 arm (no local corpus)')
        return 0
    r = C.scan(p)
    bad = 0
    ok = r['zh'] > 100 and r['ru'] < r['zh'] * 0.05
    bad += not ok
    if v or not ok:
        print('  %s 牛头怪的迷宫.h3m zh=%d ru=%d (chosen) sru=%d szh=%d (strict)'
              % ('ok ' if ok else 'BAD', r['zh'], r['ru'], r['sru'], r['szh']))
    return bad


@arm
def german_is_not_russian(v):
    """A lone umlaut is '\\u044c' in cp1251; German maps must not read as Russian."""
    p = os.path.join(MAPS, '(Coop) Die Insel.h3m')
    if not os.path.exists(p):
        print('  SKIP german arm (no local corpus)')
        return 0
    r = C.scan(p)
    ok = r['ru'] == 0
    if v or not ok:
        print('  %s (Coop) Die Insel.h3m ru=%d west=%d' % ('ok ' if ok else 'BAD',
                                                          r['ru'], r['west']))
    return not ok


@arm
def known_chinese_is_not_zero(v):
    """Positive counterpart to german_is_not_russian: a real cp936 map must count.

    The German arm alone ("German reads as zero") is not enough — an implementation
    that reports zero for EVERY map passes it. 血生.h3m is the known-answer sample
    measured at zh≈47,946 (v3, single file); an all-zero classifier fails here.
    """
    p = os.path.join(MAPS, '血生.h3m')
    if not os.path.exists(p):
        print('  SKIP zh-positive arm (no local corpus)')
        return 0
    r = C.scan(p)
    ok = r['zh'] > 40000
    if v or not ok:
        print('  %s 血生.h3m zh=%d ru=%d (want zh>40000)'
              % ('ok ' if ok else 'BAD', r['zh'], r['ru']))
    return not ok


@arm
def scanning_writes_nothing_into_the_maps_dir(v):
    """The install is read-only source material: byte-identical afterwards."""
    src = os.path.join(MAPS, 'Gold.h3m')
    if not os.path.exists(src):
        print('  SKIP no-write arm (no local corpus)')
        return 0
    tmp = tempfile.mkdtemp(prefix='census-noro-')
    try:
        tgt = os.path.join(tmp, 'Gold.h3m')
        shutil.copy2(src, tgt)
        before = open(tgt, 'rb').read(), os.stat(tgt).st_mtime
        C.scan(tgt)
        after = open(tgt, 'rb').read(), os.stat(tgt).st_mtime
        ok = before == after
        if v or not ok:
            print('  %s copy is byte- and mtime-identical after a scan'
                  % ('ok ' if ok else 'BAD'))
        return not ok
    finally:
        shutil.rmtree(tmp)


@arm
def residual_table_shape(v):
    """The table is the deliverable: header, one line per dirty map, field columns."""
    rows = [{'f': 'b.h3m', 'mtime': '2026-12-08', 'ru': 3, 'zh': 0, 'esc': 8,
             'fields': {'message': {'ru': 3, 'zh': 0}}},
            {'f': 'a.h3m', 'mtime': '2026-12-07', 'ru': 0, 'zh': 0, 'esc': 0,
             'fields': {}},
            {'f': 'c.h3m', 'mtime': '2026-12-08', 'ru': 0, 'zh': 5, 'esc': 9,
             'fields': {'name': {'ru': 0, 'zh': 5}}}]
    lines = C.residual_table(rows).strip().split('\n')
    header = lines[0].split('\t')
    ok = (header[:5] == ['map', 'mtime', 'ru', 'zh', 'esc']
          and len(lines) == 3                     # header + the 2 dirty maps ('a' is clean)
          and lines[1].split('\t')[0] == 'c.h3m'  # sorted by residual, heaviest first
          and lines[2].split('\t')[0] == 'b.h3m'
          and 'name' in header and 'message' in header)
    if v or not ok:
        print('  %s %d lines, header=%s' % ('ok ' if ok else 'BAD', len(lines), header))
    return not ok


@arm
def whole_string_is_read_once(v):
    """A string with escapes is re-decoded WHOLE, never summed with the strict
    reading and never split into runs.

    Both alternatives were measured and both double-count: summing books a cp936
    map's text twice (strict Cyrillic stragglers + the re-decoded ideographs), and
    splitting by run makes a gbk pair straddling an escape boundary two half-units.
    `电脑作弊！！！` is the smallest sample where the two readings disagree by 2x.
    """
    esc = ''.join(chr(0xdc00 + b) for b in
                  b'\xb5\xe7\xc4\xd4\xd7\xf7\xb1\xd7\xa3\xa1\xa3\xa1\xa3\xa1')
    cls, ru, zh, west = C.classify(esc.encode('utf-8', 'surrogateescape'))
    ok = cls == 'cp936' and zh == 4 and ru == 0
    if v or not ok:
        print('  %s surrogate-escaped cp936 string -> class=%s ru=%d zh=%d'
              % ('ok ' if ok else 'BAD', cls, ru, zh))
    return not ok


def main():
    verbose = '-v' in sys.argv
    bad = 0
    for fn in RESULTS:
        print('%s' % fn.__name__)
        bad += fn(verbose)
    print('\n%d/%d arms passed' % (len(RESULTS) - bad, len(RESULTS)))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
