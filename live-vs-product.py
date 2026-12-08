#!/usr/bin/env python3
r"""证明「这 553 张产物就是游戏里现在跑的文件」。

比对三方 md5：产物目录 / 游戏 Maps 目录的现行文件 / 安装前原件备份。
任何一方缺文件都算不相等（不静默跳过）。
"""
import hashlib
import json
import os

BASE = '/home/nick/workspace/h3m-i18n'
PROD = os.path.join(BASE, 'translated-remaining-20261208')
GAME = '/home/nick/.wine32/drive_c/GOG Games/HoMM 3 Complete/Maps'
ORIG = os.path.join(BASE, 'install-553-originals-backup-20261208-045634')


def md5(path):
    with open(path, 'rb') as fh:
        return hashlib.md5(fh.read()).hexdigest()


def main():
    maps = json.load(open(os.path.join(PROD, 'manifest.json')))['maps']
    live_same = orig_same = 0
    live_diff = []
    for name in maps:
        prod = md5(os.path.join(PROD, name))
        live_path = os.path.join(GAME, name)
        if os.path.exists(live_path) and md5(live_path) == prod:
            live_same += 1
        else:
            live_diff.append(name)
        if md5(os.path.join(ORIG, name)) == prod:
            orig_same += 1
    print('product == live Maps :', live_same, '/', len(maps), ' differ:', len(live_diff), live_diff[:5])
    print('product == pre-install ORIGINAL bytes:', orig_same, ' differ:', len(maps) - orig_same)


if __name__ == '__main__':
    main()
