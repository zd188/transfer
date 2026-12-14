"""在 MxsDoc 上按 TMF 标准结构建目录（取代前端 initProjectDirs / initSiteDirs / createDirTree）。

规则与 v1.27 相同：先列父目录，已存在跳过；不存在才创建；遇到「锁定/稍后重试」最多重试 3 次。
写操作使用操作人（管理员）自己的授权码，MxsDoc 日志里记录的是真人。
"""
import time

from . import structure
from .mxsdoc import MxError, is_lock_msg


class TreeBuilder:
    def __init__(self, mx, auth_code, sleep=time.sleep):
        self.mx = mx
        self.auth = auth_code
        self.cache = {}
        self.created = 0
        self.exist = 0
        self.errors = []
        self.sleep = sleep

    def _names(self, parent):
        if parent not in self.cache:
            try:
                self.cache[parent] = {x.get('name') for x in self.mx.list_dir(self.auth, parent)}
            except MxError as e:
                if e.kind == 'auth_code':
                    raise
                self.cache[parent] = set()
        return self.cache[parent]

    def ensure(self, parent, name, label=None):
        names = self._names(parent)
        if name in names:
            self.exist += 1
            return 'exist'
        last = ''
        for attempt in range(3):
            try:
                self.mx.add_dir(self.auth, parent, name)
                names.add(name)
                self.cache.setdefault(parent + '/' + name, set())
                self.created += 1
                return 'created'
            except MxError as e:
                if e.kind == 'auth_code':
                    raise
                last = e.message
                if is_lock_msg(last) and attempt < 2:
                    self.sleep(0.7 * (attempt + 1))
                    continue
                break
        self.errors.append('%s → %s' % (label or (parent + '/' + name), last))
        return 'fail'

    def layer_tree(self, base, layer):
        for cat in structure.layer_structure(layer):
            cat_path = base + '/' + cat['fullName']
            self.ensure(base, cat['fullName'])
            for item in cat['items']:
                item_name = item['code'] + ' ' + item['name']
                self.ensure(cat_path, item_name)
                for sub in item.get('subItems') or []:
                    self.ensure(cat_path + '/' + item_name, sub['code'] + ' ' + sub['name'])

    def result(self):
        return {'created': self.created, 'exist': self.exist, 'errors': self.errors}


def init_project(mx, auth, root, project_dir, site_dirs):
    """项目根目录 + Trial 全套 + Site 文件夹 + 每个中心全套（与 initProjectDirs 一致）。"""
    t = TreeBuilder(mx, auth)
    proj = root + '/' + project_dir
    t.ensure(root, project_dir, '项目根目录')
    t.ensure(proj, structure.TRIAL_FOLDER, 'Trial 文件夹')
    t.layer_tree(proj + '/' + structure.TRIAL_FOLDER, 'trial')
    t.ensure(proj, structure.SITE_FOLDER, 'Site 文件夹')
    for sd in site_dirs:
        t.ensure(proj + '/' + structure.SITE_FOLDER, sd, '中心目录 ' + sd)
        t.layer_tree(proj + '/' + structure.SITE_FOLDER + '/' + sd, 'site')
    return t.result()


def init_site(mx, auth, root, project_dir, site_dir):
    t = TreeBuilder(mx, auth)
    base = root + '/' + project_dir + '/' + structure.SITE_FOLDER
    t.ensure(base, site_dir, '中心根目录')
    t.layer_tree(base + '/' + site_dir, 'site')
    return t.result()
