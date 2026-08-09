import { describe, expect, it } from 'vitest'
import {
  extractFileDate,
  extractVersion,
  formatSize,
  fuzzyFindDir,
  isLastDayOfMonth,
  monthKey,
  naturalSort,
  parseSiteName,
  projectCodeOf,
  siteDisplayName,
} from '../src/domain/filename'

describe('extractVersion', () => {
  it('识别常见写法', () => {
    expect(extractVersion('知情同意书_V2.1_20240101.pdf')).toBe('V2.1')
    expect(extractVersion('方案 v3 签署版.pdf')).toBe('V3')
    expect(extractVersion('CRF-V1.0.2.docx')).toBe('V1.0.2')
  })
  it('取不到时返回空串，不返回 undefined', () => {
    expect(extractVersion('伦理批件.pdf')).toBe('')
    expect(extractVersion('')).toBe('')
  })
  it('不把文件名里普通的 v 当版本号', () => {
    // 'Version' 里的 V 后面不是数字，不应误报
    expect(extractVersion('Overview.pdf')).toBe('')
  })
})

describe('extractFileDate', () => {
  it('提取 8 位日期并格式化', () => {
    expect(extractFileDate('方案_20240315.pdf')).toBe('2024-03-15')
  })
  it('多个日期时取最早的一个（与原系统一致）', () => {
    expect(extractFileDate('签署_20240315_生效_20230101.pdf')).toBe('2023-01-01')
  })
  it('过滤非法日期与超范围年份', () => {
    expect(extractFileDate('电话13912345678.pdf')).toBe('')
    expect(extractFileDate('编号19991301.pdf')).toBe('')
    expect(extractFileDate('编号20241340.pdf')).toBe('')
  })
  it('没有日期时返回空串', () => {
    expect(extractFileDate('伦理批件.pdf')).toBe('')
  })
})

describe('parseSiteName', () => {
  it('拆出中心编号与名称', () => {
    expect(parseSiteName('TMF-site01-北京协和医院')).toEqual({ centerId: 'site01', centerName: '北京协和医院' })
  })
  it('去掉名称末尾的括号补充说明', () => {
    expect(parseSiteName('TMF-site02-某医院（分中心）').centerName).toBe('某医院')
  })
  it('格式不符时降级为原名', () => {
    expect(parseSiteName('中心A')).toEqual({ centerId: '中心A', centerName: '中心A' })
  })
})

describe('siteDisplayName', () => {
  it('优先取括号内内容', () => {
    expect(siteDisplayName('TMF-site01（协和）')).toBe('协和')
  })
  it('否则去掉 TMF-siteNN- 前缀', () => {
    expect(siteDisplayName('TMF-site01-协和医院')).toBe('协和医院')
  })
  it('都不匹配时原样返回', () => {
    expect(siteDisplayName('中心一')).toBe('中心一')
  })
})

describe('fuzzyFindDir', () => {
  const dirs = ['临床试验主文件夹(TMF Trial)', '临床试验中心特定文件夹（TMF Site）', '其他']

  it('全角/半角括号差异不影响匹配', () => {
    expect(fuzzyFindDir(dirs, ['临床试验主文件夹（TMF Trial）'])).toBe('临床试验主文件夹(TMF Trial)')
  })
  it('支持部分关键字命中', () => {
    expect(fuzzyFindDir(dirs, ['TMF Site'])).toBe('临床试验中心特定文件夹（TMF Site）')
  })
  it('匹配不到返回 null（调用方应让用户手选，而不是报错中断）', () => {
    expect(fuzzyFindDir(dirs, ['不存在的目录'])).toBeNull()
  })
})

describe('projectCodeOf', () => {
  it('取「项目」前面的代号', () => {
    expect(projectCodeOf('ABC-123项目-eTMF')).toBe('ABC-123')
  })
  it('没有「项目」二字时返回原名', () => {
    expect(projectCodeOf('XYZ-eTMF')).toBe('XYZ-eTMF')
  })
})

describe('naturalSort', () => {
  it('数字按数值大小而不是字典序', () => {
    const arr = ['site10', 'site2', 'site1'].sort(naturalSort)
    expect(arr).toEqual(['site1', 'site2', 'site10'])
  })
})

describe('formatSize', () => {
  it('按单位换算', () => {
    expect(formatSize(0)).toBe('-')
    expect(formatSize(512)).toBe('512 B')
    expect(formatSize(2048)).toBe('2.0 KB')
    expect(formatSize(5 * 1024 * 1024)).toBe('5.0 MB')
  })
})

describe('monthKey / isLastDayOfMonth', () => {
  it('月份键补零', () => {
    expect(monthKey(new Date(2024, 2, 15))).toBe('2024-03')
  })
  it('识别月末（含闰年 2 月）', () => {
    expect(isLastDayOfMonth(new Date(2024, 1, 29))).toBe(true)
    expect(isLastDayOfMonth(new Date(2024, 1, 28))).toBe(false)
    expect(isLastDayOfMonth(new Date(2024, 11, 31))).toBe(true)
  })
})
