#!/usr/bin/env python3
r"""证明：这批地图里的「外文」按严格 UTF-8 读会被读成俄文，按原始字节重解码才是中文。

用法：
  python3 gbk-proof.py /path/to/x.h3m

输出三行：严格读法下的字符类别计数、被记成西里尔的字符的 UTF-8 首字节、
按 GBK 重解码后的真实文本。
"""
import json
import re
import subprocess
import sys

TOOL = '/home/nick/workspace/h3m-i18n/mapgen-research/h3mtxt-src/verify/h3mtxt'
# JSONC 的 // 注释只在引号外才是注释：两个分支，先吃掉整段字符串。
JUNK = re.compile(r'("(?:[^"\\]|\\.)*")|//[^\n]*')


def load(path):
    raw = subprocess.run([TOOL, path, '/dev/stdout'], capture_output=True).stdout
    txt = raw.decode('utf-8', 'surrogateescape')
    return json.loads(JUNK.sub(lambda m: m.group(1) or '', txt), strict=False)


def main():
    tree = load(sys.argv[1])
    s = tree['timed_events'][0]['message']
    cyr = [c for c in s if '\u0400' <= c <= '\u04ff']
    ideo = [c for c in s if '\u4e00' <= c <= '\u9fff']
    lone = [c for c in s if '\udc80' <= c <= '\udcff']
    print('STRICT 读法下 —— 西里尔 %d 个, 表意 %d 个, 孤立低代理 %d 个（总长 %d）'
          % (len(cyr), len(ideo), len(lone), len(s)))
    print('被记成俄文的前 12 个字符:', [hex(ord(c)) for c in cyr[:12]])
    print('它们的 UTF-8 首字节:', [hex(c.encode('utf-8')[0]) for c in cyr[:6]])
    print('按 GBK 重解码后:', s.encode('utf-8', 'surrogateescape').decode('gbk', 'replace'))


if __name__ == '__main__':
    main()
