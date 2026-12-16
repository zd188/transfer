"""配置：全部来自环境变量（systemd 的 EnvironmentFile=/etc/etmf/etmf.env）。"""
import os
from dataclasses import dataclass, field


def _bool(v):
    return str(v).strip().lower() in ('1', 'true', 'yes', 'on')


def _accounts(v):
    return [x.strip().lower() for x in str(v or '').split(',') if x.strip()]


@dataclass
class Config:
    listen_host: str = '127.0.0.1'
    listen_port: int = 8790
    db_path: str = '/opt/etmf/data/etmf2.db'

    # MxsDoc
    mx_base_url: str = 'https://db0.tjrbiosciences.com'
    mx_repos_id: str = '1'
    root_path: str = '/文件管理系统-eTMF'
    mx_timeout: float = 30.0
    mx_max_concurrency: int = 8                           # 所有人加起来同时访问 MxsDoc 的请求上限
    mx_list_cache_seconds: float = 30.0                   # 同一目录多长时间内只读一次 MxsDoc；0 = 不缓存
    mx_insecure_tls: bool = False
    mx_rename_method: str = 'auto'                        # auto | copy_rs | rs | move_rs | query（见 tools/mx_rename_probe.py）
    # 只读服务账号：只用于列目录 / 读文件信息（扫描）。密码只放在 /etc/etmf/etmf.env。
    mx_service_user: str = ''
    mx_service_password: str = field(default='', repr=False)

    # 账号与会话
    admin_users: list = field(default_factory=list)      # 装机兜底管理员
    cookie_secure: str = 'auto'                           # auto | 1 | 0
    session_idle_hours: float = 12.0
    session_abs_days: float = 7.0
    login_window_minutes: int = 15
    login_max_fail_account: int = 10
    login_max_fail_ip: int = 30
    legacy_open_access: bool = False                      # 决定 D3：默认关闭（无角色账号看不到项目）

    backup_dir: str = '/opt/etmf/backup'                  # 数据库升级前自动备份到这里
    max_upload_mb: int = 300                              # 与 Nginx client_max_body_size 一致
    file_cache_dir: str = '/opt/etmf/data/filecache'     # 打开过/刚上传的文件在本机留一份，再打开不用从外网 MxsDoc 下载
    file_cache_mb: int = 5120                             # 缓存总大小上限（MB）；0 = 关闭
    discover_minutes: float = 10.0                        # 定时从 MxsDoc 发现项目/中心的间隔；0 = 不定时
    max_json_bytes: int = 2 * 1024 * 1024

    @property
    def mx_allowed_host(self):
        from urllib.parse import urlparse
        return (urlparse(self.mx_base_url).hostname or '').lower()

    @classmethod
    def from_env(cls, env=None):
        e = os.environ if env is None else env
        c = cls()
        c.listen_host = e.get('ETMF_LISTEN_HOST', c.listen_host)
        c.listen_port = int(e.get('ETMF_LISTEN_PORT', c.listen_port))
        c.db_path = e.get('ETMF_DB_PATH', c.db_path)
        c.mx_base_url = e.get('ETMF_MX_BASE_URL', c.mx_base_url).rstrip('/')
        if c.mx_base_url.lower().endswith('/docsystem'):
            c.mx_base_url = c.mx_base_url[:-len('/docsystem')]
        c.mx_repos_id = e.get('ETMF_MX_REPOS_ID', c.mx_repos_id)
        c.root_path = e.get('ETMF_ROOT_PATH', c.root_path)
        c.mx_timeout = float(e.get('ETMF_MX_TIMEOUT', c.mx_timeout))
        c.mx_max_concurrency = max(1, int(e.get('ETMF_MX_MAX_CONCURRENCY', c.mx_max_concurrency)))
        c.mx_list_cache_seconds = max(0.0, float(e.get('ETMF_MX_LIST_CACHE_SECONDS', c.mx_list_cache_seconds)))
        c.mx_insecure_tls = _bool(e.get('ETMF_MX_INSECURE_TLS', '0'))
        c.mx_rename_method = e.get('ETMF_MX_RENAME_METHOD', c.mx_rename_method).strip().lower() or 'auto'
        c.mx_service_user = e.get('ETMF_MX_SERVICE_USER', '').strip().lower()
        c.mx_service_password = e.get('ETMF_MX_SERVICE_PASSWORD', '')
        c.admin_users = _accounts(e.get('ETMF_ADMIN_USERS', 'zhangdie@tgrx.local'))
        c.cookie_secure = e.get('ETMF_COOKIE_SECURE', c.cookie_secure).strip().lower()
        c.session_idle_hours = float(e.get('ETMF_SESSION_IDLE_HOURS', c.session_idle_hours))
        c.session_abs_days = float(e.get('ETMF_SESSION_ABS_DAYS', c.session_abs_days))
        c.legacy_open_access = _bool(e.get('ETMF_LEGACY_OPEN_ACCESS', '0'))
        c.discover_minutes = float(e.get('ETMF_DISCOVER_MINUTES', c.discover_minutes))
        c.backup_dir = e.get('ETMF_BACKUP_DIR', c.backup_dir)
        c.max_upload_mb = int(e.get('ETMF_MAX_UPLOAD_MB', c.max_upload_mb))
        c.file_cache_dir = e.get('ETMF_FILE_CACHE_DIR', c.file_cache_dir)
        c.file_cache_mb = int(e.get('ETMF_FILE_CACHE_MB', c.file_cache_mb))
        return c
