"""TMF 标准目录结构（与 v1.27 前端 TRIAL_STRUCTURE / SITE_STRUCTURE 逐项一致，由 tools/extract_structure.py 生成）。"""
import json
import os

_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'tmf_structure.json')
with open(_FILE, encoding='utf-8') as _f:
    _DATA = json.load(_f)

VERSION = _DATA['version']
TRIAL_FOLDER = _DATA['trialFolder']
SITE_FOLDER = _DATA['siteFolder']
TRIAL = _DATA['trial']
SITE = _DATA['site']


def layer_structure(layer):
    return SITE if layer == 'site' else TRIAL


def leaves(layer):
    """末级目录列表，key 与前端 complianceLeaves 相同（'05|05.02' 或 '06|06.01|06.01.03'）。"""
    out = []
    for cat in layer_structure(layer):
        for item in cat['items']:
            item_dir = item['code'] + ' ' + item['name']
            subs = item.get('subItems') or []
            if subs:
                for sub in subs:
                    out.append({'key': '|'.join([cat['code'], item['code'], sub['code']]),
                                'code': sub['code'], 'name': sub['name'],
                                'rel_path': cat['fullName'] + '/' + item_dir + '/' + sub['code'] + ' ' + sub['name']})
            else:
                out.append({'key': cat['code'] + '|' + item['code'], 'code': item['code'], 'name': item['name'],
                            'rel_path': cat['fullName'] + '/' + item_dir})
    return out
