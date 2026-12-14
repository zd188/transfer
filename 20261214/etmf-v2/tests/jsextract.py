"""从基线 index.html 中提取 JS 常量/函数源码，供一致性测试使用（只读）。"""
import os, json, re, shutil, subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_HTML = os.path.normpath(os.path.join(HERE, '..', '..', 'claude-refactor-package', 'CURRENT_CODE', 'web', 'index.html'))


def baseline_html_path():
    return os.environ.get('ETMF_BASELINE_HTML', DEFAULT_HTML)


def load_html():
    p = baseline_html_path()
    if not os.path.exists(p):
        return None
    with open(p, encoding='utf-8') as f:
        return f.read()


def _match_bracket(src, start, open_ch, close_ch):
    """从 start（指向 open_ch）开始找匹配的结束位置；跳过字符串字面量。"""
    depth, i, n = 0, start, len(src)
    quote = None
    while i < n:
        c = src[i]
        if quote:
            if c == '\\':
                i += 2
                continue
            if c == quote:
                quote = None
        elif c in '"\'`':
            quote = c
        elif c == open_ch:
            depth += 1
        elif c == close_ch:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise ValueError('unbalanced')


def extract_const(src, name):
    m = re.search(r'const\s+' + re.escape(name) + r'\s*=\s*', src)
    if not m:
        raise KeyError(name)
    i = m.end()
    open_ch = src[i]
    close_ch = {'[': ']', '{': '}'}[open_ch]
    j = _match_bracket(src, i, open_ch, close_ch)
    return src[i:j + 1]


def extract_function(src, name):
    m = re.search(r'\bfunction\s+' + re.escape(name) + r'\s*\(', src)
    if not m:
        raise KeyError(name)
    i = src.index('{', m.end())
    # 函数体里只有成对的 {}（含正则量词 {1,2}），朴素计数即可
    depth = 0
    for j in range(i, len(src)):
        if src[j] == '{':
            depth += 1
        elif src[j] == '}':
            depth -= 1
            if depth == 0:
                return src[m.start():j + 1]
    raise ValueError('unbalanced function ' + name)


def node_available():
    return shutil.which('node') is not None


def run_node(script):
    r = subprocess.run(['node', '-e', script], capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError(r.stderr)
    return json.loads(r.stdout)
