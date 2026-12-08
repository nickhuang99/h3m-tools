#!/usr/bin/env python3
"""translate.py — foreign RoE segments -> English, resumable, parallel.

Target is ENGLISH: ASCII-only output means the writeback never guesses a codepage
and the content gate stays crisp (translated -> ASCII, untranslated -> byte-identical).

The cache is keyed by the RAW SEGMENT BYTES (hex), never by decoded text: the
charset is a guess, the bytes are the file's own truth.
"""
import argparse, json, os, sys, threading, time, urllib.request, unicodedata

SETTINGS = os.path.realpath(os.path.expanduser('/home/nick/.gopi/settings.json'))
API = 'https://api.deepseek.com/v1/chat/completions'
MODEL = 'deepseek-flash'
SYS = (
 "You translate text taken verbatim from Heroes of Might and Magic III map files "
 "(map names, descriptions, story text, timed-event messages, hero biographies, signposts).\n"
 "Input: a JSON array of strings, each a fragment of one map's text. Some fragments are "
 "already English - return those unchanged.\n"
 "Output ONLY a JSON object {\"t\": [...]} with EXACTLY the same number of elements in the "
 "same order. Every output character must be ASCII: replace typographic quotes with ' and \", "
 "dashes with -, ellipsis with ..., accented letters with plain Latin equivalents. "
 "Keep newlines and any {curly-brace markers} intact. Translate meaning, never invent content. "
 "No commentary.")
CHARS_PER_BATCH = 1200
MAX_ITEMS = 14
THREADS = 24
FIX = {'\u2019': "'", '\u2018': "'", '\u201c': '"', '\u201d': '"', '\u2013': '-', '\u2014': '-',
       '\u2026': '...', '\u00a0': ' ', '\u00ab': '"', '\u00bb': '"', '\u201e': '"',
       '\u201a': ',', '\u00a1': '!', '\u00bf': '?', '\u2022': '-', '\u00b7': '.'}


def sanitize(s):
    out = []
    for c in s:
        if ord(c) < 127:
            out.append(c)
        elif c in FIX:
            out.append(FIX[c])
        else:
            a = ''.join(x for x in unicodedata.normalize('NFKD', c) if ord(x) < 127)
            out.append(a if a else '?')
    return ''.join(out)


def clean_input(t):
    """The request body must be JSON-serialisable: a lone surrogate (which is what
    a cp1251 byte >= 0x80 decodes into under latin-1 -- no, it stays a codepoint,
    but a decoded segment CAN carry U+0080-U+009F) makes json.dumps emit raw
    control characters, which the endpoint rejects with an EMPTY body
    ('Expecting value: line 1 column 1'), not an error message."""
    out = []
    for c in t:
        o = ord(c)
        if o < 0x20 and c not in '\n\r\t':
            out.append(' ')
        elif o in (0x7f,) or 0x80 <= o <= 0x9f:
            out.append(' ')
        else:
            out.append(c)
    return ''.join(out)


def call(key, items, tries=4):
    body = {"model": MODEL, "messages": [{"role": "system", "content": SYS},
            {"role": "user", "content": json.dumps(items, ensure_ascii=False)}],
            "max_tokens": 8000, "temperature": 0.2,
            "response_format": {"type": "json_object"}}
    last = None
    for k in range(tries):
        try:
            req = urllib.request.Request(API, data=json.dumps(body).encode(),
                headers={'content-type': 'application/json',
                         'authorization': 'Bearer ' + key})
            d = json.load(urllib.request.urlopen(req, timeout=180))
            o = json.loads(d['choices'][0]['message']['content'])
            t = o['t'] if isinstance(o, dict) and 't' in o else o
            if not isinstance(t, list) or len(t) != len(items):
                raise ValueError('len mismatch')
            return [sanitize(str(x)) for x in t]
        except Exception as e:
            last = e
            time.sleep(1.5 * (k + 1))
    return ('ERR', str(last)[:200])


def make_batches(rows):
    """rows: [(hexkey, text)] -> list of batches, each a list of (hexkey, text)."""
    out, cur, n = [], [], 0
    for hx, t in rows:
        ln = len(t) + 8
        if cur and (n + ln > CHARS_PER_BATCH or len(cur) >= MAX_ITEMS):
            out.append(cur)
            cur, n = [], 0
        cur.append((hx, t))
        n += ln
    if cur:
        out.append(cur)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--todo', required=True)
    ap.add_argument('--cache', required=True)
    ap.add_argument('--seed', action='append', default=[])
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--threads', type=int, default=THREADS)
    a = ap.parse_args()
    key = json.load(open(SETTINGS))['api_key']
    todo = json.load(open(a.todo))
    done = json.load(open(a.cache)) if os.path.exists(a.cache) else {}
    seeded = 0
    for sp in a.seed:
        if not os.path.exists(sp):
            continue
        seed = json.load(open(sp))
        for hx, rec in todo.items():
            if hx in done:
                continue
            v = seed.get(rec['text'])
            if isinstance(v, str) and v:
                done[hx] = sanitize(v)
                seeded += 1
    pending = [(hx, todo[hx]['text']) for hx in todo if hx not in done]
    if a.limit:
        pending = pending[:a.limit]
    groups = make_batches(pending)
    print('todo=%d cached=%d seeded=%d pending=%d batches=%d'
          % (len(todo), len(done), seeded, len(pending), len(groups)), flush=True)
    glock = threading.Lock()
    git = iter(groups)
    done_lock = threading.Lock()
    stats = {'batches': 0, 'err': 0}
    t0 = time.time()

    def flush_unlocked():
        """Caller already holds done_lock (it is not reentrant)."""
        json.dump(done, open(a.cache + '.tmp', 'w'), ensure_ascii=False)
        os.replace(a.cache + '.tmp', a.cache)

    def runner():
        while True:
            with glock:
                try:
                    grp = next(git)
                except StopIteration:
                    return
            res = call(key, [clean_input(t) for _hx, t in grp])
            if isinstance(res, tuple) and len(grp) > 1:
                # a batch that the endpoint answers with an empty body is split and
                # retried, so one bad fragment cannot take its 20 neighbours with it
                mid = len(grp) // 2
                for half in (grp[:mid], grp[mid:]):
                    r2 = call(key, [clean_input(t) for _hx, t in half])
                    with done_lock:
                        stats['batches'] += 1
                        if isinstance(r2, tuple):
                            stats['err'] += len(half)
                        else:
                            for (hx, _t), e in zip(half, r2):
                                done[hx] = e
                with done_lock:
                    n = stats['batches']
                    if n % 20 == 0:
                        flush_unlocked()
                continue
            with done_lock:
                stats['batches'] += 1
                if isinstance(res, tuple):
                    stats['err'] += len(grp)
                    print('ERR %s' % res[1], flush=True)
                else:
                    for (hx, _t), e in zip(grp, res):
                        done[hx] = e
                n = stats['batches']
                if n % 20 == 0:
                    flush_unlocked()
                    print('progress batches=%d cache=%d err=%d %.0fs'
                          % (n, len(done), stats['err'], time.time() - t0), flush=True)

    ts = [threading.Thread(target=runner) for _ in range(a.threads)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    with done_lock:
        flush_unlocked()
    print('DONE batches=%d err=%d cache=%d %.0fs'
          % (stats['batches'], stats['err'], len(done), time.time() - t0), flush=True)


if __name__ == '__main__':
    main()
