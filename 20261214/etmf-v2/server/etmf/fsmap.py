"""MxsDoc 路径 → 项目 / 层面 / 中心 / TMF 分类（服务端权限判断的依据，不信任前端传来的项目或中心）。

根目录/项目文件夹/临床试验主文件夹（TMF Trial)/01 方案/01.02 主方案...
根目录/项目文件夹/临床试验中心特定文件夹（TMF Site)/site01-xxx/06 研究中心/06.01 .../06.01.03 ...
"""
import re

from . import structure
from .http import bad_request, forbidden, not_found

CODE_RX = re.compile(r'^([0-9]{2}(?:\.[0-9]{1,2}){0,2})(?:\s|$)')


def norm_dir(p):
    """规范化目录路径：/ 开头、无结尾 /、无空段；含 .. 直接拒绝。"""
    p = str(p or '').replace('\\', '/')
    parts = [x for x in p.split('/') if x != '']
    if any(x in ('.', '..') for x in parts):
        raise bad_request('路径不合法')
    return '/' + '/'.join(parts) if parts else '/'


def join(dir_path, name):
    return (dir_path.rstrip('/') or '') + '/' + name


def check_name(name, label='文件名'):
    name = str(name or '').strip()
    if not name or name in ('.', '..') or re.search(r'[\\/:*?"<>|\r\n]', name):
        raise bad_request('%s不能为空，也不能包含 \\ / : * ? " < > | 这些字符' % label)
    if len(name) > 200:
        raise bad_request('%s太长' % label)
    return name


class Loc:
    """kind: outside / root / project / trial / site_folder / site"""
    __slots__ = ('path', 'kind', 'project_id', 'project_dir', 'site_id', 'site_dir', 'layer', 'cat1', 'cat2', 'cat3')

    def __init__(self, path):
        self.path = path
        self.kind = 'outside'
        self.project_id = self.project_dir = self.site_id = self.site_dir = None
        self.layer = None
        self.cat1 = self.cat2 = self.cat3 = ''

    @property
    def in_project(self):
        return self.project_id is not None

    @property
    def file_layer(self):
        """文件放在这个目录时属于哪个层面：只有中心目录里的文件算 site，其余（项目根、Trial、Site 文件夹根）算 trial。"""
        return 'site' if self.kind == 'site' else 'trial'


def classify(conn, root, path):
    path = norm_dir(path)
    root = norm_dir(root)
    loc = Loc(path)
    if path == root:
        loc.kind = 'root'
        return loc
    if not path.startswith(root.rstrip('/') + '/'):
        return loc
    segs = path[len(root.rstrip('/')) + 1:].split('/')
    p = conn.execute("SELECT id FROM projects WHERE dir_name=? AND status='active'", (segs[0],)).fetchone()
    if not p:
        return loc
    loc.project_id, loc.project_dir = p['id'], segs[0]
    loc.kind = 'project'
    rest = segs[1:]
    if not rest:
        return loc
    if rest[0] == structure.TRIAL_FOLDER:
        loc.kind, loc.layer = 'trial', 'trial'
        codes = rest[1:]
    elif rest[0] == structure.SITE_FOLDER:
        if len(rest) == 1:
            loc.kind = 'site_folder'
            return loc
        loc.kind, loc.layer, loc.site_dir = 'site', 'site', rest[1]
        s = conn.execute("SELECT id FROM sites WHERE project_id=? AND dir_name=? AND status='active'",
                         (loc.project_id, rest[1])).fetchone()
        loc.site_id = s['id'] if s else None
        codes = rest[2:]
    else:
        # 项目根下的其他文件夹：按项目层面（需要项目层权限）
        loc.kind, loc.layer = 'trial', 'trial'
        codes = []
    cs = []
    for seg in codes[:3]:
        m = CODE_RX.match(seg)
        if not m:
            break
        cs.append(m.group(1))
    loc.cat1, loc.cat2, loc.cat3 = (cs + ['', '', ''])[:3]
    return loc


def require_view(acc, loc):
    """读权限：根目录任何人可列（结果会过滤）；项目外只有管理员；Trial 需要项目层权限；中心需要该中心权限。"""
    if acc.is_admin:
        return
    if loc.kind == 'root':
        return
    if not loc.in_project or not acc.can_view_project(loc.project_id):
        raise not_found('目录不存在或当前账号没有权限')
    if loc.kind in ('project', 'site_folder'):
        return                                   # 列表结果按权限过滤
    if loc.kind == 'trial' and not acc.is_full(loc.project_id):
        raise forbidden('当前账号只能查看负责的中心，不能查看项目层文件')
    if loc.kind == 'site' and not acc.can_view_site(loc.project_id, loc.site_id):
        raise forbidden('当前账号没有该中心的权限')


def require_file_scope(acc, loc):
    """对“目录里的文件”做操作：项目根和 Site 文件夹根里的文件按项目层处理。"""
    require_view(acc, loc)
    if loc.kind == 'root' or not loc.in_project:
        if not acc.is_admin:
            raise forbidden('只能操作项目目录里的文件')
        raise bad_request('根目录和项目以外的位置不能放文件')
    if loc.kind in ('project', 'site_folder') and not acc.is_full(loc.project_id):
        raise forbidden('当前账号只能操作负责中心里的文件')
