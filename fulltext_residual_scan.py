#!/usr/bin/env python3
"""fulltext_residual_scan.py — 地图外文残留的**全文 / 带 JSON 指针**扫描器（可复用）。

与 `roe-i18n/census_h3m.py`（c535f2fb）的关系：同一个导出通道、同一个强判定思路，
**两个新维度**（census 没有的）：

  1. **JSON 指针归属** —— census 按 *键名* 聚合（所有 `"name"` 键合并成一列：地图名、
     英雄名、怪物名、宝物名、玩家名全都叫 name）。本脚本按 **完整路径** 归属
     （`/basic_info/name` 与 `/heroes/0/name` 是两件事），因此能直接回答
     "玩家在地图列表里看到的那一行，翻译了没有"。
  2. **两套口径并排打印** —— STRICT（严格 UTF-8 解码后数范围）与 REDECODE
     （把带孤立低代理的串按原始字节整体重解码一次再数）。

为什么必须有 REDECODE：`verify/h3mtxt` 输出的 JSON 是合法 UTF-8，但地图里
**不是 UTF-8 的原字节**会被以孤立低代理 `\\udcNN`（surrogateescape，
`h3mtxt/src/JsonCommon/JsonByteString.h`）写出来。一张 cp936（GBK）地图的串
因此在 STRICT 下两个方向都错：多数 GBK 双字节落在 U+4E00..9FFF **之外**
（C7 B1 → U+01F1），中文整段消失；少数落进西里尔区被记成俄文。
实测（邪恶重现.h3m 英雄名）：`\\udcba\\udca3\\udcb6\\udcd9` = GBK 的 `海顿`。
所以 **STRICT 的 ru 数字不是俄文**，是 GBK 中文被误记。

分类规则（与 census 一致的强判定，阈值见下）：
  cp1251     西里尔占该串 >= 50%，且其中小写 >= 60%
  cp936      gbk 解码无 U+FFFD，非 ASCII 输出里 CJK >= 60%（表意+中文标点），
             且所有高位字节连续段长度为偶数
  ambiguous  两读都成立 → 记 cp936（语料先验），census 保留 rival 计数
  west       都不是 → Latin-1

用法：
  python3 fulltext_residual_scan.py <maps-dir> [--out rows.json] [--tsv dirty.tsv] [--jobs N]

输出 JSON 一行汇总 + 逐图逐指针明细；TSV 是脏图清单（每图一行，按路径分列）。
不写地图目录，不调用任何翻译服务。
"""
import argparse
import collections
import json
import os
import re
import subprocess
import sys
import time
from multiprocessing import Pool

# 解析器在仓库之外；用 $H3MTXT 覆盖。必须是 verify/h3mtxt（md5 4a77b5dc…），
# 不是 build-native 版（md5 edcd4857…）：后者对这批图会给出"不可处理"的假结论。
H3MTXT = os.environ.get(
    'H3MTXT',
    '/home/nick/workspace/h3m-i18n/mapgen-research/h3mtxt-src/verify/h3mtxt')

CJK_SHARE = 0.60
CYRILLIC_SHARE = 0.50
LOWERCASE_SHARE = 0.60
EVEN_RUN_SHARE = 0.90

# 玩家在地图列表/开局信息里真正会看到的两个指针。
LIST_POINTERS = ('/basic_info/name', '/basic_info/description')

def is_cjk(ch):
    o = ord(ch)
    return (0x4e00 <= o <= 0x9fff or 0x3400 <= o <= 0x4dbf
            or 0x3000 <= o <= 0x303f or 0xff00 <= o <= 0xffef)


def even_run_share(raw):
    """高位字节里落在"偶数长度连续段"（即 GBK 双字节对）的占比。"""
    even = run = 0
    for b in list(raw) + [0x41]:        # ASCII 哨兵关掉最后一段
        if b >= 0x80:
            run += 1
        elif run:
            if run % 2 == 0:
                even += run
            run = 0
    nb = sum(1 for b in raw if b >= 0x80)
    return even / nb if nb else 0.0


def classify(raw):
    """-> (class, cyrillic, ideographs, western)。阈值由 census_test.py 钉住。"""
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


# JSONC 剥离：一个正则两路分支 —— STRING 先匹（原样保留），否则 `//` 到行尾丢掉。
# 关键点是 STRING 分支排在前：`"http://x"` 里的 `//` 是正文，按裸 `//` 切会把
# 553 张里 488 张的文档切坏（实测：json:Expecting ',' delimiter）。
JSONC = re.compile(r'("(?:[^"\\]|\\.)*")|//[^\n]*')


def strip_jsonc(txt):
    return JSONC.sub(lambda m: m.group(1) or '', txt)


def walk(node, path, out):
    if isinstance(node, dict):
        for k, v in node.items():
            walk(v, path + '/' + str(k), out)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            walk(v, path + '/' + str(i), out)
    elif isinstance(node, str) and node:
        sru = sum(1 for c in node if '\u0400' <= c <= '\u04ff')
        szh = sum(1 for c in node if '\u4e00' <= c <= '\u9fff')
        esc = sum(1 for c in node if '\udc80' <= c <= '\udcff')
        if not (sru or szh or esc):
            return
        if esc:
            kind, ru, zh, west = classify(node.encode('utf-8', 'surrogateescape'))
            if kind == 'ambiguous':
                kind, ru, zh = 'cp936', 0, zh
        else:
            kind, ru, zh, west = 'strict-utf8', sru, szh, 0
        out.append({'p': path, 'st_ru': sru, 'st_zh': szh, 'ru': ru, 'zh': zh,
                    'esc': esc, 'k': kind, 'sample': node[:80]})


def scan(path):
    name = os.path.basename(path)
    try:
        st = os.stat(path)
        rec = {'f': name, 'size': st.st_size,
               'mtime': time.strftime('%Y-%m-%d', time.localtime(st.st_mtime)),
               'st': 'ok', 'st_ru': 0, 'st_zh': 0, 'ru': 0, 'zh': 0, 'esc': 0,
               'ptr': {}, 'list': {}, 'errors': []}
        p = subprocess.run([H3MTXT, path, '/dev/stdout'], capture_output=True)
        if p.returncode != 0 or not p.stdout:
            tail = (p.stderr.decode('utf-8', 'replace').strip().splitlines() or [''])[-1][:160]
            rec['st'] = 'error:' + tail
            return rec
        txt = p.stdout.decode('utf-8', 'surrogateescape')
    except Exception as e:                                    # noqa: BLE001
        return {'f': name, 'st': 'exception:' + str(e)[:140], 'ptr': {},
                'st_ru': 0, 'st_zh': 0, 'ru': 0, 'zh': 0, 'esc': 0,
                'list': {}, 'errors': []}

    # h3mtxt 的文档是 JSONC（`// 注释` 尾巴）。去掉行尾注释后它就是合法 JSON；
    # 孤立低代理 Python 的 json 会原样接受，这正是我们要数的东西。
    # 先直接解析：多数图的文档本来就是合法 JSON（h3mtxt 只在少数标量后写 `// 注释`）。
    # 解析失败才走 JSONC 剥离 —— 剥离是逐字符的，只在需要时付这笔钱。
    try:
        tree = json.loads(txt, strict=False)
    except ValueError:
        try:
            tree = json.loads(strip_jsonc(txt), strict=False)
        except ValueError as e:
            rec['st'] = 'json:' + str(e)[:120]
            return rec

    found = []
    walk(tree, '', found)
    for h in found:
        rec['st_ru'] += h['st_ru']
        rec['st_zh'] += h['st_zh']
        rec['ru'] += h['ru']
        rec['zh'] += h['zh']
        rec['esc'] += h['esc']
        # 归并到"字段族"：same-named keys collapse for the distribution table
        leaf = re.sub(r'/\d+', '/[]', h['p'])
        d = rec['ptr'].setdefault(leaf, {'ru': 0, 'zh': 0, 'esc': 0,
                                         'st_ru': 0, 'st_zh': 0, 'n': 0,
                                         'k': collections.Counter()})
        d['ru'] += h['ru']
        d['zh'] += h['zh']
        d['esc'] += h['esc']
        d['st_ru'] += h['st_ru']
        d['st_zh'] += h['st_zh']
        d['n'] += 1
        d['k'][h['k']] += 1
    for pt in LIST_POINTERS:
        d = rec['ptr'].get(pt)
        rec['list'][pt] = [d['ru'] + d['zh'] if d else 0,
                           d['esc'] if d else 0]
    for k, d in rec['ptr'].items():
        d['k'] = dict(d['k'])
    return rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('maps')
    ap.add_argument('--out')
    ap.add_argument('--tsv')
    ap.add_argument('--jobs', type=int, default=8)
    a = ap.parse_args()

    files = sorted(os.path.join(a.maps, n) for n in os.listdir(a.maps)
                   if n.lower().endswith('.h3m'))
    with Pool(a.jobs) as pool:
        rows = pool.map(scan, files, chunksize=4)

    bad = [r for r in rows if r['st'] != 'ok']
    dirty_strict = [r for r in rows if r['st_ru'] + r['st_zh']]
    dirty = [r for r in rows if r['ru'] + r['zh']]
    clean_both = [r for r in rows if not (r['st_ru'] + r['st_zh'] + r['ru'] + r['zh'] + r['esc'])]

    fam = collections.Counter()
    fam_ru = collections.Counter()
    fam_maps = collections.Counter()
    for r in rows:
        for p, d in r['ptr'].items():
            fam[p] += d['ru'] + d['zh']
            fam_ru[p] += d['ru']
            if d['ru'] + d['zh']:
                fam_maps[p] += 1

    total = sum(r['ru'] + r['zh'] for r in rows)
    summary = {
        'files': len(rows), 'unreadable': [r['f'] for r in bad],
        'unreadable_count': len(bad),
        'STRICT': {'ru': sum(r['st_ru'] for r in rows),
                   'zh': sum(r['st_zh'] for r in rows),
                   'maps_dirty': len(dirty_strict)},
        'REDECODE': {'ru': sum(r['ru'] for r in rows),
                     'zh': sum(r['zh'] for r in rows),
                     'total': total, 'maps_dirty': len(dirty)},
        'escape_surrogate_bytes': sum(r['esc'] for r in rows),
        'maps_with_no_foreign_bytes_at_all': len(clean_both),
        'list_visible_dirty_maps': sum(
            1 for r in rows if any(v[0] for v in r['list'].values())),
        'field_family_totals': [
            {'path': p, 'chosen': c, 'ru': fam_ru[p], 'maps': fam_maps[p],
             'pct': round(100 * c / total, 2) if total else 0}
            for p, c in fam.most_common()],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=1))

    if a.out:
        with open(a.out, 'w') as fh:
            json.dump(rows, fh, ensure_ascii=False)
    if a.tsv:
        cols = [p for p, _ in fam.most_common()]
        head = ['map', 'mtime', 'chosen', 'ru', 'zh', 'strict_ru', 'strict_zh',
                'esc', 'basic_name', 'basic_desc'] + cols
        lines = ['\t'.join(head)]
        for r in sorted(dirty + [x for x in bad], key=lambda r: -(r['ru'] + r['zh'])):
            cells = [r['f'], r.get('mtime', '?'), str(r['ru'] + r['zh']),
                     str(r['ru']), str(r['zh']), str(r['st_ru']), str(r['st_zh']),
                     str(r['esc']),
                     str(r['list'].get('/basic_info/name', ['-'])[0]),
                     str(r['list'].get('/basic_info/description', ['-'])[0])]
            for c in cols:
                d = r['ptr'].get(c, {'ru': 0, 'zh': 0})
                cells.append(str(d['ru'] + d['zh']))
            lines.append('\t'.join(cells))
        if a.tsv == '-':
            print('\n'.join(lines))
        else:
            with open(a.tsv, 'w') as fh:
                fh.write('\n'.join(lines) + '\n')


if __name__ == '__main__':
    main()
