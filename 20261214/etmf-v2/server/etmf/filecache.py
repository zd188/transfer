"""文件内容的磁盘缓存（服务端，所有人共用）。

为什么：MxsDoc 在外网，每次打开文件都要从外网整份传过来，大文件很慢。打开过一次（或刚通过 eTMF 上传）的文件
在 eTMF 服务器上留一份，之后任何人再打开都从局域网直接读，并且支持断点/分段读取（PDF 可以边下边看）。

- 缓存键 = 目录 + 文件名 + 大小 + MxsDoc 修改时间：文件被替换、在 MxsDoc 网页上改过，键就变了，不会读到旧内容。
- 总大小超过上限时删除最久没用过的文件。上限 0 = 关闭缓存。
- 缓存只是副本，随时可以整个删掉（rm -rf），不影响任何数据。
"""
import hashlib
import os
import shutil
import tempfile
import threading
import time


class FileCache:
    def __init__(self, directory, max_mb):
        self.dir = directory
        self.max_bytes = int(max(0, max_mb) * 1024 * 1024)
        self.enabled = bool(directory and self.max_bytes > 0)
        self._lock = threading.Lock()
        self._total = None              # 当前总大小（懒加载：第一次用时扫描一次目录）
        self.stats = {'hits': 0, 'misses': 0, 'stored': 0, 'evicted': 0}

    @staticmethod
    def key(dir_path, name, size, mtime):
        raw = '\x00'.join((dir_path, name, str(size), str(mtime)))
        return hashlib.sha256(raw.encode('utf-8')).hexdigest()

    def _path(self, key):
        return os.path.join(self.dir, key[:2], key)

    def max_file_bytes(self):
        return self.max_bytes // 4         # 单个文件最多占缓存的 1/4，避免一个超大文件把其它全挤掉

    def get(self, key):
        """命中返回文件路径（并刷新“最近使用”时间），否则 None。"""
        if not self.enabled:
            return None
        p = self._path(key)
        try:
            os.utime(p)
        except OSError:
            self.stats['misses'] += 1
            return None
        self.stats['hits'] += 1
        return p

    def writer(self, key, expected_size):
        if not self.enabled or expected_size is None or expected_size > self.max_file_bytes():
            return None
        try:
            os.makedirs(os.path.join(self.dir, 'tmp'), exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=os.path.join(self.dir, 'tmp'))
        except OSError:
            return None
        return _Writer(self, key, os.fdopen(fd, 'wb'), tmp, expected_size)

    def put_file(self, key, src, size):
        """把已经在本机的文件（例如刚上传的临时文件）放进缓存。失败不报错：缓存只是加速。"""
        w = self.writer(key, size)
        if w is None:
            return False
        try:
            with open(src, 'rb') as f:
                shutil.copyfileobj(f, w.f, 1024 * 1024)
            w.n = size
            return w.commit()
        except OSError:
            w.abort()
            return False

    def _committed(self, key, tmp, size):
        dst = self._path(key)
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            os.replace(tmp, dst)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            return False
        self.stats['stored'] += 1
        with self._lock:
            if self._total is None:
                self._total = self._scan_total()
            else:
                self._total += size
            over = self._total > self.max_bytes
        if over:
            self.evict()
        return True

    def _entries(self):
        out = []
        try:
            subs = os.listdir(self.dir)
        except OSError:
            return out
        for d in subs:
            if len(d) != 2:
                continue
            base = os.path.join(self.dir, d)
            try:
                for n in os.listdir(base):
                    p = os.path.join(base, n)
                    try:
                        st = os.stat(p)
                    except OSError:
                        continue
                    out.append((st.st_mtime, st.st_size, p))
            except OSError:
                continue
        return out

    def _scan_total(self):
        return sum(s for _, s, _ in self._entries())

    def evict(self):
        """删除最久没用过的文件，直到总大小降到上限的 80%。顺带清理 1 小时前没写完的临时文件。"""
        with self._lock:
            entries = sorted(self._entries())
            total = sum(s for _, s, _ in entries)
            target = int(self.max_bytes * 0.8)
            for _, size, p in entries:
                if total <= target:
                    break
                try:
                    os.unlink(p)
                    total -= size
                    self.stats['evicted'] += 1
                except OSError:
                    pass
            self._total = total
            tmpdir = os.path.join(self.dir, 'tmp')
            try:
                for n in os.listdir(tmpdir):
                    p = os.path.join(tmpdir, n)
                    try:
                        if os.stat(p).st_mtime < time.time() - 3600:
                            os.unlink(p)
                    except OSError:
                        pass
            except OSError:
                pass

    def info(self):
        with self._lock:
            if self._total is None and self.enabled:
                self._total = self._scan_total()
            return dict(self.stats, enabled=self.enabled, dir=self.dir, max_mb=self.max_bytes // (1024 * 1024),
                        used_mb=round((self._total or 0) / 1024 / 1024, 1))


class _Writer:
    """边从 MxsDoc 下载边写缓存；只有完整收到（字节数等于文件大小）才放进缓存。"""

    def __init__(self, cache, key, f, tmp, expected):
        self.cache, self.key, self.f, self.tmp, self.expected = cache, key, f, tmp, expected
        self.n = 0
        self.failed = False

    def write(self, b):
        if self.failed:
            return
        try:
            self.f.write(b)
            self.n += len(b)
        except OSError:                  # 磁盘满等：放弃缓存，不影响下载本身
            self.failed = True

    def commit(self):
        try:
            self.f.close()
        except OSError:
            self.failed = True
        if self.failed or self.n != self.expected:
            self._unlink()
            return False
        return self.cache._committed(self.key, self.tmp, self.n)

    def abort(self):
        try:
            self.f.close()
        except OSError:
            pass
        self._unlink()

    def _unlink(self):
        try:
            os.unlink(self.tmp)
        except OSError:
            pass
