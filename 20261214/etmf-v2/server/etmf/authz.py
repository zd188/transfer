"""服务端权限判断（ARCHITECTURE.md §5，规则与 v1.27 前端逐条对应，D3：没有角色 = 看不到项目）。

每个请求按需计算一次 Access（几条小查询），不做跨请求缓存，角色修改立刻生效。
"""
from .http import forbidden, not_found

PERMISSION_KEYS = ['upload', 'replace', 'download', 'fileApprove', 'opApprove', 'snapshotSave']
PERMISSION_LABELS = {'upload': '上传', 'replace': '替换', 'download': '下载', 'fileApprove': '文件审批',
                     'opApprove': '操作审批', 'snapshotSave': '数据保存'}
PERM_LABEL_MAP = {'上传': 'upload', '替换': 'replace', '下载': 'download', '文件审批': 'fileApprove',
                  '操作审批': 'opApprove', '数据保存': 'snapshotSave', '保存数据': 'snapshotSave',
                  '快照保存': 'snapshotSave', '文件审核': 'fileApprove', '操作审核': 'opApprove',
                  '上传文件': 'upload', '替换文件': 'replace', '下载文件': 'download'}
ROLES = ['PM', 'APM', 'CTA', 'CRA', 'QC']
FULL_ROLES = ('PM', 'APM', 'CTA', 'QC')
LEGACY_NO_ROLE_PERMS = ['upload', 'replace', 'download']


def default_permissions(role):
    """defaultPermissionsForRole"""
    return ['upload', 'replace', 'download'] if str(role).upper() == 'CRA' \
        else ['upload', 'replace', 'download', 'fileApprove']


def parse_permissions(raw, role):
    """接受数组或「上传、下载」这样的文本；None/空串 → 角色默认；返回按 PERMISSION_KEYS 排序的列表。
    含未知取值时抛 ValueError。"""
    if raw is None or raw == '':
        return default_permissions(role)
    if isinstance(raw, str):
        import re
        tokens = [x.strip() for x in re.split(r'[,，、;；/\s]+', raw) if x.strip()]
    elif isinstance(raw, list):
        tokens = [str(x or '').strip() for x in raw]
    else:
        raise ValueError('权限格式不正确')
    keys = set()
    for t in tokens:
        k = PERM_LABEL_MAP.get(t) or (t if t in PERMISSION_KEYS else None)
        if not k:
            raise ValueError('未知的权限：%s' % t)
        keys.add(k)
    return [k for k in PERMISSION_KEYS if k in keys]


class ProjectAccess:
    __slots__ = ('full', 'sites', 'perms')

    def __init__(self):
        self.full = False
        self.sites = set()
        self.perms = set()


class Access:
    def __init__(self, account, is_admin):
        self.account = account
        self.is_admin = is_admin
        self.has_any_role = False
        self.roles = set()               # 该账号所有角色（导航用）
        self.projects = {}               # project_id -> ProjectAccess

    # ---- 查询 ----
    def can_view_project(self, pid):
        return pid in self.projects

    def can_view_site(self, pid, site_id):
        pa = self.projects.get(pid)
        return bool(pa and (pa.full or site_id in pa.sites))

    def is_full(self, pid):
        pa = self.projects.get(pid)
        return bool(pa and pa.full)

    def has_perm(self, pid, key):
        pa = self.projects.get(pid)
        return bool(pa and key in pa.perms)

    @property
    def nav_role(self):
        """navRole：admin / manager / cra / other"""
        if self.is_admin:
            return 'admin'
        if self.roles & set(FULL_ROLES):
            return 'manager'
        if 'CRA' in self.roles:
            return 'cra'
        return 'other'

    # ---- 断言（失败抛 403/404）----
    def require_project(self, pid):
        if not self.can_view_project(pid):
            raise not_found('项目不存在或当前账号没有该项目的权限')

    def require_perm(self, pid, key):
        self.require_project(pid)
        if not self.has_perm(pid, key):
            raise forbidden('当前账号在该项目没有「%s」权限' % PERMISSION_LABELS.get(key, key))


def compute_access(conn, account, is_admin, legacy_open_access=False):
    a = Access(account, is_admin)
    active = [r['id'] for r in conn.execute("SELECT id FROM projects WHERE status='active'")]
    if is_admin:
        for pid in active:
            pa = a.projects[pid] = ProjectAccess()
            pa.full = True
            pa.perms = set(PERMISSION_KEYS)
        return a

    trial = conn.execute(
        "SELECT tr.role, tr.permissions, trp.project_id FROM trial_roles tr "
        "JOIN trial_role_projects trp ON trp.role_id=tr.id "
        "JOIN projects p ON p.id=trp.project_id AND p.status='active' "
        "WHERE tr.account=? AND tr.status='active'", (account,)).fetchall()
    site = conn.execute(
        "SELECT sr.project_id, sr.site_id FROM site_roles sr "
        "JOIN sites s ON s.id=sr.site_id AND s.status='active' "
        "JOIN projects p ON p.id=sr.project_id AND p.status='active' "
        "WHERE sr.account=? AND sr.status='active'", (account,)).fetchall()
    # 导航角色按所有角色行算（与 navRole 相同，不要求项目仍有效）
    for r in conn.execute("SELECT role FROM trial_roles WHERE account=? AND status='active'", (account,)):
        a.roles.add(r['role'])
    if conn.execute("SELECT 1 FROM site_roles WHERE account=? AND status='active' LIMIT 1", (account,)).fetchone():
        a.roles.add('CRA')
    a.has_any_role = bool(a.roles)

    import json
    trial_projects = set()
    for r in trial:
        pa = a.projects.setdefault(r['project_id'], ProjectAccess())
        trial_projects.add(r['project_id'])
        if r['role'] in FULL_ROLES:
            pa.full = True
        pa.perms.update(json.loads(r['permissions']))
    for r in site:
        pa = a.projects.setdefault(r['project_id'], ProjectAccess())
        pa.sites.add(r['site_id'])
        if r['project_id'] not in trial_projects:
            pa.perms.update(default_permissions('CRA'))

    if not a.has_any_role and legacy_open_access:
        # 兼容开关（默认关闭）：旧版行为，没有角色的账号看全部项目，有上传/替换/下载
        for pid in active:
            pa = a.projects[pid] = ProjectAccess()
            pa.full = True
            pa.perms = set(LEGACY_NO_ROLE_PERMS)
    return a
