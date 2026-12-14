"""服务端与 v1.27 前端的一致性：目录结构、中心名归一化函数（用 Node 执行前端原函数逐字对照）。"""
import json
import unittest

import jsextract
from helpers import HERE  # noqa: F401  (确保 server 在 sys.path)
from etmf import paths, structure

HTML = jsextract.load_html()
SKIP = HTML is None or not jsextract.node_available()

SITE_NAMES = [
    'site01-北京大学人民医院', 'Site02-上海瑞金医院', 'SITE-03 广州中山', 'site_04—华西医院', 'site 5 – 协和',
    '临床试验中心特定文件夹（TMF Site)-site01-北京医院', '临床试验中心特定文件夹（TMF-site02-天津医院）',
    '临床试验中心特定文件夹(TMF Site)site03-郑大一附院)', '  “site06-武汉同济”  ', '"site07-湘雅"', '北京医院',
    'site08-医院（东院）', 'site09-医院)', '　site10　-　全角空格　', 'site11-﻿BOM', 'site12-a\nb',
    '临床试验中心特定文件夹（TMF Site)', '', '01 方案', '05.02 监查计划以及更新', '06.01.03 研究中心筛选访视报告',
    'SITE١٢-阿拉伯数字', '［site13］', 'İstanbul-site14', 'site15-医院\n',
]


@unittest.skipIf(SKIP, '需要基线 index.html 和 node')
class ParityTests(unittest.TestCase):

    def test_structure_matches_baseline(self):
        js = ('const T=%s; const S=%s; console.log(JSON.stringify({trial:T, site:S}));' % (
            jsextract.extract_const(HTML, 'TRIAL_STRUCTURE'), jsextract.extract_const(HTML, 'SITE_STRUCTURE')))
        data = jsextract.run_node(js)
        self.assertEqual(data['trial'], structure.TRIAL)
        self.assertEqual(data['site'], structure.SITE)
        self.assertIn('"%s"' % structure.TRIAL_FOLDER, HTML)
        self.assertIn('"%s"' % structure.SITE_FOLDER, HTML)

    def test_leaves_match_compliance_keys(self):
        fn = jsextract.extract_function(HTML, 'complianceLeaves')
        js = ('const TRIAL_STRUCTURE=%s; const SITE_STRUCTURE=%s; %s;'
              'console.log(JSON.stringify({t:complianceLeaves("trial","").map(x=>x.key),'
              's:complianceLeaves("site","").map(x=>[x.key,x.relPath])}));') % (
            jsextract.extract_const(HTML, 'TRIAL_STRUCTURE'), jsextract.extract_const(HTML, 'SITE_STRUCTURE'), fn)
        data = jsextract.run_node(js)
        self.assertEqual(data['t'], [x['key'] for x in structure.leaves('trial')])
        self.assertEqual(data['s'], [[x['key'], x['rel_path']] for x in structure.leaves('site')])

    def test_name_functions(self):
        names = ['cleanQuote', 'normDirName', 'stripSitePrefix', 'siteMatchKey', 'siteIdentityKey', 'siteNum']
        src = ';'.join(jsextract.extract_function(HTML, n) for n in names)
        js = '%s; const I=%s; console.log(JSON.stringify(I.map(x=>[%s])));' % (
            src, json.dumps(SITE_NAMES, ensure_ascii=False), ','.join('%s(x)' % n for n in names))
        expected = jsextract.run_node(js)
        py = [paths.clean_quote, paths.norm_dir_name, paths.strip_site_prefix, paths.site_match_key,
              paths.site_identity_key, paths.site_num]
        for name, row in zip(SITE_NAMES, expected):
            got = [f(name) for f in py]
            self.assertEqual(got, row, 'input=%r' % name)

    def test_placeholder_norm(self):
        m = HTML.index('norm(p){ return String(p||\'\')')
        body = HTML[m:HTML.index('},', m) + 1]
        js = 'const P={%s}; const I=%s; console.log(JSON.stringify(I.map(x=>P.norm(x))));' % (
            body, json.dumps(['/a/b/', 'a\\b\\\\', '/x//', '', '/a/b/\n'], ensure_ascii=False))
        expected = jsextract.run_node(js)
        self.assertEqual([paths.norm_path(x) for x in ['/a/b/', 'a\\b\\\\', '/x//', '', '/a/b/\n']], expected)


if __name__ == '__main__':
    unittest.main()
