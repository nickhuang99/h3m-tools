#!/usr/bin/env python3
"""roe_h3m.py — 纯 Python（零依赖，仅 stdlib）的 0x0E (RoE) H3M 字符串字段读写器。

设计判据
--------
H3M 的文本字段物理结构是 `[uint32 length LE][length bytes]`。本工具**不解析全图**，
只用"长度前缀精确等于该段字节长度"这一条物理约束去定位字符串 —— 这是唯一能区分
"这是地图的一个文本字段"和"这是地图二进制里的巧合"的判据（实测 12% 命中的正是
结构对齐的串，其余为噪声）。

两条命令
--------
  python3 roe_h3m.py list  <map.h3m>                  # 列出全部字符串字段（off/len/预览）
  python3 roe_h3m.py patch <in.h3m> <out.h3m> <map.json>  # {旧串: 新串} 按字节改长写回

`patch` 的关键动作只有一个：**把新串的字节长度写回它自己的 4 字节长度前缀**。
这就是"字节数守恒"的实现——前缀必须等于实际字节数，否则游戏引擎读到越界/截断。

转义规则：同一串在文件里出现多次时全部替换（H3M 的 name/description 在部分格式里
重复出现在玩家块）；`--first` 只替换第一处。
"""
import bisect
import gzip
import json
import os
import re
import struct
import sys

# 可打印字节集：ASCII 可见 + 制表/换行/回车 + 高位（cp1250/1251/1252/GBK/UTF-8 都要过）
# 可打印字节集：ASCII 可见 + 制表/换行/回车 + 全部高位字节（0x80-0xff）。
# 必须含 0x80-0x9f：中文 UTF-8 的连续字节大量落在这一段
# （实测"中文测试"= e4b8ad e69687 e6b58be8af95，含 0x96/0x87/0x8b/0x95/0x8f），
# 若排掉 0x7f-0x9f，正则会在中文中间切断，含中文的图再写回时定位全部失效。
# 噪声由下面的长度前缀 + MIN_ALPHA 双重判据挡住，不靠这里收窄。
PRINTABLE = re.compile(rb'[\x20-\x7e\x09\x0a\x0d\x80-\xff]{2,}')
# H3M 的魔数：解压后前 4 字节是一个 uint32，低字节是格式版本
MAGIC_LEN = 4
VERSION_MASK = 0xFF
# 判定"这串是文本字段"的最小可读比例（防二进制残留混入）
MIN_ALPHA = 0.30

# ── 上下文判据的参数（Rule 1：命名常量；环境变量通道可覆盖）──────────────
# 判据本身：长度/可打印性/字符类别在 2-4 字节量级上**无法**区分真假
# （b'Rome'(4) 与二进制块 b' A'(2) 同形），所以短段的真伪只能由**邻域**决定。
# 锚点 anchor = 长度 >= ANCHOR_MIN_LEN 的候选项。8 字节以上碰巧满足
#              "uint32 前缀 == 段长" 的概率已低到可当既成事实用（实测 1939.h3m
#              105 个锚点全是真城镇名/英雄名/事件文本）。
# 窗口 window = 短段被接受，当且仅当它左右 window 字节内有至少一个锚点。
#              默认 4096：实测 Attraction.h3m 的假阳性最近锚点距离
#              4336..23287，而它自己的真短段全部 <= 3842（Zwan 801 / Dunav 1375 /
#              Pamela 3842 / 672 7）—— 两类在 4096 上分开。
ANCHOR_MIN_LEN = 8
SHORT_CONTEXT_WINDOW = 4096
# 长度不变护栏：<= SHORT_LEN_LOCK_MAX 字节的短段，只允许**等长**替换。
# 实测依据（top-30 全字段压力 + 单字段二分 + h3m2json 独立回读）：
#   6 个假阳性全部是 len==2，且它们**等长**替换后 h3m2json 解析通过、
#   一旦改变长度就吞掉后续结构；len>=3 的真短段（Rome/Kiev/Oslo/1939）
#   变长替换后结构完好。2 字节量级上「上下文」也无法完全分辨真假
#   （实测假阳性最近锚点距离 18，真短段 6——两区间重叠），
#   所以对这一段不赌真假，直接保证「长度不变」这个物理不变量。
SHORT_LEN_LOCK_MAX = 2
# 地图名的位置是**结构**，不是定位器的产物：头部 uint32 小端长度在 offset 10，
# 内容在 offset 14（实测 2,599/2,602 张图满足；剩下 3 张声明长度 0，即名字为空，
# 不是规则不成立）。必须单独取出：定位器要求「长度前缀 == 其后可打印段长」，
# 而名字后面往往紧跟可打印字节（实测 8 Kige.h3m 名字 15 字节后紧跟 b'*'，
# 前缀 15 != 16），于是名字从不进候选集，2,164 张图的名字一直是原文。
NAME_OFFSET = 14
NAME_LEN_OFFSET = 10
NAME_MAX_LEN = 200
ENV_ANCHOR_MIN_LEN = 'GOPI_H3M_ANCHOR_MIN_LEN'
ENV_CONTEXT_WINDOW = 'GOPI_H3M_CONTEXT_WINDOW'
ENV_LENLOCK_MAX = 'GOPI_H3M_LENLOCK_MAX'


def _env_int(name, default):
    """唯一一处读环境变量的地方（Rule 2：一个旋钮只有一条读路径）。"""
    v = os.environ.get(name)
    if not v:
        return default
    try:
        n = int(v)
    except ValueError:
        return default
    return n if n >= 0 else default


def unwrap(raw):
    """H3M 是 gzip 包一层；剥到最内层（.h3m 可能反复嵌套）。
    返回 (payload, 是否被压缩) —— 写回时要按原样重新包回去。"""
    layers = 0
    while raw[:2] == b'\x1f\x8b':
        raw = gzip.decompress(raw)
        layers += 1
        if layers > 6:
            break
    return raw, layers


def wrap(payload, layers):
    for _ in range(layers):
        payload = gzip.compress(payload, 9)
    return payload


def version_of(payload):
    if len(payload) < MAGIC_LEN:
        return None
    return struct.unpack_from('<I', payload, 0)[0] & VERSION_MASK


def iter_strings(payload, anchor_min_len=None, window=None):
    """产出 (offset, length, bytes)。offset 是内容首字节，长度前缀在 offset-4。

    ★ 两遍：先收集全部候选，再用**上下文**决定短段（len < anchor_min_len）的真伪。
    短段自身的长度/可打印性/字符类别无法判别真伪 —— b'Rome'(4) 与 b' A'(2) 同形。
    真文本字段聚在文本块区，二进制块散落在数据区，所以判据看邻居不看自己。
    """
    amin = _env_int(ENV_ANCHOR_MIN_LEN, ANCHOR_MIN_LEN) if anchor_min_len is None else anchor_min_len
    win = _env_int(ENV_CONTEXT_WINDOW, SHORT_CONTEXT_WINDOW) if window is None else window

    cands = []
    for m in PRINTABLE.finditer(payload):
        s, e = m.span()
        if s < MAGIC_LEN:
            continue
        if struct.unpack_from('<I', payload, s - MAGIC_LEN)[0] != e - s:
            continue
        seg = payload[s:e]
        # 文本判据一：字母（含高位）+ 数字占比够，避免把纯符号块当文本。
        # 数字必须计入：地图名常是纯数字（实测 1939.h3m 的 name 字段 = b'1939'，
        # 只数字母时它被 MIN_ALPHA 判据当成二进制噪声滤掉，导致地图名改不了）。
        # 实测计入数字后 139 → 140 个字段，新增的正是这一个，零噪声。
        alpha = sum(1 for b in seg
                    if 0x41 <= b <= 0x5a or 0x61 <= b <= 0x7a
                    or 0x30 <= b <= 0x39 or b >= 0xa0)
        if not seg or alpha / len(seg) < MIN_ALPHA:
            continue
        # 文本判据二：不含控制字符（\n \r 除外）。
        # 真文本字段不会夹 TAB/NUL 这类字节；命中它们的几乎必然是二进制块碰巧
        # 满足了"长度前缀 == 段长"，改它会把结构写坏。
        # 实测（0 shibby map.h3m 全字段替换后 h3m2json 报
        # `$owner: unknown value: 30 (0x1E)`，二分定位到唯一的坏字段 b'y\t'
        # —— 2 字节，长度前缀恰好也是 2）：这条判据是那类假阳性的根因。
        # 误删量化：1082 个字段里只有 1 个含控制字符（0.1%），就是它。
        if any(b < 0x20 and b not in (0x0a, 0x0d) for b in seg):
            continue
        cands.append((s, e - s, seg))

    # 文本判据三（上下文）：短段必须有锚点邻居。
    # 没有锚点的图（整图字段都短）无法用上下文判断 → 退回放行，
    # 因为"删掉真字段"比"留下假阳性"更贵（改不了真城镇名 = 功能失效，
    # 而假阳性只在对它做替换时才伤人，且 h3m2json 回读会当场报出来）。
    anchors = [c[0] for c in cands if c[1] >= amin]
    if not anchors:
        for c in cands:
            yield c
        return
    for s, ln, seg in cands:
        if ln >= amin:
            yield s, ln, seg
            continue
        i = bisect.bisect_left(anchors, s)
        ok = False
        if i > 0 and s - anchors[i - 1] <= win:
            ok = True
        if not ok and i < len(anchors) and anchors[i] - s <= win:
            ok = True
        if ok:
            yield s, ln, seg


def map_name(payload):
    """(offset, length, bytes) of the map-name field, or None when it is empty.

    Structural, not located: the header declares its own length, so this needs no
    length-prefix heuristic and cannot be confused with a description.
    """
    import struct as _struct
    if len(payload) < NAME_OFFSET:
        return None
    ln = _struct.unpack_from('<I', payload, NAME_LEN_OFFSET)[0]
    if ln == 0:
        return None
    if ln > NAME_MAX_LEN or NAME_OFFSET + ln > len(payload):
        return None
    return NAME_OFFSET, ln, payload[NAME_OFFSET:NAME_OFFSET + ln]


def decode(seg, charset):
    try:
        return seg.decode(charset)
    except Exception:
        return seg.decode('latin-1', 'replace')


def patch(payload, replacements, charset='utf-8', first_only=False):
    """replacements: {旧串(str): 新串(str)}，匹配在 charset 解码后的文本上做，
    写回时新串按 charset 编码。返回 (新 payload, 命中条数, 明细)。
    从后往前改，避免偏移失效。"""
    hits = []
    for off, ln, seg in iter_strings(payload):
        text = decode(seg, charset)
        new = replacements.get(text)
        if new is None:
            continue
        hits.append((off, ln, text, new))
    if first_only:
        seen = set()
        kept = []
        for h in hits:
            if h[2] in seen:
                continue
            seen.add(h[2])
            kept.append(h)
        hits = kept

    out = bytearray(payload)
    detail = []
    locked = _env_int(ENV_LENLOCK_MAX, SHORT_LEN_LOCK_MAX)
    for off, ln, text, new in sorted(hits, key=lambda h: -h[0]):
        nb = new.encode(charset)
        if ln <= locked and len(nb) != ln:
            detail.append({'offset': off, 'old_bytes': ln, 'new_bytes': len(nb),
                           'old': text, 'new': new, 'skipped': 'lenlocked'})
            continue
        # 长度前缀必须等于新字节数 —— 这就是"字节数守恒"
        struct.pack_into('<I', out, off - MAGIC_LEN, len(nb))
        out[off:off + ln] = nb
        detail.append({'offset': off, 'old_bytes': ln, 'new_bytes': len(nb),
                       'old': text, 'new': new})
    return bytes(out), len(hits), detail


def cmd_index(path, charset):
    """机器可读的字段索引：{offset, len, hex, text}。hex 是与字符集无关的字节键。"""
    raw = open(path, 'rb').read()
    payload, layers = unwrap(raw)
    out = []
    for off, ln, seg in iter_strings(payload):
        out.append({'offset': off, 'len': ln, 'hex': seg.hex(),
                    'text': decode(seg, charset)})
    json.dump({'path': path, 'format': version_of(payload),
               'payload_len': len(payload), 'gzip_layers': layers,
               'fields': out}, open('/dev/stdout', 'w'), ensure_ascii=False)
    return 0


def cmd_patch_hex(src, dst, table_path, charset):
    """按字节键打补丁：table 为 {"<hex 旧字节>": "<新串>"}。
    用 hex 做键，字符集不参与匹配 —— 读不出原串的字符集也改得对。"""
    table = json.load(open(table_path))
    raw = open(src, 'rb').read()
    payload, layers = unwrap(raw)
    repl = {}
    for k, v in table.items():
        try:
            repl[bytes.fromhex(k)] = v
        except ValueError:
            raise SystemExit(f'patch table key is not hex: {k[:40]!r}')
    hits = []
    for off, ln, seg in iter_strings(payload):
        if seg in repl:
            hits.append((off, ln, seg, repl[seg]))
    out = bytearray(payload)
    detail = []
    locked = _env_int(ENV_LENLOCK_MAX, SHORT_LEN_LOCK_MAX)
    skipped = 0
    for off, ln, seg, new in sorted(hits, key=lambda h: -h[0]):
        nb = new.encode(charset)
        if ln <= locked and len(nb) != ln:
            skipped += 1
            continue
        struct.pack_into('<I', out, off - MAGIC_LEN, len(nb))
        out[off:off + ln] = nb
        detail.append({'offset': off, 'old_bytes': ln, 'new_bytes': len(nb),
                       'new': new})
    open(dst, 'wb').write(wrap(bytes(out), layers))
    print(f"replacements applied: {len(hits) - skipped} -> {dst}")
    if skipped:
        print(f"  lenlocked(skip)={skipped}  (len<={locked} 的短段只接受等长替换)")
    for d in detail:
        print(f"  off={d['offset']} {d['old_bytes']}B -> {d['new_bytes']}B "
              f"conserved={d['new_bytes'] == len(d['new'].encode(charset))}")
    if not hits:
        print("WARNING: 0 replacements — no field bytes matched the table keys",
              file=sys.stderr)
        return 1
    return 0


def cmd_list(path, charset):
    raw = open(path, 'rb').read()
    payload, layers = unwrap(raw)
    ver = version_of(payload)
    print(f"# {path}")
    print(f"# format=0x{ver:02X}  payload={len(payload)}B  gzip_layers={layers}")
    print(f"# {'offset':>10} {'len':>6}  text")
    n = 0
    for off, ln, seg in iter_strings(payload):
        n += 1
        t = decode(seg, charset).replace('\n', '\\n')
        print(f"{off:>12} {ln:>6}  {t[:110]}")
    print(f"# total {n} string field(s)")


def cmd_patch(src, dst, table_path, charset):
    table = json.load(open(table_path))
    if not isinstance(table, dict):
        raise SystemExit('patch table must be a JSON object {old: new}')
    raw = open(src, 'rb').read()
    payload, layers = unwrap(raw)
    ver = version_of(payload)
    if ver != 0x0E:
        print(f"WARNING: format is 0x{ver:02X}, not 0x0E — patching anyway",
              file=sys.stderr)
    new_payload, hits, detail = patch(payload, table, charset)
    open(dst, 'wb').write(wrap(new_payload, layers))
    print(f"replacements applied: {hits} -> {dst} "
          f"({len(wrap(new_payload, layers))} bytes)")
    for d in detail:
        ok = d['new_bytes'] == len(d['new'].encode(charset))
        print(f"  off={d['offset']} {d['old_bytes']}B -> {d['new_bytes']}B "
              f"conserved={ok}  {d['old'][:40]!r} -> {d['new'][:40]!r}")
    if hits == 0:
        print("WARNING: 0 replacements — the table keys do not match any field "
              "under this charset. Try -s cp1250 / cp1251.", file=sys.stderr)
        return 1
    return 0


def main(argv):
    if len(argv) < 2 or argv[1] in ('-h', '--help'):
        print(__doc__)
        return 2
    cmd = argv[1]
    args = [a for a in argv[2:] if not a.startswith('-')]
    charset = 'utf-8'
    for i, a in enumerate(argv):
        if a == '-s' and i + 1 < len(argv):
            charset = argv[i + 1]
    if cmd == 'list':
        cmd_list(args[0], charset)
        return 0
    if cmd == 'index':
        return cmd_index(args[0], charset)
    if cmd == 'patch-hex':
        return cmd_patch_hex(args[0], args[1], args[2], charset)
    if cmd == 'patch':
        return cmd_patch(args[0], args[1], args[2], charset)
    print(f"unknown command {cmd}", file=sys.stderr)
    return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv))
