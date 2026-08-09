import fs from 'node:fs'
import { defineConfig } from 'vite'
import { viteSingleFile } from 'vite-plugin-singlefile'

/**
 * MxsDoc 域名是隐私信息，不进代码库。
 * 优先级：环境变量 DOCSYS_URL > docsys.local.json > 无（dev 仍可启动，API 调用会给出明确报错）
 */
function docsysTarget(): string | undefined {
  const fromEnv = process.env.DOCSYS_URL?.trim()
  if (fromEnv) return fromEnv.replace(/\/+$/, '')
  try {
    const raw = fs.readFileSync(new URL('./docsys.local.json', import.meta.url), 'utf8')
    const url = JSON.parse(raw).docsysUrl?.trim()
    if (url) return url.replace(/\/+$/, '')
  } catch {
    /* 文件不存在是正常情况 */
  }
  return undefined
}

const target = docsysTarget()
if (!target && !process.env.VITEST) {
  console.warn(
    '\n⚠️  未配置 MxsDoc 地址，/DocSystem 请求将失败。\n' +
      '   任选其一：\n' +
      '   1) 新建 docsys.local.json → { "docsysUrl": "https://你的MxsDoc域名" }\n' +
      '   2) DOCSYS_URL=https://你的MxsDoc域名 npm run dev\n',
  )
}

export default defineConfig({
  // 部署形态是「放进 MxsDoc 的 /tmf/ 目录」，必须用相对路径引用自身资源
  base: './',

  // 不装 @preact/preset-vite，直接让 esbuild 走 preact 的 automatic runtime
  esbuild: { jsx: 'automatic', jsxImportSource: 'preact' },

  server: {
    port: 3458,
    host: '127.0.0.1', // 默认仅本机；局域网联调用 npm run dev -- --host
    proxy: target
      ? {
          '/DocSystem': {
            target,
            changeOrigin: true,
            secure: true,
            // 上游较远时握手成本高，保持长连接
            agent: undefined,
          },
        }
      : undefined,
  },

  build: {
    // 交付物必须是单个 index.html —— 但那是「产物」约束，不是「源码」约束
    cssCodeSplit: false,
    assetsInlineLimit: 100_000_000,
    chunkSizeWarningLimit: 4096,
    target: 'es2020',
  },

  plugins: [viteSingleFile({ removeViteModuleLoader: true })],

  test: {
    environment: 'node', // 需要 DOM 的用例在文件头用 `@vitest-environment jsdom` 覆盖
    include: ['test/**/*.test.{ts,tsx}'],
  },
} as any)
