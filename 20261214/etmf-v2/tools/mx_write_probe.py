#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MxsDoc 写接口探测（阶段 3 前置）：在根目录下建一个临时测试文件夹，测完全部删除。

测：建文件夹、上传、同名再上传（替换）、文件信息、下载链接与下载、重命名、删除。
只输出字段结构、状态和耗时，不输出授权码、密码或文件内容。

用管理员自己的账号运行（只读服务账号没有写权限）：
  python3 /opt/etmf/app/tools/mx_write_probe.py --account zhangdie@tgrx.local
"""
import argparse
import getpass
import json
import os
import ssl
import sys
import time
import urllib.request
import uuid

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'server'))
from etmf.config import Config  # noqa: E402
from etmf.mxsdoc import MxClient, MxError, encode_password  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mx_probe import shape  # noqa: E402


def multipart_with_file(fields, file_field, filename, data):
    b = '----etmf' + uuid.uuid4().hex
    out = []
    for k, v in fields.items():
        out.append(('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (b, k, v)).encode('utf-8'))
    out.append(('--%s\r\nContent-Disposition: form-data; name="%s"; filename="%s"\r\n'
                'Content-Type: application/octet-stream\r\n\r\n' % (b, file_field, filename)).encode('utf-8'))
    out.append(data + b'\r\n')
    out.append(('--%s--\r\n' % b).encode('utf-8'))
    return b''.join(out), 'multipart/form-data; boundary=' + b


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--account', required=True)
    a = ap.parse_args()
    cfg = Config.from_env()
    mx = MxClient(cfg)
    root = cfg.root_path.rstrip('/')
    pwd = getpass.getpass('MxsDoc 密码（%s）：' % a.account)
    r = mx.post('/DocSystem/Bussiness/getAuthCode.do', {'userName': a.account, 'pwd': encode_password(pwd), 'type': 1})
    pwd = None
    if r.get('status') != 'ok':
        print('登录失败：%s' % r.get('msgInfo'))
        return 1
    code = str(r['data'])
    repo = cfg.mx_repos_id
    tdir = 'ZZ-eTMF接口测试-可删除-%s' % time.strftime('%Y%m%d%H%M%S')
    tpath = root + '/' + tdir
    out = {'test_dir': tpath}

    def step(name, path, fields):
        t0 = time.time()
        res = mx.post(path, dict(fields, reposId=repo, authCode=code))
        out[name] = {'ms': int((time.time() - t0) * 1000), 'status': res.get('status'),
                     'msgInfo': res.get('msgInfo'), 'shape': shape(res)}
        return res

    def upload(name, content, commit):
        body, ctype = multipart_with_file({'authCode': code, 'reposId': repo, 'path': tpath, 'name': 'probe.txt',
                                           'size': len(content), 'type': 1, 'commitMsg': commit},
                                          'uploadFile', 'probe.txt', content)
        req = urllib.request.Request(mx.url('/DocSystem/Doc/uploadDocRS.do'), data=body, method='POST',
                                     headers={'Content-Type': ctype, 'Accept': 'application/json'})
        t0 = time.time()
        with mx.opener.open(req, timeout=60) as resp:
            res = json.loads(resp.read().decode('utf-8', 'replace'))
        d = res.get('data')
        out[name] = {'ms': int((time.time() - t0) * 1000), 'status': res.get('status'), 'msgInfo': res.get('msgInfo'),
                     'shape': shape(res),
                     'data_id_fields': {k: type(d.get(k)).__name__ for k in ('docId', 'id', 'fileId', 'vid')
                                        if isinstance(d, dict) and k in d}}
        return res

    def list_item(name):
        res = mx.post('/DocSystem/Repos/getSubDocListRS.do', {'reposId': repo, 'path': tpath, 'authCode': code})
        item = next((x for x in res.get('data') or [] if x.get('name') == name), None)
        return item

    leftover = True
    try:
        step('addDir', '/DocSystem/Doc/addDocRS.do', {'path': root, 'name': tdir, 'type': 2})
        step('addDir_again_same_name', '/DocSystem/Doc/addDocRS.do', {'path': root, 'name': tdir, 'type': 2})
        upload('upload_1', b'etmf probe v1\n', 'probe v1')
        it1 = list_item('probe.txt')
        out['list_file_item'] = {'keys': sorted(it1.keys()) if it1 else None, 'shape': shape(it1) if it1 else None}
        upload('upload_2_same_name', b'etmf probe version two\n', 'probe v2')
        it2 = list_item('probe.txt')
        if it1 and it2:
            out['same_name_upload_effect'] = {
                'docId_same': it1.get('docId') == it2.get('docId'), 'size_before': it1.get('size'),
                'size_after': it2.get('size'), 'latestEditTime_changed': it1.get('latestEditTime') != it2.get('latestEditTime'),
                'files_with_that_name': sum(1 for x in (mx.post('/DocSystem/Repos/getSubDocListRS.do',
                                            {'reposId': repo, 'path': tpath, 'authCode': code}).get('data') or [])
                                            if x.get('name', '').startswith('probe'))}
        step('getDocRS', '/DocSystem/Doc/getDocRS.do', {'path': tpath + '/', 'name': 'probe.txt'})
        lk = step('getDocFileLinkRS', '/DocSystem/Doc/getDocFileLinkRS.do', {'path': tpath + '/', 'name': 'probe.txt',
                                                                             'urlStyle': 'REST'})
        if lk.get('status') == 'ok' and isinstance(lk.get('data'), str):
            rel = lk['data'] if lk['data'].startswith('/') else '/' + lk['data']
            out['getDocFileLinkRS']['link_relative'] = not lk['data'].startswith('http')
            try:
                t0 = time.time()
                with mx.opener.open(urllib.request.Request(mx.url(rel) if not lk['data'].startswith('http') else lk['data']),
                                    timeout=60) as resp:
                    body = resp.read()
                    out['download'] = {'ms': int((time.time() - t0) * 1000), 'http': resp.status,
                                       'bytes': len(body), 'matches_v2': body == b'etmf probe version two\n',
                                       'content_type': resp.headers.get('Content-Type'),
                                       'content_disposition': bool(resp.headers.get('Content-Disposition'))}
            except Exception as e:
                out['download'] = {'error': str(e)[:200]}
            # 链接能用几次（是否一次性）
            try:
                with mx.opener.open(urllib.request.Request(mx.url(rel)), timeout=60) as resp:
                    out['download_second_time'] = {'http': resp.status, 'bytes': len(resp.read())}
            except Exception as e:
                out['download_second_time'] = {'error': str(e)[:200]}
        step('rename', '/DocSystem/Doc/renameDoc.do', {'path': tpath + '/', 'name': 'probe.txt',
                                                       'dstName': 'probe-renamed.txt', 'type': 1})
        out['rename']['renamed_visible'] = list_item('probe-renamed.txt') is not None
        step('deleteFile', '/DocSystem/Doc/deleteDocRS.do', {'path': tpath + '/', 'name': 'probe-renamed.txt', 'type': 1})
        step('deleteFile_again', '/DocSystem/Doc/deleteDocRS.do', {'path': tpath + '/', 'name': 'probe-renamed.txt', 'type': 1})
        d = step('deleteDir', '/DocSystem/Doc/deleteDocRS.do', {'path': root + '/', 'name': tdir, 'type': 2})
        leftover = d.get('status') != 'ok'
    finally:
        if leftover:
            mx.post('/DocSystem/Doc/deleteDocRS.do', {'reposId': repo, 'authCode': code, 'path': tpath + '/',
                                                      'name': 'probe.txt', 'type': 1})
            mx.post('/DocSystem/Doc/deleteDocRS.do', {'reposId': repo, 'authCode': code, 'path': tpath + '/',
                                                      'name': 'probe-renamed.txt', 'type': 1})
            d = mx.post('/DocSystem/Doc/deleteDocRS.do', {'reposId': repo, 'authCode': code, 'path': root + '/',
                                                          'name': tdir, 'type': 2})
            out['cleanup'] = 'ok' if d.get('status') == 'ok' else '⚠ 请在 MxsDoc 网页上手动删除文件夹 ' + tpath
        else:
            out['cleanup'] = 'ok'
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except MxError as e:
        print('MxsDoc 调用失败：%s（%s）' % (e.message, e.kind))
        sys.exit(2)
