#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MxsDoc 接口探测（问题 Q2）：只读，不上传、不删除、不修改任何东西。

在服务器上运行，输出接口返回的「字段结构」，不输出授权码和密码：
  python3 /opt/etmf/app/tools/mx_probe.py --account 1@tgrx.local
（会提示输入密码，输入时不回显）

把屏幕输出整段发给 Claude 即可。
"""
import argparse
import getpass
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'server'))
from etmf.config import Config  # noqa: E402
from etmf.mxsdoc import MxClient, MxError, encode_password  # noqa: E402


def shape(v, depth=0):
    """只描述结构：键名、类型、长度；字符串只给长度，不给内容。"""
    if isinstance(v, dict):
        return {k: shape(x, depth + 1) for k, x in v.items()} if depth < 3 else 'dict(%d)' % len(v)
    if isinstance(v, list):
        return ['list(%d)' % len(v)] + ([shape(v[0], depth + 1)] if v else [])
    if isinstance(v, str):
        return 'str(%d)' % len(v)
    return type(v).__name__


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--account', required=True)
    ap.add_argument('--path', help='要列的目录，默认 ETMF_ROOT_PATH')
    a = ap.parse_args()
    cfg = Config.from_env()
    mx = MxClient(cfg)
    root = a.path or cfg.root_path
    pwd = getpass.getpass('MxsDoc 密码（%s）：' % a.account)
    out = {'mx_base_url': cfg.mx_base_url, 'root_path': root}

    t0 = time.time()
    raw = mx.post('/DocSystem/Bussiness/getAuthCode.do',
                  {'userName': a.account, 'pwd': encode_password(pwd), 'type': 1})
    pwd = None
    out['getAuthCode'] = {'ms': int((time.time() - t0) * 1000), 'status': raw.get('status'),
                          'msgInfo': raw.get('msgInfo'), 'shape': shape(raw)}
    if raw.get('status') != 'ok':
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 1
    code = str(raw['data'])

    t0 = time.time()
    r = mx.post('/DocSystem/Repos/getSubDocListRS.do', {'reposId': cfg.mx_repos_id, 'path': root, 'authCode': code})
    items = r.get('data') or []
    out['list_root'] = {'ms': int((time.time() - t0) * 1000), 'status': r.get('status'), 'count': len(items),
                        'type_values': sorted({x.get('type') for x in items if isinstance(x, dict)}, key=str),
                        'item_keys': sorted({k for x in items if isinstance(x, dict) for k in x}),
                        'shape': shape(r)}

    # 往下找一个文件，看文件条目和 getDocRS 的字段（是否带 remark、docId 字段名）
    # 广度优先找一个文件（最多列 60 个目录），看文件条目和 getDocRS 的字段
    queue, found, path, listed = [root], None, root, 0
    while queue and not found and listed < 60:
        path = queue.pop(0)
        r = mx.post('/DocSystem/Repos/getSubDocListRS.do', {'reposId': cfg.mx_repos_id, 'path': path, 'authCode': code})
        listed += 1
        lst = r.get('data') or []
        files = [x for x in lst if x.get('type') != 2]
        if files:
            found = files[0]
            break
        queue.extend(path.rstrip('/') + '/' + x['name'] for x in lst if x.get('type') == 2)
    out['dirs_listed_to_find_file'] = listed
    if found:
        out['file_item_keys'] = sorted(found.keys())
        out['file_item_has_remark'] = bool(found.get('remark'))
        out['file_item_remark_is_etmf_meta'] = str(found.get('remark') or '').startswith('[[ETMF_META]]')
        d = mx.post('/DocSystem/Doc/getDocRS.do', {'reposId': cfg.mx_repos_id, 'path': path.rstrip('/') + '/',
                                                   'name': found['name'], 'authCode': code})
        out['getDocRS'] = {'status': d.get('status'), 'shape': shape(d)}

    # 无效授权码时的返回（用于判断「授权码过期」）
    r = mx.post('/DocSystem/Repos/getSubDocListRS.do',
                {'reposId': cfg.mx_repos_id, 'path': root, 'authCode': 'invalid-' + str(int(time.time()))})
    out['invalid_authcode'] = {'status': r.get('status'), 'msgInfo': r.get('msgInfo'), 'keys': sorted(r.keys())}
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except MxError as e:
        print('MxsDoc 调用失败：%s（%s）' % (e.message, e.kind))
        sys.exit(2)
