"""服务层公用：id 生成、乐观锁更新、参数读取。"""
import secrets

from .http import ApiError, bad_request, not_found
from .util import now_iso


def new_id(prefix):
    return '%s_%s' % (prefix, secrets.token_hex(6))


def conflict(current, message='数据已被其他人修改，请刷新后再操作'):
    return ApiError(409, 'conflict', message, current=current)


def expected_version(body):
    v = body.get('expected_version')
    if not isinstance(v, int) or isinstance(v, bool):
        raise bad_request('缺少 expected_version（当前记录的版本号）', code='expected_version_required')
    return v


def cas_update(tx, table, row_id, expected, sets, fetch_current):
    """乐观锁更新：row_version 匹配才写，否则 409 并带回当前值。"""
    cols = ', '.join('%s=?' % k for k in sets)
    params = list(sets.values()) + [now_iso(), tx.account, row_id, expected]
    cur = tx.execute('UPDATE %s SET %s, row_version=row_version+1, updated_at=?, updated_by=? '
                     'WHERE id=? AND row_version=?' % (table, cols), params)
    if cur.rowcount == 1:
        return
    current = fetch_current(row_id)
    if current is None:
        raise not_found()
    raise conflict(current)


def text(body, key, maxlen=200, required=False, label=None):
    v = body.get(key)
    if v is None:
        v = ''
    if not isinstance(v, str):
        raise bad_request('%s 必须是文字' % (label or key))
    from .paths import clean_quote
    v = clean_quote(v)
    if required and not v:
        raise bad_request('请填写%s' % (label or key))
    if len(v) > maxlen:
        raise bad_request('%s 太长（最多 %d 个字）' % (label or key, maxlen))
    return v
