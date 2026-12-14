"""路径与中心名归一化：与 v1.27 前端同名函数逐字等价（tests/test_paths_parity.py 用 Node 对照验证）。

注意 JS 与 Python 的差异：
- JS 正则 \\s 与 String.prototype.trim 使用固定字符集（含 \\ufeff），这里显式写出，不依赖 Python 的 \\s。
"""
import re

# ECMAScript WhiteSpace + LineTerminator（即 JS 的 \s 和 trim() 去掉的字符）
JS_WS = '\t\n\v\f\r              ' \
        '    　﻿'
_WS = '[' + re.escape(JS_WS) + ']'


def js_trim(s):
    return s.strip(JS_WS)


def to_str(s):
    return '' if s is None else str(s)


def clean_quote(s):
    """cleanQuote: String(s).trim().replace(/^["'“”]+|["'“”]+$/g,'')"""
    t = js_trim(to_str(s))
    return re.sub('^["\'“”]+|["\'“”]+\\Z', '', t)


def norm_path(p):
    """Placeholder.norm: 反斜杠转 /，去掉结尾的 /。"""
    return re.sub(r'/+\Z', '', to_str(p).replace('\\', '/'))


def norm_dir_name(s):
    """normDirName"""
    t = clean_quote(s)
    t = re.sub('^' + _WS + r'*[0-9]{2}(?:\.[0-9]{1,2})*' + _WS + '+', '', t, count=1)
    t = re.sub(_WS + '+', '', t)
    t = re.sub(r'[（）()【】\[\]]', '', t)
    return t.lower()


_SITE_PREFIX = re.compile('^' + _WS + '*临床试验中心特定文件夹[（(]' + _WS + '*TMF' + _WS + '*(?:Site)?' + _WS
                          + '*[）)]?' + _WS + '*[-–—]?' + _WS + '*', re.IGNORECASE)


def strip_site_prefix(name):
    """stripSitePrefix"""
    s = clean_quote(name)
    t = _SITE_PREFIX.sub('', s, count=1)
    if not t or t == s:
        return s
    out = re.sub('[）)]' + _WS + r'*\Z', '', t, count=1)
    out = js_trim(re.sub('^[-–—' + re.escape(JS_WS) + ']+', '', out, count=1))
    return out or s


def site_match_key(name):
    """siteMatchKey"""
    s = strip_site_prefix(name)
    s = re.sub('[）)]' + _WS + r'*\Z', '', s, count=1)
    s = re.sub(_WS + '+', '', s)
    return s.lower()


def site_identity_key(name):
    """siteIdentityKey"""
    s = site_match_key(name)
    m = re.match('^' + _WS + '*site' + _WS + '*[-_]?' + _WS + r'*[0-9]+' + _WS + '*[-–—]?' + _WS + '*', s, re.IGNORECASE)
    if m:
        s = s[m.end():]
    return s


def site_num(name):
    """siteNum：site01 → 1；无编号返回 1e9"""
    m = re.search('site' + _WS + '*[-_]?' + _WS + r'*([0-9]+)', to_str(name), re.IGNORECASE)
    return int(m.group(1)) if m else 1000000000
