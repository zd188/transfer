#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SQLite 在线备份（标准库，不需要 sqlite3 命令行；WAL 模式下不阻塞服务）。

用法：
  # 备份新库到备份目录，保留 14 天（systemd 定时器每天调用）
  python3 etmf_backup.py --src /opt/etmf/data/etmf2.db --dir /opt/etmf/backup --prefix etmf2 --keep-days 14
  # 备份到指定文件（迁移前备份旧库）
  python3 etmf_backup.py --src /opt/etmf/data/etmf.db --dst /opt/etmf/backup/legacy-2026-12-20.db

备份流程：只读打开源库 → backup() 写到临时文件 → integrity_check → 原子改名。失败时不留半成品。
"""
import argparse
import glob
import hashlib
import os
import sqlite3
import sys
import time


def backup(src, dst):
    if not os.path.exists(src):
        raise SystemExit('源库不存在：%s' % src)
    if os.path.exists(dst):
        raise SystemExit('目标文件已存在，拒绝覆盖：%s' % dst)
    os.makedirs(os.path.dirname(os.path.abspath(dst)) or '.', exist_ok=True)
    tmp = dst + '.partial'
    if os.path.exists(tmp):
        os.remove(tmp)
    s = sqlite3.connect('file:%s?mode=ro' % os.path.abspath(src), uri=True, timeout=30)
    d = sqlite3.connect(tmp)
    try:
        s.backup(d, pages=1024, sleep=0.01)
        d.execute('PRAGMA journal_mode=DELETE')       # 备份文件是单个自包含文件
        ok = d.execute('PRAGMA integrity_check').fetchone()[0]
        if ok != 'ok':
            raise RuntimeError('备份文件完整性检查失败：%s' % ok)
    except BaseException:
        d.close()
        s.close()
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    d.close()
    s.close()
    os.replace(tmp, dst)
    os.chmod(dst, 0o640)
    h = hashlib.sha256()
    with open(dst, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return os.path.getsize(dst), h.hexdigest()


def prune(directory, prefix, keep_days):
    cutoff = time.time() - keep_days * 86400
    removed = []
    for p in sorted(glob.glob(os.path.join(directory, prefix + '-*.db'))):
        if os.path.getmtime(p) < cutoff:
            os.remove(p)
            removed.append(p)
    return removed


def main(argv=None):
    ap = argparse.ArgumentParser(description='eTMF SQLite 在线备份')
    ap.add_argument('--src', required=True)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument('--dst', help='备份到这个文件')
    g.add_argument('--dir', help='备份到这个目录，文件名 <prefix>-YYYYmmdd-HHMMSS.db')
    ap.add_argument('--prefix', default='etmf2')
    ap.add_argument('--keep-days', type=int, default=14, help='与 --dir 一起使用：删除早于 N 天的备份（0=不删）')
    a = ap.parse_args(argv)
    dst = a.dst
    if not dst:
        stem = os.path.join(a.dir, '%s-%s' % (a.prefix, time.strftime('%Y%m%d-%H%M%S')))
        dst, n = stem + '.db', 1
        while os.path.exists(dst):          # 同一秒内重复运行（手动 + 定时）时加序号，不覆盖
            dst, n = '%s-%d.db' % (stem, n), n + 1
    size, digest = backup(a.src, dst)
    print('备份完成：%s  大小 %d 字节  SHA-256 %s' % (dst, size, digest))
    if a.dir and a.keep_days > 0:
        for p in prune(a.dir, a.prefix, a.keep_days):
            print('已删除过期备份：%s' % p)


if __name__ == '__main__':
    sys.exit(main())
