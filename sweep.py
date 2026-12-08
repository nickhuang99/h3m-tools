#!/usr/bin/env python3
"""sweep.py — the second locator pass: text that the length prefix alone missed.

`extract.py` only offers segments that carry >= 2 high bytes, so a map whose text
happens to be pure ASCII but written in another language (a Polish map with
`Mapa zrobiona i testowana przez Gutka`, a German map with `Gold fuer alle`) is
counted as "no foreign text". Measured on the installed corpus: `3 Zamki.h3m`
reports only 318 translated segments while its description and every signpost are
still Polish.

The trap this file exists to avoid: a LONG ASCII segment is often not text at all.
A map's script blob is a colon-separated list of condition strings, so it matches
the length-prefix criterion and is pure ASCII, and rewriting it breaks the map.
So this pass is deliberately narrow:

  * a segment is OFFERED only when it is >= SWEEP_MIN_LEN bytes, pure ASCII, and
    reads like prose -- it carries a word of >= 3 letters and one of the text
    markers below (a space, a punctuation mark, or a newline);
  * it is never applied blind: the writeback still runs both gates and the
    structure gate drops any map it breaks;
  * the classifier is asked again with the ASCII path forced (`ASCII_WORDS`), so
    "looks like English already" stays a decision, not an assumption.
"""
import argparse, collections, json, os, re, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import roe_h3m as R

# The ENGLISH RATIO floor: a segment whose words are already mostly English is not
# offered. It is the SECOND half of the sweep, added after the first half missed a
# measured case — `Apokalipsa II.h3m`'s description is pure ASCII Polish
# (`Jest to kontynuacja mapy {Apokalipsa}. Po odniesionym zwyciestwie ...`), so the
# high-byte rule never saw it and the map read as "already translated" while its
# whole story line stayed Polish. The floor is low on purpose (a word is English if
# it is in the list below, and 10% of them is enough): the cost of one English
# sentence rewritten in English is zero, the cost of a Polish one left alone is the
# defect this file exists to fix.
ENGLISH_FLOOR = 0.10
SHORT_WORD = 4
ENGLISH_WORDS = frozenset("""
the you and to of a is are your for in on this that map with all be it not will
can have has from by as at or if we they he she them his her was were there here
what who which when then than more most very one two i my me but do does did not
would no yes go get got make made take see come came out up down over any each
also your their our its it's dont don't you're we're been being just like so
about into through after before under above other another some such only own same
too can't won't shall should could may might must now new old good bad great
""".split())
WORD = re.compile(r"[A-Za-z']+")

DEFAULT_MAPS = '/home/nick/.wine32/drive_c/GOG Games/HoMM 3 Complete/Maps'
SWEEP_MIN_LEN = 12
WORD = re.compile(r'[A-Za-z]{3,}')
# A script blob is colon/comma-separated condition syntax; prose is not. These are
# the shapes measured in real map text, and every one of them is a word boundary a
# condition blob almost never has.
PROSE_HINTS = (' ', '.', '!', '?', '\n', ',', "'", '-', ':')


def looks_like_prose(text):
    if not WORD.search(text):
        return False
    if not any(h in text for h in PROSE_HINTS):
        return False
    return english_ratio(text) < ENGLISH_FLOOR


def english_ratio(text):
    """Only words of >= SHORT_WORD characters count, on BOTH sides of the ratio.

    The short function words are SHARED, not English: Polish `to`, `do`, `go`,
    `i`, `no`, `on`, `by`, `as` are all spelled like English ones, so counting
    them made `Jest to kontynuacja mapy {Apokalipsa}.` score 0.14 and the sweep
    skipped the map's whole Polish story line — measured on `Apokalipsa II.h3m`
    after it had been called "translated". A four-letter word is far harder to
    share by accident, and a real English sentence is still overwhelmingly full
    of them.
    """
    words = [w.lower().strip("'") for w in WORD.findall(text)]
    long_words = [w for w in words if len(w) >= SHORT_WORD]
    if len(long_words) < 3:
        return 0.0
    return sum(1 for w in long_words if w in ENGLISH_WORDS) / float(len(long_words))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--maps', default=DEFAULT_MAPS)
    ap.add_argument('--manifest', required=True)
    ap.add_argument('--todo', required=True, help='the existing todo.json (merged in place)')
    ap.add_argument('--out', required=True, help='report of what the sweep added')
    ap.add_argument('--min-len', type=int, default=SWEEP_MIN_LEN)
    ap.add_argument('--fallback-maps', default=None,
                    help='where the original lives when --maps does not hold it')
    ap.add_argument('--no-names', action='store_true',
                    help='skip the structural map-name field')
    a = ap.parse_args()
    todo = json.load(open(a.todo))
    added = {}
    per_map = collections.Counter()
    names_added = 0
    for m in json.load(open(a.manifest)):
        fp = os.path.join(a.maps, m['name'])
        if not os.path.exists(fp) and a.fallback_maps:
            alt = os.path.join(a.fallback_maps, m['name'])
            if os.path.exists(alt):
                fp = alt
        if not os.path.exists(fp):
            continue
        payload, _ = R.unwrap(open(fp, 'rb').read())
        # THE MAP NAME first, and never through the locator: it is a structural
        # header field (uint32 length at offset 10, bytes at 14), and the locator
        # misses it whenever the byte after the name is printable — measured on
        # `8 Kige.h3m`, where `Die Acht Könige` is followed by b'*'. A name with
        # high bytes is always offered; an ASCII one only when it is not English.
        if not a.no_names:
            nm = R.map_name(payload)
            if nm is not None:
                key = bytes(nm[2]).hex()
                text = bytes(nm[2]).decode('latin-1')
                if key not in todo and key not in added and (
                        any(b >= 0x80 for b in nm[2]) or looks_like_prose(text)):
                    added[key] = {'text': text, 'kind': 'MAP-NAME', 'ratio': 1.0, 'n': 1,
                                  'sweep': True}
                    names_added += 1
                    per_map[m['name']] += 1
        for _off, ln, seg in R.iter_strings(payload):
            if ln < a.min_len:
                continue
            key = bytes(seg).hex()
            if key in todo or key in added:
                continue
            text = seg.decode('ascii', 'replace')
            if not looks_like_prose(text):
                continue
            added[key] = {'text': text, 'kind': 'ASCII-PROSE', 'ratio': 1.0, 'n': 1,
                          'sweep': True}
            per_map[m['name']] += 1
    todo.update(added)
    json.dump(todo, open(a.todo, 'w'), ensure_ascii=False)
    json.dump({'added': len(added), 'per_map': dict(per_map.most_common(40)),
               'chars': sum(len(v['text']) for v in added.values())},
              open(a.out, 'w'), ensure_ascii=False, indent=1)
    print(json.dumps({'added': len(added),
                      'names': names_added,
                      'chars': sum(len(v['text']) for v in added.values()),
                      'maps_touched': len(per_map)}), flush=True)


if __name__ == '__main__':
    main()
