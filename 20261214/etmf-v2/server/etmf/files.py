"""文件：列表（顺带与 MxsDoc 对账）、信息、下载 / 预览、上传、替换、重命名、删除、元数据与审批。

- 读（列目录、文件信息、下载）用只读服务账号；写（上传、替换、重命名、删除、建目录）用操作人自己的
  MxsDoc 授权码，MxsDoc 日志里记录的是真人。
- 文件元数据（状态、版本、审批、历史）以 files / file_history / file_approvals 为准；返回给 v1.27 页面时
  按它原来的格式拼成 remark（[[ETMF_META]]{...}），页面的展示代码不用改。
- 每个写操作：file_ops 先登记 → 调 MxsDoc → 一个事务里写业务表 + 历史 + 审计 + revision。
  同一个 op（client_op_id）重试直接返回第一次的结果，不会重复上传或删除。
- 同名规则（决定 D11）：上传遇到同名文件 → 失败；替换 = 同名覆盖。
"""
import json
import mimetypes
import os
import shutil
import tempfile
import threading
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

from .authz import ROLES
from .fsmap import check_name, classify, join, norm_dir, require_file_scope, require_view
from .http import ApiError, Response, bad_request, forbidden, not_found
from .mxsdoc import MxError
from .projects import insert_site
from .util import dumps, now_iso

META_PREFIX = '[[ETMF_META]]'
APPROVAL_ACTIONS = ('approved', 'rejected', 'archived')
STATUS_LABEL = {'submitted': '待审批', 'approved': '已批准', 'rejected': '已驳回', 'archived': '已归档'}


def exists_error(name):
    return ApiError(409, 'exists', '文件「%s」已存在。如需更新，请在文件列表里对它使用「替换」' % name)


def role_label(conn, account, pid, is_admin=False):
    """与 v1.27 roleOfAccount 类似，但限定在该项目：项目层角色优先，其次中心 CRA，管理员无角色时显示“管理员”。"""
    if pid:
        r = conn.execute(
            "SELECT tr.role FROM trial_roles tr JOIN trial_role_projects trp ON trp.role_id=tr.id "
            "WHERE tr.account=? AND tr.status='active' AND trp.project_id=? ORDER BY tr.created_at LIMIT 1",
            (account, pid)).fetchone()
        if r:
            return r['role']
        if conn.execute("SELECT 1 FROM site_roles WHERE account=? AND project_id=? AND status='active' LIMIT 1",
                        (account, pid)).fetchone():
            return 'CRA'
    return '管理员' if is_admin else ''


def build_metas(conn, rows):
    """files 行 → v1.27 Meta 对象（含 history / approvals）。"""
    if not rows:
        return {}
    ids = [r['id'] for r in rows]
    hist, appr = {}, {}
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        q = ','.join('?' * len(chunk))
        for h in conn.execute("SELECT * FROM file_history WHERE file_id IN (%s) AND kind IN ('upload','reupload','replace') "
                              "ORDER BY at, id" % q, chunk):
            e = {'type': 'replace' if h['kind'] == 'replace' else 'upload', 'date': h['at'], 'by': h['account'],
                 'role': h['role']}
            if h['src_name']:
                e['srcName'] = h['src_name']
            hist.setdefault(h['file_id'], []).append(e)
        for a in conn.execute("SELECT * FROM file_approvals WHERE file_id IN (%s) AND action<>'submitted' "
                              "ORDER BY at, id" % q, chunk):
            appr.setdefault(a['file_id'], []).append({'by': a['account'], 'role': a['role'], 'date': a['at'],
                                                      'action': a['action'], 'comment': a['comment']})
    out = {}
    for r in rows:
        m = {
            'docId': r['mx_doc_id'], 'studyId': r['project_id'], 'siteId': r['site_id'] or '', 'layer': r['layer'],
            'cat1': r['cat1'], 'cat2': r['cat2'], 'status': r['status'], 'version': r['version_label'],
            'fdate': r['fdate'], 'history': hist.get(r['id'], []), 'approvals': appr.get(r['id'], []),
            'uploadedBy': r['uploaded_by'], 'uploadedRole': r['uploaded_role'], 'uploadDate': r['upload_date'],
            'reviewedBy': r['reviewed_by'], 'reviewDate': r['review_date'], 'reviewComment': r['review_comment'],
            'confidentiality': r['confidentiality'], 'remarks': r['remarks'], 'fileName': r['name'],
            'fileSize': r['size'], 'path': r['dir_path'], '_rv': r['row_version'], '_fid': r['id'],
        }
        if r['cat3']:
            m['cat3'] = r['cat3']
        out[r['id']] = m
    return out


def encode_meta(m):
    return META_PREFIX + json.dumps(m, ensure_ascii=False, separators=(',', ':'))


def meaningful(row):
    """v1.27 只给“经过 eTMF 处理过”的文件存元数据；纯扫描发现、未动过的文件按“无元数据 = 待审批”处理。"""
    return row['source'] != 'scan' or row['status'] != 'submitted' or row['remarks'] or row['version_label'] \
        or row['fdate'] or row['reviewed_by']


class Files:
    def __init__(self, app):
        self.app = app
        self.cfg = app.config
        self._name_locks = {}
        self._name_locks_guard = threading.Lock()
        self._rename_method = None

    @contextmanager
    def _name_lock(self, path, name):
        """同一目录同一文件名的上传/替换/重命名串行执行：两个人同时上传同名文件时，后一个一定看到“已存在”。"""
        key = path + '\x00' + name
        with self._name_locks_guard:
            lk, n = self._name_locks.get(key, (threading.Lock(), 0))
            self._name_locks[key] = (lk, n + 1)
        try:
            with lk:
                yield
        finally:
            with self._name_locks_guard:
                lk, n = self._name_locks[key]
                if n <= 1:
                    del self._name_locks[key]
                else:
                    self._name_locks[key] = (lk, n - 1)

    # ------------------------------------------------------------ 公共
    def _loc(self, req, path):
        return classify(req.conn, self.cfg.root_path, path)

    def _svc(self):
        """读操作用服务账号；未配置时退回用当前用户的授权码（不推荐，只为兼容）。"""
        return self.app.service if self.app.service.configured else None

    def _list_remote(self, req, path, fresh=False):
        try:
            svc = self._svc()
            if svc:
                return svc.list_dir(path, fresh=fresh)
            return self.app.mx.list_dir(req.session['mx_auth_code'], path)
        except MxError as e:
            raise self._mx_error(e, '读取目录失败')

    def _mx_error(self, e, what):
        if e.kind == 'auth_code':
            return ApiError(401, 'mx_reauth', 'MxsDoc 登录已过期，请重新登录 eTMF')
        if e.kind == 'network':
            return ApiError(502, 'mx_unavailable', '%s：%s' % (what, e.message))
        return ApiError(422, 'mx_fail', '%s：%s' % (what, e.message))

    def _changed(self, dir_path, sub=None):
        """eTMF 改动了 MxsDoc 上的目录：作废读目录缓存（sub=被删除/改名的子文件夹，连同其下所有目录）。"""
        self.app.service.invalidate(dir_path)
        if sub:
            self.app.service.invalidate(join(dir_path, sub), recursive=True)

    def _live(self, conn, dir_path, name):
        return conn.execute("SELECT * FROM files WHERE dir_path=? AND name=? AND deleted_at IS NULL",
                            (dir_path, name)).fetchone()

    def _bump(self, tx, pid, kind, dir_path, fid=None):
        tx.bump(pid, ['files'], kind, dir_paths=[dir_path], entity_type='file', entity_id=fid)

    # ------------------------------------------------------------ 列目录 + 对账
    def list(self, req):
        acc = self.app.access(req)
        path = norm_dir(req.q('path') or self.cfg.root_path)
        loc = self._loc(req, path)
        require_view(acc, loc)
        items = self._list_remote(req, path)
        items = self._filter(req.conn, acc, loc, items)
        if loc.in_project and loc.kind != 'root':
            self._sync_dir(req, loc, items)
            self._inject(req.conn, path, items)
        for x in items:
            x['path'] = path                         # 统一为规范化的所在目录（下载/删除/审批都按它定位）
        return items

    TREE_MAX_DIRS = 3000
    TREE_MAX_DEPTH = 4
    TREE_WORKERS = 8

    def tree(self, req):
        """一次读取一整层（项目层文件夹，或某个中心文件夹）下所有目录的列表。
        页面扫描目录树 / 仪表盘时原来每个目录发一个请求（一个项目几百个），现在每层一个请求，
        服务端用连接池并行读取 MxsDoc。返回 {dirs: {目录路径: [条目...]}}；读不到的目录不出现在结果里。"""
        acc = self.app.access(req)
        base = norm_dir(req.q('path'))
        loc = self._loc(req, base)
        require_view(acc, loc)
        if loc.kind not in ('trial', 'site'):
            raise bad_request('只能读取项目层文件夹或中心文件夹')
        svc = self._svc()
        auth = None if svc else req.session['mx_auth_code']

        def one(p):
            try:
                return svc.list_dir(p) if svc else self.app.mx.list_dir(auth, p)
            except MxError as e:
                if e.kind in ('network', 'auth_code', 'auth'):
                    raise
                return None                              # 目录不存在等：页面会对这个目录单独再读一次

        out, level, depth = {}, [base], 0
        try:
            with ThreadPoolExecutor(self.TREE_WORKERS) as ex:
                while level and depth <= self.TREE_MAX_DEPTH and len(out) < self.TREE_MAX_DIRS:
                    nxt = []
                    for p, items in zip(level, ex.map(one, level)):
                        if items is None:
                            continue
                        out[p] = items
                        nxt.extend(join(p, x['name']) for x in items if x.get('type') == 2 and x.get('name'))
                    level, depth = nxt[:self.TREE_MAX_DIRS - len(out)], depth + 1
        except MxError as e:
            raise self._mx_error(e, '读取目录失败')
        conn = req.conn
        for p, items in out.items():
            l = classify(conn, self.cfg.root_path, p)
            if any(x.get('type') != 2 for x in items) or conn.execute(
                    "SELECT 1 FROM files WHERE dir_path=? AND deleted_at IS NULL LIMIT 1", (p,)).fetchone():
                self._sync_dir(req, l, items)
                self._inject(conn, p, items)
            for x in items:
                x['path'] = p
        return {'dirs': out}

    def _filter(self, conn, acc, loc, items):
        if acc.is_admin:
            return items
        if loc.kind == 'root':
            dirs = {r['dir_name'] for r in conn.execute("SELECT id, dir_name FROM projects WHERE status='active'")
                    if acc.can_view_project(r['id'])}
            return [x for x in items if x.get('type') == 2 and x.get('name') in dirs]
        if loc.kind == 'project' and not acc.is_full(loc.project_id):
            from . import structure
            return [x for x in items if x.get('type') == 2 and x.get('name') == structure.SITE_FOLDER]
        if loc.kind == 'site_folder' and not acc.is_full(loc.project_id):
            pa = acc.projects.get(loc.project_id)
            dirs = {r['dir_name'] for r in conn.execute("SELECT id, dir_name FROM sites WHERE project_id=? AND status='active'",
                                                        (loc.project_id,)) if pa and r['id'] in pa.sites}
            return [x for x in items if x.get('type') == 2 and x.get('name') in dirs]
        return items

    def _sync_dir(self, req, loc, items):
        """MxsDoc 上的文件 ↔ files 表：新出现的登记为待审批；消失的软删除；重新出现的恢复。只在有差异时写库。"""
        conn, path = req.conn, loc.path
        remote = {x['name']: x for x in items if x.get('type') != 2 and x.get('name')}
        live = {r['name']: r for r in conn.execute("SELECT * FROM files WHERE dir_path=? AND deleted_at IS NULL", (path,))}
        need_site = loc.kind == 'site' and loc.site_id is None and remote
        to_add = [n for n in remote if n not in live]
        to_vanish = [n for n in live if n not in remote]
        to_update = [n for n in remote if n in live and self._remote_changed(live[n], remote[n])]
        if not (to_add or to_vanish or to_update or need_site):
            return
        now, acc = now_iso(), req.session['account']
        with self.app.db.write(conn, acc) as tx:
            if loc.kind == 'site' and loc.site_id is None:
                # 中心文件夹已在 MxsDoc 上、但还没被“发现”：顺带登记
                s = tx.execute("SELECT id FROM sites WHERE project_id=? AND dir_name=? AND status='active'",
                               (loc.project_id, loc.site_dir)).fetchone()
                loc.site_id = s['id'] if s else insert_site(tx, loc.project_id, loc.site_dir, now)
            live = {r['name']: r for r in tx.execute("SELECT * FROM files WHERE dir_path=? AND deleted_at IS NULL", (path,))}
            changed = False
            for name, x in remote.items():
                doc = str(x.get('docId', x.get('id', '')) or '')
                r = live.get(name)
                if r:
                    if self._remote_changed(r, x):
                        tx.execute("UPDATE files SET size=?, mx_doc_id=?, mx_modify_time=?, present_in_mx=1, "
                                   "row_version=row_version+1, updated_at=? WHERE id=?",
                                   (int(x.get('size') or 0), doc or r['mx_doc_id'], str(x.get('latestEditTime') or ''),
                                    now, r['id']))
                    continue
                old = tx.execute("SELECT * FROM files WHERE dir_path=? AND name=? AND deleted_at IS NOT NULL "
                                 "AND delete_reason='vanished' AND (mx_doc_id=? OR ?='') ORDER BY deleted_at DESC LIMIT 1",
                                 (path, name, doc, doc)).fetchone()
                if old:
                    tx.execute("UPDATE files SET deleted_at=NULL, deleted_by=NULL, delete_reason=NULL, present_in_mx=1, "
                               "size=?, row_version=row_version+1, updated_at=? WHERE id=?",
                               (int(x.get('size') or 0), now, old['id']))
                    self._hist(tx, old['id'], 'restore', 'system', '', note='MxsDoc 上重新出现')
                else:
                    cur = tx.execute(
                        "INSERT INTO files(project_id, layer, site_id, cat1, cat2, cat3, dir_path, name, mx_doc_id, size, "
                        "mx_modify_time, source, present_in_mx, created_at, updated_at, updated_by) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?, 'scan', 1, ?,?, 'system')",
                        (loc.project_id, loc.file_layer, loc.site_id if loc.file_layer == 'site' else None,
                         loc.cat1, loc.cat2, loc.cat3, path, name, doc, int(x.get('size') or 0),
                         str(x.get('latestEditTime') or ''), now, now))
                    self._hist(tx, cur.lastrowid, 'discover', 'system', '')
                changed = True
            for name, r in live.items():
                if name in remote:
                    continue
                tx.execute("UPDATE files SET deleted_at=?, deleted_by='system', delete_reason='vanished', present_in_mx=0, "
                           "row_version=row_version+1, updated_at=? WHERE id=?", (now, now, r['id']))
                self._hist(tx, r['id'], 'vanish', 'system', '', note='MxsDoc 上已不存在（可能在 MxsDoc 网页上被删除或改名）')
                changed = True
            if changed:
                self._bump(tx, loc.project_id, 'sync', path)

    @staticmethod
    def _remote_changed(row, x):
        doc = str(x.get('docId', x.get('id', '')) or '')
        return (int(x.get('size') or 0) != row['size'] or (doc and doc != row['mx_doc_id'])
                or str(x.get('latestEditTime') or '') != row['mx_modify_time'] or row['present_in_mx'] != 1)

    def _inject(self, conn, path, items):
        rows = conn.execute("SELECT * FROM files WHERE dir_path=? AND deleted_at IS NULL", (path,)).fetchall()
        by_name = {r['name']: r for r in rows}
        metas = build_metas(conn, [r for r in rows if meaningful(r)])
        for x in items:
            r = by_name.get(x.get('name')) if x.get('type') != 2 else None
            if r is not None:
                x['etmfFileId'] = r['id']
                x['etmfRv'] = r['row_version']           # 没有元数据的文件审批时也要带版本号
                if r['id'] in metas:
                    x['remark'] = encode_meta(metas[r['id']])

    # ------------------------------------------------------------ 文件信息 / 下载
    def info(self, req):
        acc = self.app.access(req)
        path = norm_dir(req.q('path'))
        name = check_name(req.q('name'))
        loc = self._loc(req, path)
        require_view(acc, loc)
        try:
            svc = self._svc()
            d = svc.get_doc(path, name) if svc else self.app.mx.get_doc(req.session['mx_auth_code'], path, name)
        except MxError as e:
            raise self._mx_error(e, '读取文件信息失败')
        if not d:
            raise not_found('文件不存在')
        r = self._live(req.conn, path, name)
        if r is not None:
            d['etmfFileId'] = r['id']
            d['etmfRv'] = r['row_version']
            if meaningful(r):
                d['remark'] = encode_meta(build_metas(req.conn, [r])[r['id']])
        return d

    def _remote_item(self, req, path, name):
        """从（有 30 秒缓存的）目录列表里找文件条目，用来算文件缓存键。找不到返回 None（不缓存，照常下载）。"""
        try:
            return next((x for x in self._list_remote(req, path) if x.get('name') == name and x.get('type') != 2), None)
        except ApiError:
            return None

    def _cache_key(self, path, name, item):
        if item is None or not self.app.filecache.enabled:
            return None
        size, mtime = item.get('size'), item.get('latestEditTime')
        if size is None or mtime in (None, ''):
            return None
        return self.app.filecache.key(path, name, int(size), mtime)

    def download(self, req):
        acc = self.app.access(req)
        path = norm_dir(req.q('path'))
        name = check_name(req.q('name'))
        purpose = req.q('purpose') or 'download'
        loc = self._loc(req, path)
        require_file_scope(acc, loc)
        if purpose != 'preview' and not acc.has_perm(loc.project_id, 'download'):
            raise forbidden('当前账号在该项目没有「下载」权限')
        item = self._remote_item(req, path, name)
        key = self._cache_key(path, name, item)
        hit = self.app.filecache.get(key) if key else None
        up = None
        if hit is None:
            try:
                svc = self._svc()
                link = svc.file_link(path, name) if svc else self.app.mx.file_link(req.session['mx_auth_code'], path, name)
                up = self.app.mx.open_link(link)
            except MxError as e:
                raise self._mx_error(e, '下载失败')
        if purpose != 'preview':
            with self.app.db.write(req.conn, req.session['account']) as tx:
                tx.audit('download', '下载：%s' % join(path, name), project_id=loc.project_id, target_type='file',
                         target_id=join(path, name), ip=req.client_ip)
        disp = '%s; filename*=UTF-8\'\'%s' % ('inline' if purpose == 'preview' else 'attachment',
                                              urllib.parse.quote(name, safe=''))
        # 预览时按扩展名给出类型（MxsDoc 常返回 application/octet-stream，浏览器就不会在页面里直接显示 PDF / 图片）
        guessed = mimetypes.guess_type(name)[0]
        if hit is not None:
            return self._send_cached(req, hit, guessed or 'application/octet-stream', disp)
        length = up.headers.get('Content-Length')
        length = int(length) if length and length.isdigit() else None
        ctype = (guessed if purpose == 'preview' and guessed else None) or up.headers.get('Content-Type') \
            or 'application/octet-stream'
        w = self.app.filecache.writer(key, length) if key and length is not None and \
            length == int(item.get('size') or -1) else None

        def gen():
            done = False
            try:
                while True:
                    b = up.read(256 * 1024)
                    if not b:
                        done = True
                        break
                    if w is not None:
                        w.write(b)
                    yield b
            finally:
                if w is not None:
                    w.commit() if done else w.abort()
        return Response(stream=gen(), length=length, content_type=ctype,
                        headers=[('Content-Disposition', disp), ('Cache-Control', 'private, no-store')], on_close=up.close)

    def _send_cached(self, req, fpath, ctype, disp):
        """从本机缓存发送，支持 Range（浏览器的 PDF 查看器可以按需分段读取，大 PDF 先显示前几页）。"""
        size = os.path.getsize(fpath)
        start, end, status = 0, size - 1, 200
        rng = (req.headers.get('Range') or '').strip()
        if rng.startswith('bytes=') and ',' not in rng and size > 0:
            a, _, b = rng[6:].partition('-')
            try:
                if a == '':
                    start = max(0, size - int(b))
                else:
                    start = int(a)
                    end = min(int(b), size - 1) if b else size - 1
            except ValueError:
                start, end = 0, size - 1
            else:
                if start > end or start >= size:
                    return Response({'ok': False, 'error': {'code': 'range', 'message': '请求的范围无效'}}, status=416,
                                    headers=[('Content-Range', 'bytes */%d' % size)])
                status = 206
        f = open(fpath, 'rb')
        f.seek(start)
        remaining = end - start + 1

        def gen():
            left = remaining
            while left > 0:
                b = f.read(min(256 * 1024, left))
                if not b:
                    break
                left -= len(b)
                yield b
        headers = [('Content-Disposition', disp), ('Accept-Ranges', 'bytes'), ('Cache-Control', 'private, no-store')]
        if status == 206:
            headers.append(('Content-Range', 'bytes %d-%d/%d' % (start, end, size)))
        return Response(stream=gen(), length=remaining, content_type=ctype, status=status, headers=headers,
                        on_close=f.close)

    # ------------------------------------------------------------ 幂等登记
    def _op_begin(self, req, kind, loc, name, new_name=None, op_key=False):
        op = op_key if op_key is not False else ((req.q('op') or req.headers.get('X-Client-Op') or '').strip()[:80] or None)
        conn = req.conn
        if op:
            r = conn.execute("SELECT * FROM file_ops WHERE client_op_id=?", (op,)).fetchone()
            if r is not None:
                if r['state'] == 'committed':
                    return op, r
                if r['state'] in ('started', 'mx_ok'):
                    raise ApiError(409, 'in_progress', '同一个操作正在进行中，请稍候刷新查看结果')
                # mx_failed / commit_failed：允许用同一个 op 重试
                with self.app.db.write(conn, req.session['account']) as tx:
                    tx.execute("UPDATE file_ops SET state='started', error=NULL, started_at=?, finished_at=NULL WHERE id=?",
                               (now_iso(), r['id']))
                return op, None
        with self.app.db.write(conn, req.session['account']) as tx:
            tx.execute("INSERT INTO file_ops(client_op_id, kind, account, project_id, dir_path, name, new_name, state, "
                       "started_at) VALUES(?,?,?,?,?,?,?, 'started', ?)",
                       (op, kind, req.session['account'], loc.project_id, loc.path, name, new_name, now_iso()))
        return op, None

    def _op_state(self, req, op_key, state, error=None, file_id=None, tx=None):
        sql = ("UPDATE file_ops SET state=?, error=?, file_id=COALESCE(?, file_id), finished_at=? "
               "WHERE id=(SELECT id FROM file_ops WHERE account=? AND (client_op_id=? OR (? IS NULL AND client_op_id IS NULL)) "
               "ORDER BY id DESC LIMIT 1)")
        args = (state, error, file_id, now_iso(), req.session['account'], op_key, op_key)
        if tx is not None:
            tx.execute(sql, args)
        else:
            with self.app.db.write(req.conn, req.session['account']) as t:
                t.execute(sql, args)

    def _hist(self, tx, fid, kind, account, role, **kw):
        tx.execute("INSERT INTO file_history(file_id, kind, replace_no, src_name, old_name, new_name, account, role, at, note) "
                   "VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (fid, kind, kw.get('replace_no'), kw.get('src_name'), kw.get('old_name'), kw.get('new_name'),
                    account, role, now_iso(), kw.get('note', '')))

    # ------------------------------------------------------------ 上传 / 替换
    def upload(self, req):
        acc = self.app.access(req)
        path = norm_dir(req.q('path'))
        name = check_name(req.q('name'))
        mode = req.q('mode') or 'new'
        if mode not in ('new', 'replace'):
            raise bad_request('mode 只能是 new 或 replace')
        src_name = (req.q('src') or '')[:200]
        loc = self._loc(req, path)
        require_file_scope(acc, loc)
        perm = 'replace' if mode == 'replace' else 'upload'
        acc.require_perm(loc.project_id, perm)
        conn, account = req.conn, req.session['account']
        op, done = self._op_begin(req, mode if mode == 'replace' else 'upload', loc, name)
        if done is not None:
            with open(os.devnull, 'wb') as sink:
                req.save_body_to(sink, self.cfg.max_upload_mb * 1024 * 1024)
            return self._file_result(conn, done['file_id'])
        with self._name_lock(path, name):
            return self._upload_locked(req, acc, loc, path, name, mode, src_name, op)

    def _upload_locked(self, req, acc, loc, path, name, mode, src_name, op):
        conn, account = req.conn, req.session['account']
        tmpdir = tempfile.mkdtemp(prefix='etmf-up-')
        try:
            limit = self.cfg.max_upload_mb * 1024 * 1024
            free = shutil.disk_usage(tmpdir).free
            try:
                want = int(req.headers.get('Content-Length') or '0')
            except ValueError:
                want = 0
            if want and free < want * 2 + 200 * 1024 * 1024:
                raise ApiError(507, 'disk_full', '服务器磁盘空间不足，请联系管理员')
            tmp = os.path.join(tmpdir, 'upload.bin')
            with open(tmp, 'wb') as f:
                size = req.save_body_to(f, limit)
            # 同名判断以 MxsDoc 实时目录为准（决定 D11）
            remote = {x.get('name'): x for x in self._list_remote(req, path, fresh=True) if x.get('type') != 2}
            if mode == 'new' and name in remote:
                self._op_state(req, op, 'mx_failed', '同名文件已存在')
                raise exists_error(name)
            if mode == 'replace' and name not in remote:
                self._op_state(req, op, 'mx_failed', '要替换的文件不存在')
                raise not_found('要替换的文件「%s」在服务器上已不存在，请刷新列表' % name)
            commit = ('替换: %s' % name) if mode == 'replace' else '[eTMF] 上传 %s' % name
            try:
                with open(tmp, 'rb') as f:
                    data = self.app.mx.upload(req.session['mx_auth_code'], path, name, f, size, commit)
            except MxError as e:
                self._changed(path)
                self._op_state(req, op, 'mx_failed', e.message)
                raise self._mx_error(e, '上传失败')
            self._changed(path)
            self._warm_cache(req, path, name, tmp, size)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        self._changed(path)
        doc = str(data.get('docId') or data.get('id') or '')
        if not doc:
            try:
                d = self.app.service.get_doc(path, name) if self._svc() else None
                doc = str((d or {}).get('docId') or (d or {}).get('id') or '')
            except MxError:
                doc = ''
        self._op_state(req, op, 'mx_ok')
        role = role_label(conn, account, loc.project_id, acc.is_admin)
        now = now_iso()
        try:
            with self.app.db.write(conn, account) as tx:
                r = tx.execute("SELECT * FROM files WHERE dir_path=? AND name=? AND deleted_at IS NULL",
                               (path, name)).fetchone()
                if mode == 'replace' and r is not None:
                    n = tx.execute("SELECT COUNT(*) FROM file_history WHERE file_id=? AND kind='replace'",
                                   (r['id'],)).fetchone()[0] + 1
                    tx.execute("UPDATE files SET status='submitted', reviewed_by='', review_date='', review_comment='', "
                               "size=?, mx_doc_id=?, present_in_mx=1, source=CASE source WHEN 'scan' THEN 'etmf' ELSE source END, "
                               "row_version=row_version+1, updated_at=?, updated_by=? WHERE id=?",
                               (size, doc or r['mx_doc_id'], now, account, r['id']))
                    if r['status'] != 'submitted':
                        tx.execute("INSERT INTO file_approvals(file_id, action, from_status, to_status, account, role, comment, at) "
                                   "VALUES(?, 'submitted', ?, 'submitted', ?, ?, '替换后重新提交', ?)",
                                   (r['id'], r['status'], account, role, now))
                    if not tx.execute("SELECT 1 FROM file_history WHERE file_id=? AND kind IN ('upload','reupload')",
                                      (r['id'],)).fetchone():
                        # 扫描发现的旧文件第一次被替换：补一条“首次上传”，时间取 MxsDoc 的修改时间，人未知
                        tx.execute("INSERT INTO file_history(file_id, kind, account, role, at, note) "
                                   "VALUES(?, 'upload', ?, '', ?, '替换前已存在于 MxsDoc')",
                                   (r['id'], r['uploaded_by'], r['upload_date'] or r['created_at']))
                    self._hist(tx, r['id'], 'replace', account, role, replace_no=n, src_name=src_name or name)
                    fid = r['id']
                    what = '替换：%s（新文件 %s），状态重置为待审批' % (join(path, name), src_name or name)
                else:
                    if r is not None:
                        # 库里有记录但 MxsDoc 上没有（被人在 MxsDoc 网页上删了）：作废旧记录，按新文件登记
                        tx.execute("UPDATE files SET deleted_at=?, deleted_by='system', delete_reason='vanished', "
                                   "present_in_mx=0, row_version=row_version+1, updated_at=? WHERE id=?", (now, now, r['id']))
                    cur = tx.execute(
                        "INSERT INTO files(project_id, layer, site_id, cat1, cat2, cat3, dir_path, name, mx_doc_id, size, "
                        "uploaded_by, uploaded_role, upload_date, source, present_in_mx, created_at, updated_at, updated_by) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?, 'etmf', 1, ?,?,?)",
                        (loc.project_id, loc.file_layer, self._site_for(tx, loc), loc.cat1, loc.cat2, loc.cat3, path,
                         name, doc, size, account, role, now, now, now, account))
                    fid = cur.lastrowid
                    self._hist(tx, fid, 'upload', account, role, src_name=src_name or None)
                    what = '上传：%s' % join(path, name)
                self._bump(tx, loc.project_id, 'replace' if mode == 'replace' else 'upload', path, fid)
                tx.audit('replace' if mode == 'replace' else 'upload', what, project_id=loc.project_id,
                         target_type='file', target_id=fid, ip=req.client_ip)
                self._op_state(req, op, 'committed', file_id=fid, tx=tx)
        except Exception as e:
            self._op_state(req, op, 'commit_failed', str(e)[:300])
            raise
        return self._file_result(conn, fid)

    def _warm_cache(self, req, path, name, tmp, size):
        """刚上传 / 替换的文件直接放进本机文件缓存：审批人第一次打开就不用再从外网 MxsDoc 下载。失败不影响上传。"""
        if not self.app.filecache.enabled or size > self.app.filecache.max_file_bytes():
            return
        try:
            item = next((x for x in self._list_remote(req, path, fresh=True)
                         if x.get('name') == name and x.get('type') != 2), None)
            key = self._cache_key(path, name, item)
            if key and int(item.get('size') or -1) == size:
                self.app.filecache.put_file(key, tmp, size)
        except Exception:
            pass

    def _site_for(self, tx, loc):
        if loc.file_layer != 'site':
            return None
        if loc.site_id:
            return loc.site_id
        s = tx.execute("SELECT id FROM sites WHERE project_id=? AND dir_name=? AND status='active'",
                       (loc.project_id, loc.site_dir)).fetchone()
        loc.site_id = s['id'] if s else insert_site(tx, loc.project_id, loc.site_dir, now_iso())
        return loc.site_id

    def _file_result(self, conn, fid):
        r = conn.execute("SELECT * FROM files WHERE id=?", (fid,)).fetchone()
        if r is None:
            return {'docId': '', 'meta': None}
        m = build_metas(conn, [r])[r['id']]
        return {'docId': r['mx_doc_id'], 'id': r['mx_doc_id'], 'etmfFileId': r['id'], 'name': r['name'],
                'remark': encode_meta(m), 'meta': m}

    # ------------------------------------------------------------ 删除
    def delete(self, req):
        acc = self.app.access(req)
        b = req.json()
        path = norm_dir(b.get('path'))
        name = check_name(b.get('name'), '名称')
        is_dir = int(b.get('type') or 1) == 2
        loc = self._loc(req, path)
        require_file_scope(acc, loc) if not is_dir else require_view(acc, loc)
        conn, account = req.conn, req.session['account']
        pid = loc.project_id
        row = None if is_dir else self._live(conn, path, name)
        status = row['status'] if row is not None else 'submitted'
        if acc.is_admin or (pid and acc.has_perm(pid, 'opApprove')):
            pass
        elif is_dir:
            raise forbidden('删除文件夹需要管理员或「操作审批」权限，请提交删除申请')
        elif not (pid and acc.is_full(pid) and acc.nav_role != 'cra' and status != 'submitted'):
            raise forbidden('待审批的文件不能直接删除，请提交删除申请' if status == 'submitted'
                            else '当前账号不能直接删除该文件，请提交删除申请')
        if is_dir and not loc.in_project and not acc.is_admin:
            raise forbidden()
        op, done = self._op_begin(req, 'delete', loc, name)
        if done is not None:
            return {'deleted': True}
        try:
            self.app.mx.delete(req.session['mx_auth_code'], path, name, is_dir)
        except MxError as e:
            self._changed(path, name if is_dir else None)
            self._op_state(req, op, 'mx_failed', e.message)
            raise self._mx_error(e, '删除失败')
        self._changed(path, name if is_dir else None)
        reason = (b.get('reason') or '')[:500]
        now = now_iso()
        with self.app.db.write(conn, account) as tx:
            if is_dir:
                full = join(path, name)
                rows = tx.execute("SELECT id FROM files WHERE (dir_path=? OR dir_path LIKE ?) AND deleted_at IS NULL",
                                  (full, full.replace('%', r'\%').replace('_', r'\_') + '/%')).fetchall()
            else:
                rows = tx.execute("SELECT id FROM files WHERE dir_path=? AND name=? AND deleted_at IS NULL",
                                  (path, name)).fetchall()
            for r in rows:
                tx.execute("UPDATE files SET deleted_at=?, deleted_by=?, delete_reason=?, present_in_mx=0, "
                           "row_version=row_version+1, updated_at=?, updated_by=? WHERE id=?",
                           (now, account, reason or 'deleted', now, account, r['id']))
                self._hist(tx, r['id'], 'delete', account, role_label(tx.conn, account, pid, acc.is_admin), note=reason)
            if pid:
                self._bump(tx, pid, 'delete', path, rows[0]['id'] if len(rows) == 1 else None)
            tx.audit('delete', '删除%s：%s%s' % ('文件夹' if is_dir else '', join(path, name),
                                              '（%s）' % reason if reason else ''),
                     project_id=pid, target_type='folder' if is_dir else 'file', target_id=join(path, name),
                     ip=req.client_ip)
            self._op_state(req, op, 'committed', tx=tx)
        return {'deleted': True, 'files': len(rows)}

    # ------------------------------------------------------------ 重命名
    def rename(self, req):
        acc = self.app.access(req)
        b = req.json()
        path = norm_dir(b.get('path'))
        name = check_name(b.get('name'), '原名称')
        new_name = check_name(b.get('new_name'), '新名称')
        is_dir = int(b.get('type') or 1) == 2
        loc = self._loc(req, path)
        if is_dir:
            if not acc.is_admin:
                raise forbidden('只有管理员可以重命名文件夹（文件夹名关系到 TMF 目录结构）')
        else:
            require_file_scope(acc, loc)
            acc.require_perm(loc.project_id, 'replace')
        if new_name == name:
            return {'renamed': False}
        remote = {x.get('name') for x in self._list_remote(req, path, fresh=True)}
        if name not in remote:
            raise not_found('「%s」在服务器上已不存在，请刷新列表' % name)
        if new_name in remote:
            raise ApiError(409, 'exists', '同一目录下已有「%s」' % new_name)
        op, done = self._op_begin(req, 'rename', loc, name, new_name)
        if done is not None:
            return {'renamed': True}
        with self._name_lock(path, new_name):
            self._rename_core(req, acc, loc, path, name, new_name, is_dir, op)
        return {'renamed': True}

    def _mx_rename(self, req, path, name, new_name, is_dir):
        """调 MxsDoc 改名。只用原生接口（用户决定）；几种方式依次尝试，调用后读实时目录确认真的改名了。
        配置 ETMF_MX_RENAME_METHOD 可固定一种；auto 时记住第一次成功的方式。"""
        fixed = self.cfg.mx_rename_method
        methods = [fixed] if fixed != 'auto' else (
            [self._rename_method] if self._rename_method else list(self.app.mx.RENAME_METHODS))
        tried = []
        for m in methods:
            try:
                self.app.mx.rename(req.session['mx_auth_code'], path, name, new_name, is_dir, method=m)
            except MxError as e:
                if e.kind == 'unsupported':
                    tried.append(e.message)
                    continue
                raise
            now = {x.get('name') for x in self._list_remote(req, path, fresh=True)}
            if new_name in now and name not in now:
                if fixed == 'auto':
                    self._rename_method = m
                return
            tried.append('%s：MxsDoc 返回成功但名称没有变化' % m)
        if self._rename_method and fixed == 'auto' and len(methods) == 1:
            self._rename_method = None              # 记住的方式失效了（例如 MxsDoc 升级）：下次重新逐个尝试
        raise MxError('fail', 'MxsDoc 不支持用授权码重命名（%s）。请在 MxsDoc 网页上改名，eTMF 会自动同步'
                      % '；'.join(tried))

    def _rename_core(self, req, acc, loc, path, name, new_name, is_dir, op):
        conn, account = req.conn, req.session['account']
        try:
            self._mx_rename(req, path, name, new_name, is_dir)
        except MxError as e:
            self._changed(path, name if is_dir else None)
            self._op_state(req, op, 'mx_failed', e.message)
            raise self._mx_error(e, '重命名失败')
        self._changed(path, name if is_dir else None)
        now = now_iso()
        with self.app.db.write(conn, account) as tx:
            role = role_label(tx.conn, account, loc.project_id, acc.is_admin)
            if is_dir:
                old_full, new_full = join(path, name), join(path, new_name)
                rows = tx.execute("SELECT id, dir_path FROM files WHERE (dir_path=? OR dir_path LIKE ?) AND deleted_at IS NULL",
                                  (old_full, old_full.replace('%', r'\%').replace('_', r'\_') + '/%')).fetchall()
                for r in rows:
                    tx.execute("UPDATE files SET dir_path=?, row_version=row_version+1, updated_at=?, updated_by=? WHERE id=?",
                               (new_full + r['dir_path'][len(old_full):], now, account, r['id']))
                fid = None
            else:
                r = tx.execute("SELECT id FROM files WHERE dir_path=? AND name=? AND deleted_at IS NULL", (path, name)).fetchone()
                fid = r['id'] if r else None
                if fid:
                    tx.execute("UPDATE files SET name=?, row_version=row_version+1, updated_at=?, updated_by=? WHERE id=?",
                               (new_name, now, account, fid))
                    self._hist(tx, fid, 'rename', account, role, old_name=name, new_name=new_name)
            if loc.project_id:
                self._bump(tx, loc.project_id, 'rename', path, fid)
            tx.audit('rename', '重命名：%s -> %s' % (join(path, name), new_name), project_id=loc.project_id,
                     target_type='folder' if is_dir else 'file', target_id=fid or join(path, name), ip=req.client_ip)
            self._op_state(req, op, 'committed', file_id=fid, tx=tx)

    # ------------------------------------------------------------ 管理员批量操作（最后一级文件夹内）
    BATCH_MAX = 500

    def _batch_folder(self, req, path):
        """批量操作只在「最后一级文件夹」里进行（用户决定）：项目内、没有子文件夹，只处理当前文件夹里的文件。"""
        loc = self._loc(req, path)
        if not loc.in_project or loc.kind == 'root':
            raise bad_request('批量操作只能在项目里的文件夹中进行')
        items = self._list_remote(req, path, fresh=True)
        if any(x.get('type') == 2 for x in items):
            raise bad_request('当前文件夹还有子文件夹；批量操作只能在最后一级文件夹里使用')
        files = [x for x in items if x.get('type') != 2 and x.get('name')]
        self._sync_dir(req, loc, files)
        return loc, {x['name'] for x in files}

    def batch_rename(self, req):
        """管理员批量重命名（页面上「查找 → 替换为」生成的改名清单，预览确认后提交）。
        先整体校验（有一项不合格就一项都不改），再逐个调用 MxsDoc；某一个失败不影响其它，逐项返回结果。"""
        b = req.json()
        path = norm_dir(b.get('path'))
        items = b.get('items')
        if not isinstance(items, list) or not items:
            raise bad_request('没有要重命名的文件')
        if len(items) > self.BATCH_MAX:
            raise bad_request('一次最多重命名 %d 个文件' % self.BATCH_MAX)
        acc = self.app.access(req)
        loc, names = self._batch_folder(req, path)
        pairs, problems, targets = [], [], set()
        for it in items:
            it = it if isinstance(it, dict) else {}
            try:
                name = check_name(it.get('name'), '原名称')
                new_name = check_name(it.get('new_name'), '新名称')
            except ApiError as e:
                problems.append({'name': it.get('name'), 'new_name': it.get('new_name'), 'error': e.message})
                continue
            if name == new_name:
                continue
            err = None
            if name not in names:
                err = '服务器上已不存在，请刷新列表'
            elif new_name in names:
                err = '同一目录下已有「%s」' % new_name
            elif new_name in targets:
                err = '和清单里另一个文件改成了同一个名字'
            if err:
                problems.append({'name': name, 'new_name': new_name, 'error': err})
            else:
                targets.add(new_name)
                pairs.append((name, new_name))
        if problems:
            raise ApiError(409, 'batch_invalid', '有 %d 个文件不能重命名，一个都没有改，请检查后重试' % len(problems),
                           problems=problems)
        if not pairs:
            raise bad_request('新名称和原名称都一样，没有要改的文件')
        batch = (req.q('op') or '').strip()[:60] or None
        results = []
        for i, (name, new_name) in enumerate(pairs):
            op, done = self._op_begin(req, 'rename', loc, name, new_name, op_key=('%s:%d' % (batch, i)) if batch else None)
            if done is not None:
                results.append({'name': name, 'new_name': new_name, 'ok': True})
                continue
            try:
                with self._name_lock(path, new_name):
                    self._rename_core(req, acc, loc, path, name, new_name, False, op)
                results.append({'name': name, 'new_name': new_name, 'ok': True})
            except ApiError as e:
                results.append({'name': name, 'new_name': new_name, 'ok': False, 'error': e.message})
                if e.status == 401:
                    break                                   # MxsDoc 登录过期：后面的也会失败，停下来
        n_ok = sum(1 for r in results if r['ok'])
        with self.app.db.write(req.conn, req.session['account']) as tx:
            tx.audit('batch_rename', '批量重命名：%s，成功 %d 个，失败 %d 个' % (path, n_ok, len(results) - n_ok),
                     project_id=loc.project_id, target_type='folder', target_id=path, ip=req.client_ip)
        return {'results': results, 'ok': n_ok, 'failed': len(results) - n_ok}

    def batch_archive(self, req):
        """管理员批量归档：当前文件夹里勾选的、尚未归档的文件（不论待审批 / 已批准 / 已驳回，用户决定）一次设为已归档。
        每个文件带上预览时看到的版本号（rv）；期间被别人改过的跳过，不覆盖别人的操作。"""
        b = req.json()
        path = norm_dir(b.get('path'))
        items = b.get('items')
        if not isinstance(items, list) or not items:
            raise bad_request('没有要归档的文件')
        if len(items) > self.BATCH_MAX:
            raise bad_request('一次最多归档 %d 个文件' % self.BATCH_MAX)
        comment = str(b.get('comment') or '').strip()[:2000]
        acc = self.app.access(req)
        loc, names = self._batch_folder(req, path)
        conn, account = req.conn, req.session['account']
        role = role_label(conn, account, loc.project_id, acc.is_admin)
        results, done_ids = [], []
        now = now_iso()
        with self.app.db.write(conn, account) as tx:
            for it in items:
                it = it if isinstance(it, dict) else {}
                name = str(it.get('name') or '')
                r = tx.execute("SELECT * FROM files WHERE dir_path=? AND name=? AND deleted_at IS NULL",
                               (path, name)).fetchone()
                if r is None or name not in names:
                    results.append({'name': name, 'ok': False, 'error': '服务器上已不存在，请刷新列表'})
                    continue
                if r['status'] == 'archived':
                    results.append({'name': name, 'ok': False, 'error': '已经是已归档'})
                    continue
                rv = it.get('rv')
                if isinstance(rv, int) and rv != r['row_version']:
                    results.append({'name': name, 'ok': False,
                                    'error': '刚被其他人修改过（当前：%s），已跳过' % STATUS_LABEL.get(r['status'], r['status'])})
                    continue
                tx.execute("UPDATE files SET status='archived', reviewed_by=?, review_date=?, review_comment=?, "
                           "source=CASE source WHEN 'scan' THEN 'etmf' ELSE source END, "
                           "row_version=row_version+1, updated_at=?, updated_by=? WHERE id=?",
                           (account, now, comment, now, account, r['id']))
                tx.execute("INSERT INTO file_approvals(file_id, action, from_status, to_status, account, role, comment, at, "
                           "file_row_version) VALUES(?, 'archived', ?, 'archived', ?, ?, ?, ?, ?)",
                           (r['id'], r['status'], account, role, comment or '批量归档', now, r['row_version'] + 1))
                tx.audit('archived', '批量归档：%s（原状态：%s）%s' % (join(path, name), STATUS_LABEL.get(r['status'], r['status']),
                                                              '（%s）' % comment if comment else ''),
                         project_id=loc.project_id, target_type='file', target_id=r['id'], ip=req.client_ip)
                done_ids.append(r['id'])
                results.append({'name': name, 'ok': True, 'from': r['status']})
            if done_ids:
                self._bump(tx, loc.project_id, 'approve', path, done_ids[0] if len(done_ids) == 1 else None)
        n_ok = len(done_ids)
        return {'results': results, 'ok': n_ok, 'failed': len(results) - n_ok}

    # ------------------------------------------------------------ 建目录（仅管理员）
    def mkdir(self, req):
        b = req.json()
        path = norm_dir(b.get('path'))
        name = check_name(b.get('name'), '文件夹名')
        try:
            self.app.mx.add_dir(req.session['mx_auth_code'], path, name)
        except MxError as e:
            self._changed(path)
            raise self._mx_error(e, '新建文件夹失败')
        self._changed(path)
        with self.app.db.write(req.conn, req.session['account']) as tx:
            tx.audit('mkdir', '新建文件夹：%s' % join(path, name), ip=req.client_ip)
        return {'created': True}

    # ------------------------------------------------------------ 元数据 / 审批
    def save_meta(self, req):
        """v1.27 的 Meta.save：比较页面提交的元数据与库里的差异，只接受允许修改的字段。
        - 状态改变 = 审批：需要「文件审批」权限，并且必须带 _rv（页面打开时的版本），过期返回 409
        - 备注 / 版本号 / 文件日期 / 保密级别：需要上传、替换或审批权限之一
        - history、approvals、上传人等由服务端记录，页面传来的忽略"""
        acc = self.app.access(req)
        b = req.json()
        path = norm_dir(b.get('path'))
        name = check_name(b.get('name'))
        m = b.get('meta')
        if not isinstance(m, dict):
            raise bad_request('缺少 meta')
        loc = self._loc(req, path)
        require_file_scope(acc, loc)
        conn, account = req.conn, req.session['account']
        r = self._live(conn, path, name)
        if r is None:
            # 列表还没对账过（例如直接打开了文件），先对账一次
            self._sync_dir(req, loc, self._list_remote(req, path, fresh=True))
            r = self._live(conn, path, name)
            if r is None:
                raise not_found('文件「%s」在服务器上已不存在，请刷新列表' % name)
        pid = r['project_id']
        sets, approval = {}, None
        new_status = m.get('status')
        if new_status == 'draft':
            new_status = 'submitted'
        if new_status and new_status != r['status']:
            if new_status not in APPROVAL_ACTIONS:
                raise bad_request('不支持把状态改为「%s」' % new_status)
            acc.require_perm(pid, 'fileApprove')
            rv = m.get('_rv')
            if not isinstance(rv, int) or rv != r['row_version']:
                cur = build_metas(conn, [r])[r['id']]
                raise ApiError(409, 'conflict', '该文件刚被其他人修改过（当前状态：%s），请刷新后再审批'
                               % STATUS_LABEL.get(r['status'], r['status']), current=encode_meta(cur))
            comment = str(m.get('reviewComment') or '')[:2000]
            sets.update(status=new_status, reviewed_by=account, review_date=now_iso(), review_comment=comment)
            approval = (new_status, comment)
        for key, col, maxlen in (('remarks', 'remarks', 4000), ('version', 'version_label', 50),
                                 ('fdate', 'fdate', 50), ('confidentiality', 'confidentiality', 20)):
            if key in m and m[key] is not None and str(m[key]) != r[col]:
                sets[col] = str(m[key])[:maxlen]
        if sets.get('confidentiality') and sets['confidentiality'] not in ('public', 'internal', 'confidential', 'restricted'):
            raise bad_request('保密级别不正确')
        edit_cols = set(sets) - {'status', 'reviewed_by', 'review_date', 'review_comment'}
        if edit_cols and not any(acc.has_perm(pid, k) for k in ('upload', 'replace', 'fileApprove')):
            raise forbidden('当前账号不能修改该文件的元数据')
        if not sets:
            return self._file_result(conn, r['id'])
        if r['source'] == 'scan':
            sets['source'] = 'etmf'
        role = role_label(conn, account, pid, acc.is_admin)
        now = now_iso()
        with self.app.db.write(conn, account) as tx:
            cols = ', '.join('%s=?' % k for k in sets)
            n = tx.execute("UPDATE files SET %s, row_version=row_version+1, updated_at=?, updated_by=? "
                           "WHERE id=? AND row_version=?" % cols,
                           list(sets.values()) + [now, account, r['id'], r['row_version']]).rowcount
            if n != 1:
                raise ApiError(409, 'conflict', '该文件刚被其他人修改过，请刷新后重试')
            if approval:
                tx.execute("INSERT INTO file_approvals(file_id, action, from_status, to_status, account, role, comment, at, "
                           "file_row_version) VALUES(?,?,?,?,?,?,?,?,?)",
                           (r['id'], approval[0], r['status'], approval[0], account, role, approval[1], now,
                            r['row_version'] + 1))
                tx.audit(approval[0], '审批：%s → %s%s' % (join(path, name), STATUS_LABEL[approval[0]],
                                                         '（%s）' % approval[1] if approval[1] else ''),
                         project_id=pid, target_type='file', target_id=r['id'], ip=req.client_ip)
            if edit_cols:
                self._hist(tx, r['id'], 'meta_edit', account, role,
                           note='修改：' + '、'.join({'remarks': '备注', 'version_label': '版本号', 'fdate': '文件日期',
                                                    'confidentiality': '保密级别'}.get(c, c) for c in sorted(edit_cols)))
                tx.audit('edit', '更新元数据：%s' % join(path, name), project_id=pid, target_type='file',
                         target_id=r['id'], ip=req.client_ip)
            self._bump(tx, pid, 'approve' if approval else 'meta_edit', path, r['id'])
        return self._file_result(conn, r['id'])

    # ------------------------------------------------------------ 共享状态里的文件元数据
    def remark_items(self, conn, acc):
        """给 /api/state 用：当前账号可见范围内、有元数据的文件，按 v1.27 的 key 格式输出。"""
        rows = conn.execute("SELECT * FROM files WHERE deleted_at IS NULL").fetchall()
        rows = [r for r in rows if meaningful(r) and self._row_visible(acc, r)]
        metas = build_metas(conn, rows)
        out = []
        for r in rows:
            key = 'etmf_remark_' + (r['mx_doc_id'] if r['mx_doc_id'] else 'name:' + r['name'])
            out.append({'key': key, 'value': encode_meta(metas[r['id']]), 'updatedAt': r['updated_at']})
        return out

    @staticmethod
    def _row_visible(acc, r):
        if r['layer'] == 'trial':
            return acc.is_full(r['project_id'])
        return acc.can_view_site(r['project_id'], r['site_id'])
