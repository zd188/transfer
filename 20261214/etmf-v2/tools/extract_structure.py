#!/usr/bin/env python3
"""从基线 index.html 生成 server/etmf/tmf_structure.json（需要 node，仅开发时运行一次）。"""
import json, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tests'))
import jsextract

html = jsextract.load_html()
if html is None:
    sys.exit('找不到基线 index.html，请设置 ETMF_BASELINE_HTML')
script = ('const T=%s; const S=%s; const TF=%s; const SF=%s;'
          'console.log(JSON.stringify({trialFolder:TF, siteFolder:SF, trial:T, site:S}));') % (
    jsextract.extract_const(html, 'TRIAL_STRUCTURE'), jsextract.extract_const(html, 'SITE_STRUCTURE'),
    json.dumps(json.loads(html.split('const TRIAL_FOLDER = ', 1)[1].split(';', 1)[0])),
    json.dumps(json.loads(html.split('const SITE_FOLDER = ', 1)[1].split(';', 1)[0])))
data = jsextract.run_node(script)
data = {'version': 'v1.27-2026-12-11', **data}
out = os.path.join(os.path.dirname(__file__), '..', 'server', 'etmf', 'tmf_structure.json')
with open(out, 'w', encoding='utf-8') as f:
    json.dump(data, f, ensure_ascii=False, indent=1)
    f.write('\n')
n = lambda st: sum(len(c['items']) + sum(len(i.get('subItems', [])) for i in c['items']) for c in st)
print('written', out, 'trial cats', len(data['trial']), 'site cats', len(data['site']), 'nodes', n(data['trial']), n(data['site']))
