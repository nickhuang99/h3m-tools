#!/usr/bin/env python3
"""census_h3m.py — residual-text census over a whole HoMM3 maps directory.

WHAT IT ANSWERS. For every `.h3m` in a directory: how many Russian (U+0400..04FF)
and how many Chinese (U+4E00..9FFF) characters does the map's text still carry,
broken down by field. That is the only measurement a re-translation job may be
planned against — a count taken through the wrong decoder under-counts by
one to three orders of magnitude (see devdoc/h3m-residual-baseline-20261208.md).

TWO READINGS, and why the second one exists.

  STRICT (`sru`/`szh`) — decode h3mtxt's JSON output as UTF-8 and count the
      two blocks. h3mtxt is valid UTF-8 by construction: every byte of a map
      string that is NOT valid UTF-8 arrives as a lone low surrogate \\udcNN
      (surrogateescape; `JsonCommon/JsonByteString.h`, memory #39873). On a
      cp936 map this reading is wrong in BOTH directions — most gbk pairs land
      outside U+4E00..9FFF (C7 B1 -> '\\u01f1') so Chinese text disappears, and
      a few pairs land inside the Cyrillic block so Chinese is booked as
      Russian. This leg is computed because it is the number earlier runs
      published; reproducing it is how a disagreement is proved to be a
      decoder disagreement and not a corpus change.

  CHOSEN (`ru`/`zh`) — the baseline. A string with no escapes is valid UTF-8,
      so its strict reading IS the truth and is copied unchanged. A string WITH
      escapes is re-decoded from its ORIGINAL bytes and classified ONCE, whole
      (never summed with the strict reading and never split into runs: a gbk
      pair is a two-byte unit and the stray escaped bytes of a half-valid
      string are not a unit at all). Classes, in test order:
        cp1251     cyrillic >= 50% of the reading and >= 60% of it lowercase
        cp936      gbk decodes with no replacement char, >= 60% of its
                   non-ASCII output is CJK (ideographs + CJK punctuation), and
                   every run of high bytes has EVEN length
        ambiguous  both readings clean -> booked to cp936 (the corpus prior,
                   39,758 vs 10 strings) with the rival count kept in `amb_ru`
        west       neither: Latin-1 text. A lone umlaut is '\\u044c' in cp1251,
                   so a German map is otherwise booked as Russian.
      Every threshold is pinned by `census_test.py` on planted samples.

USAGE
    python3 census_h3m.py <maps-dir> [--out rows.json] [--tsv dirty.tsv] [--jobs 16]
    python3 census_h3m.py <maps-dir> --tsv -        # the residual table on stdout

Every .h3m is handed to h3mtxt DIRECTLY with `/dev/stdout`, never through
gzip.open(): 4,423 of the 4,457 maps here are gzip-framed and 34 are stored
uncompressed, and a gzip precondition is what produced a "34 broken" verdict in
an earlier run. Nothing is written into the maps directory.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from multiprocessing import Pool

# The parser lives outside this repository; override with $H3MTXT.
H3MTXT = os.environ.get(
    'H3MTXT', '/home/nick/workspace/h3m-i18n/mapgen-research/h3mtxt-src/verify/h3mtxt')

# The document is JSONC (h3mtxt writes `// comment` tails), so a real JSON
# parser reads the VALUE only, never the document.
PAIR = re.compile(r'"([A-Za-z_0-9]+)"\s*:\s*"((?:[^"\\]|\\.)*)"')

CJK_SHARE = 0.60        # cp936 needs most of its non-ASCII output to be CJK.
                        # CJK counts ideographs AND CJK punctuation: measured on
                        # '电脑作弊！！！' (4 ideographs + 3 full-width '！') a
                        # pure-ideograph share is 0.571 and the whole string
                        # fell out of cp936. The reported COUNT stays ideographs.
CYRILLIC_SHARE = 0.50   # cp1251 needs cyrillic to be most of the string
LOWERCASE_SHARE = 0.60  # ... and to look like prose. Misread gbk scores
                        # 0.16..0.43 lowercase; Russian prose 0.83..0.98
EVEN_RUN_SHARE = 0.90   # gbk bytes come in PAIRS, so every run of consecutive
                        # high bytes has EVEN length ('Luzary <c2><c0><ba><f3>'
                        # = one run of 4 = '吕后'); a Latin-1 high byte is one
                        # isolated letter ('Ihr m<fc>sst', 'ch<e2>teau').
                        # Both rejected alternatives are real measurements: a
                        # high-byte DENSITY test drops every mixed
                        # English+Chinese string ('Dong <b6><ad><cf><cd>' =
                        # 'Dong 董贤'), and a raw PAIR COUNT scores
                        # 'Luzary 吕后' (4 high bytes in 1 pair) at exactly 0.5,
                        # the same value a German umlaut sentence gets.

KEYS = ('ru', 'zh', 'sru', 'szh', 'esc', 'raw_ru', 'raw_zh', 'west',
        'amb', 'amb_ru', 'nbytes')
# Field order in the residual table; alphabetical is stable across runs.
TABLE_FIELDS = ('biography', 'completion', 'message', 'name', 'progress',
                'proposal', 'text')


def is_cjk(ch):
    o = ord(ch)
    return (0x4e00 <= o <= 0x9fff or 0x3400 <= o <= 0x4dbf
            or 0x3000 <= o <= 0x303f or 0xff00 <= o <= 0xffef)


def even_run_share(raw):
    """Share of high bytes that sit in an EVEN-length run (i.e. in gbk pairs)."""
    even = run = 0
    for b in list(raw) + [0x41]:       # ASCII sentinel closes the last run
        if b >= 0x80:
            run += 1
        elif run:
            if run % 2 == 0:
                even += run
            run = 0
    nb = sum(1 for b in raw if b >= 0x80)
    return even / nb if nb else 0.0


def classify(raw):
    """-> (class, cyrillic_letters, ideographs, western_letters)."""
    nb = sum(1 for b in raw if b >= 0x80)
    if not nb:
        return 'ascii', 0, 0, 0
    c = raw.decode('cp1251', 'ignore')
    cyr = [ch for ch in c if '\u0400' <= ch <= '\u04ff']
    cyr_share = len(cyr) / len(c) if c else 0.0
    lower = (sum(1 for ch in cyr if ch.islower()) / len(cyr)) if cyr else 0.0
    ru_ok = cyr_share >= CYRILLIC_SHARE and lower >= LOWERCASE_SHARE
    g = raw.decode('gbk', 'replace')
    tail = [ch for ch in g if ord(ch) >= 0x80]
    ideo = sum(1 for ch in tail if '\u4e00' <= ch <= '\u9fff')
    cjk = sum(1 for ch in tail if is_cjk(ch))
    zh_ok = ('\ufffd' not in g and bool(tail)
             and cjk >= CJK_SHARE * len(tail)
             and even_run_share(raw) >= EVEN_RUN_SHARE)
    if ru_ok and zh_ok:
        return 'ambiguous', len(cyr), ideo, 0
    if ru_ok:
        return 'cp1251', len(cyr), 0, 0
    if zh_ok:
        return 'cp936', 0, ideo, 0
    w = sum(1 for ch in raw.decode('latin-1') if 0xa0 <= ord(ch) < 0x100)
    return 'west', 0, 0, w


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
        rec.update({k: 0 for k in KEYS})
        rec['fields'] = {}
        rec['st'] = 'error:' + tail
        return rec

    txt = p.stdout.decode('utf-8', 'surrogateescape')
    tot = {k: 0 for k in KEYS}
    fields = {}
    for k, v in PAIR.findall(txt):
        try:
            s = json.loads('"' + v + '"')
        except ValueError:
            continue                # not a plain string value (a nested object)
        if not s:
            continue
        sru = sum(1 for c in s if '\u0400' <= c <= '\u04ff')
        szh = sum(1 for c in s if '\u4e00' <= c <= '\u9fff')
        esc = sum(1 for c in s if '\udc80' <= c <= '\udcff')
        if not (sru or szh or esc):
            continue
        amb = amb_ru = 0
        if esc:
            kind, rru, rzh, west = classify(s.encode('utf-8', 'surrogateescape'))
            if kind == 'ambiguous':
                # booked to the corpus prior (cp936); the rival Cyrillic
                # reading is carried in amb/amb_ru so nothing is lost silently
                amb, amb_ru, ru, zh = 1, rru, 0, rzh
            else:
                ru, zh = rru, rzh
        else:
            kind, rru, rzh, west = 'strict-utf8', 0, 0, 0
            ru, zh = sru, szh
        d = fields.setdefault(k, {kk: 0 for kk in KEYS})
        d.setdefault('classes', {})[kind] = d.setdefault('classes', {}).get(kind, 0) + 1
        for key, val in (('ru', ru), ('zh', zh), ('sru', sru), ('szh', szh),
                         ('esc', esc), ('raw_ru', rru), ('raw_zh', rzh),
                         ('west', west), ('amb', amb), ('amb_ru', amb_ru),
                         ('nbytes', len(s))):
            d[key] += val
            tot[key] += val
    rec.update(tot)
    rec['fields'] = fields
    return rec


def residual_table(rows):
    """The dirty-map table: one line per map, one column per field."""
    cols = sorted({f for r in rows for f in r['fields']} | set(TABLE_FIELDS))
    out = ['map\tmtime\tru\tzh\tesc\t' + '\t'.join(cols)]
    dirty = [r for r in rows if r['ru'] + r['zh'] > 0]
    for r in sorted(dirty, key=lambda r: (-(r['ru'] + r['zh']), r['f'])):
        cells = [r['f'], r['mtime'], str(r['ru']), str(r['zh']), str(r['esc'])]
        for c in cols:
            d = r['fields'].get(c, {})
            cells.append(str(d.get('ru', 0) + d.get('zh', 0)))
        out.append('\t'.join(cells))
    return '\n'.join(out) + '\n'


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('maps')
    ap.add_argument('--out', help='write the per-map rows as JSON')
    ap.add_argument('--tsv', help='write the residual table (or "-" for stdout)')
    ap.add_argument('--jobs', type=int, default=16)
    a = ap.parse_args(argv)

    paths = sorted(os.path.join(a.maps, f) for f in os.listdir(a.maps)
                   if f.lower().endswith('.h3m'))
    with Pool(a.jobs) as pool:
        rows = pool.map(scan, paths, chunksize=8)
    rows.sort(key=lambda r: r['f'])

    if a.out:
        with open(a.out, 'w', encoding='utf-8') as fh:
            json.dump(rows, fh, ensure_ascii=False)
    if a.tsv:
        t = residual_table(rows)
        if a.tsv == '-':
            sys.stdout.write(t)
        else:
            with open(a.tsv, 'w', encoding='utf-8') as fh:
                fh.write(t)

    ok = sum(1 for r in rows if r['st'] == 'ok')
    print(json.dumps({
        'files': len(paths), 'ok': ok, 'failed': len(paths) - ok,
        'failed_names': [r['f'] for r in rows if r['st'] != 'ok'],
        'STRICT_leg': {k: sum(r[k] for r in rows) for k in ('sru', 'szh')},
        'CHOSEN_baseline': {k: sum(r[k] for r in rows) for k in
                            ('ru', 'zh', 'raw_ru', 'raw_zh', 'west', 'amb', 'amb_ru')},
        'esc_bytes': sum(r['esc'] for r in rows),
        'maps_dirty_chosen': sum(1 for r in rows if r['ru'] + r['zh'] > 0),
        'maps_dirty_strict': sum(1 for r in rows if r['sru'] + r['szh'] > 0),
        'maps_dirty_from_escapes_only': sum(
            1 for r in rows if r['ru'] + r['zh'] > 0 and r['sru'] + r['szh'] == 0),
    }, ensure_ascii=False))


if __name__ == '__main__':
    main()
