#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MxsDoc 重命名接口探测：找出哪种「原生」重命名方式能被 eTMF 服务端使用。

背景：eTMF 现在调用 /DocSystem/Doc/renameDoc.do，MxsDoc 返回「用户未登录」——该接口只认 MxsDoc
网页登录会话，不认授权码。本脚本在根目录下建一个临时测试文件夹，依次尝试：

  0  copyDocRS.do isMove=1        （授权码，MxsDoc 开放接口文档第 6 条，首选）
  A  renameDocRS.do               （授权码，RS 开放接口）
  B  moveDocRS.do                 （授权码，同目录 move = 改名）
  C  renameDoc.do?authCode=...    （授权码放在网址参数里）
  F  copyDocRS.do 文件夹改名

每一步之后读目录确认文件名是否真的变了。测完删除测试文件夹。
只输出接口状态、提示信息和耗时，不输出授权码、密码、Cookie 值。

用管理员自己的账号运行（只读服务账号没有写权限）：
  python3 /opt/etmf/app/tools/mx_rename_probe.py --account zhangdie@tgrx.local
"""
import argparse
import getpass
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'server'))
from etmf.config import Config  # noqa: E402
from etmf.mxsdoc import MxClient, MxError, encode_multipart  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--account', required=True)
    a = ap.parse_args()
    cfg = Config.from_env()
    mx = MxClient(cfg)
    root = cfg.root_path.rstrip('/')
    pwd = getpass.getpass('MxsDoc 密码（%s）：' % a.account)
    code = mx.get_auth_code(a.account, pwd)
    pwd = None
    repo = cfg.mx_repos_id
    tdir = 'ZZ-eTMF改名测试-可删除-%s' % time.strftime('%Y%m%d%H%M%S')
    tpath = root + '/' + tdir
    out = {'test_dir': tpath}

    def names(path=tpath):
        res = mx.post('/DocSystem/Repos/getSubDocListRS.do', {'reposId': repo, 'path': path, 'authCode': code})
        return [x.get('name') for x in res.get('data') or []]

    def upload(name):
        data = b'etmf rename probe\n'
        b = '----etmf' + uuid.uuid4().hex
        parts = [('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (b, k, v)).encode('utf-8')
                 for k, v in {'authCode': code, 'reposId': repo, 'path': tpath, 'name': name, 'size': len(data),
                              'type': 1, 'commitMsg': 'rename probe'}.items()]
        parts.append(('--%s\r\nContent-Disposition: form-data; name="uploadFile"; filename="%s"\r\n'
                      'Content-Type: application/octet-stream\r\n\r\n' % (b, name)).encode('utf-8'))
        parts.append(data + ('\r\n--%s--\r\n' % b).encode('utf-8'))
        req = urllib.request.Request(mx.url('/DocSystem/Doc/uploadDocRS.do'), data=b''.join(parts), method='POST',
                                     headers={'Content-Type': 'multipart/form-data; boundary=' + b})
        with mx.opener.open(req, timeout=60) as r:
            return json.loads(r.read().decode('utf-8', 'replace')).get('status')

    def raw_post(opener, path, fields, query=None):
        url = mx.url(path) + ('?' + urllib.parse.urlencode(query) if query else '')
        body, ctype = encode_multipart(fields)
        t0 = time.time()
        try:
            with opener.open(urllib.request.Request(url, data=body, method='POST',
                                                    headers={'Content-Type': ctype, 'Accept': 'application/json'}),
                             timeout=60) as r:
                text = r.read().decode('utf-8', 'replace')
                http_status = r.status
        except urllib.error.HTTPError as e:
            return {'http': e.code, 'ms': int((time.time() - t0) * 1000)}
        except Exception as e:
            return {'error': '%s: %s' % (type(e).__name__, str(e)[:150])}
        res = {'http': http_status, 'ms': int((time.time() - t0) * 1000)}
        try:
            j = json.loads(text)
            res.update(status=j.get('status'), msgInfo=j.get('msgInfo'))
        except ValueError:
            res['not_json'] = text[:120]
        return res

    def try_rename(label, opener, path, old, new, extra=None, query=None, is_dir=False):
        fields = {'reposId': repo, 'path': tpath + '/', 'name': old, 'type': 2 if is_dir else 1,
                  'commitMsg': 'rename probe'}
        fields.update(extra or {})
        res = raw_post(opener, path, fields, query)
        now = names()
        res['renamed'] = new in now and old not in now
        out[label] = res
        return res['renamed']

    try:
        mx.post('/DocSystem/Doc/addDocRS.do', {'reposId': repo, 'path': root, 'name': tdir, 'type': 2, 'authCode': code})
        out['upload'] = upload('a.txt')
        cur = 'a.txt'
        auth = {'authCode': code}
        for label, path, extra, query in (
                ('0_copyDocRS_isMove', '/DocSystem/Doc/copyDocRS.do',
                 dict(auth, srcPath=tpath + '/', srcName=cur, dstPath=tpath + '/', dstName='b.txt', isMove=1), None),
                ('0b_copyDocRS_isMove_noslash', '/DocSystem/Doc/copyDocRS.do',
                 dict(auth, srcPath=tpath, srcName=cur, dstPath=tpath, dstName='b.txt', isMove=1), None),
                ('A_renameDocRS', '/DocSystem/Doc/renameDocRS.do', dict(auth, dstName='b.txt'), None),
                ('B_moveDocRS', '/DocSystem/Doc/moveDocRS.do',
                 dict(auth, dstPath=tpath + '/', dstName='b.txt'), None),
                ('C_renameDoc_query_authCode', '/DocSystem/Doc/renameDoc.do', dict(auth, dstName='b.txt'), auth)):
            if try_rename(label, mx.opener, path, cur, 'b.txt', extra, query):
                cur = 'b.txt'
                break

        if cur == 'b.txt':
            mx.post('/DocSystem/Doc/addDocRS.do', {'reposId': repo, 'path': tpath, 'name': 'sub', 'type': 2,
                                                   'authCode': code})
            try_rename('F_copyDocRS_renameDir', mx.opener, '/DocSystem/Doc/copyDocRS.do', 'sub', 'sub2',
                       dict(auth, srcPath=tpath + '/', srcName='sub', dstPath=tpath + '/', dstName='sub2', isMove=1),
                       is_dir=True)
        out['final_names'] = names()
    finally:
        d = mx.post('/DocSystem/Doc/deleteDocRS.do', {'reposId': repo, 'authCode': code, 'path': root + '/',
                                                      'name': tdir, 'type': 2})
        out['cleanup'] = 'ok' if d.get('status') == 'ok' else '⚠ 请在 MxsDoc 网页上手动删除文件夹 ' + tpath
    ok = [k for k, v in out.items() if isinstance(v, dict) and v.get('renamed')]
    out['结论'] = ('能用的方式：' + '、'.join(ok)) if ok else '没有一种方式成功'
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except MxError as e:
        print('MxsDoc 调用失败：%s（%s）' % (e.message, e.kind))
        sys.exit(2)
