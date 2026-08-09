// 本地运行器：零依赖，只用 Node 自带模块。
//
// 用途：在你自己的电脑上跑这套系统，不需要 npm install，不需要联网下载任何东西。
// 做两件事：
//   1. 把 dist/index.html 端给浏览器；
//   2. 把 /DocSystem 的请求转发给真实的 MxsDoc（浏览器直连 MxsDoc 会被跨域拦截，所以要中转）。
//
// 只监听 127.0.0.1，局域网其他电脑访问不到。
'use strict'

const http = require('http')
const https = require('https')
const fs = require('fs')
const path = require('path')

const PORT = parseInt(process.env.PORT || '3458', 10)
const HOST = process.env.HOST || '127.0.0.1'
const DIST = path.join(__dirname, 'dist')
const PROXY_TIMEOUT_MS = 60000

// ---------------------------------------------------------------------------
// 读取 MxsDoc 地址：域名属于隐私信息，不写进代码
// ---------------------------------------------------------------------------
function readConfiguredUrl() {
  if (process.env.DOCSYS_URL) return process.env.DOCSYS_URL.trim()
  try {
    const raw = fs.readFileSync(path.join(__dirname, 'docsys.local.json'), 'utf8')
    return (JSON.parse(raw).docsysUrl || '').trim()
  } catch (e) {
    return ''
  }
}

const DOCSYS = readConfiguredUrl().replace(/\/+$/, '')
if (!DOCSYS) {
  console.error('')
  console.error('❌ 没有配置 MxsDoc 地址，无法启动。二选一：')
  console.error('')
  console.error('   1) 把 docsys.local.json.example 复制一份改名为 docsys.local.json，')
  console.error('      用记事本打开，把域名换成真实的；')
  console.error('   2) 启动时临时指定：DOCSYS_URL=https://真实域名 node local-server.cjs')
  console.error('')
  process.exit(1)
}

let upstream
try {
  upstream = new URL(DOCSYS)
} catch (e) {
  console.error(`❌ MxsDoc 地址不是合法网址：${DOCSYS}`)
  process.exit(1)
}

if (!fs.existsSync(path.join(DIST, 'index.html'))) {
  console.error('')
  console.error('❌ 找不到 dist/index.html。')
  console.error('   dist 是构建产物，需要先在有 Node 环境的机器上执行一次 npm run build，')
  console.error('   然后把 dist 文件夹和本文件放在一起。')
  console.error('')
  process.exit(1)
}

// 复用到上游的连接：MxsDoc 较远时每次 TLS 握手要几百毫秒，扫描目录会发很多请求，靠这个提速
const agentOpts = { keepAlive: true, keepAliveMsecs: 30000, maxSockets: 32 }
const httpsAgent = new https.Agent(agentOpts)
const httpAgent = new http.Agent(agentOpts)

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.ico': 'image/x-icon',
}

// ---------------------------------------------------------------------------
// 转发到 MxsDoc
// ---------------------------------------------------------------------------
function proxy(req, res, pathname) {
  const started = Date.now()
  res.on('finish', () => {
    console.log(`[转发] ${req.method} ${pathname} → ${res.statusCode}  ${Date.now() - started}ms`)
  })

  const qs = req.url.includes('?') ? req.url.slice(req.url.indexOf('?')) : ''
  const headers = Object.assign({}, req.headers, { host: upstream.host })
  delete headers['connection'] // 逐跳头不转发

  const client = upstream.protocol === 'https:' ? https : http
  const outbound = client.request(
    {
      protocol: upstream.protocol,
      hostname: upstream.hostname,
      port: upstream.port || (upstream.protocol === 'https:' ? 443 : 80),
      path: pathname + qs,
      method: req.method,
      headers,
      agent: upstream.protocol === 'https:' ? httpsAgent : httpAgent,
    },
    (upRes) => {
      res.writeHead(upRes.statusCode, upRes.headers)
      upRes.pipe(res)
    },
  )

  outbound.setTimeout(PROXY_TIMEOUT_MS, () => outbound.destroy(new Error('上游响应超时')))
  outbound.on('error', (err) => {
    if (res.headersSent) return res.destroy()
    res.writeHead(502, { 'Content-Type': 'text/plain; charset=utf-8' })
    res.end(`连接 MxsDoc 失败：${err.message}\n请确认域名正确、且这台电脑能访问到它（比如是否需要连公司 VPN）。`)
  })

  req.pipe(outbound)
}

// ---------------------------------------------------------------------------
// 提供 dist 里的静态文件
// ---------------------------------------------------------------------------
function serveStatic(req, res, pathname) {
  if (req.method !== 'GET' && req.method !== 'HEAD') {
    res.writeHead(405, { Allow: 'GET, HEAD' })
    return res.end()
  }

  const rel = pathname === '/' ? 'index.html' : pathname
  const filePath = path.normalize(path.join(DIST, rel))

  // 只允许读 dist 内部的文件（结尾带分隔符，防同前缀的兄弟目录逃逸）
  if (!filePath.startsWith(DIST + path.sep)) {
    res.writeHead(403)
    return res.end('Forbidden')
  }

  fs.readFile(filePath, (err, data) => {
    if (err) {
      res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' })
      return res.end('Not found')
    }
    res.writeHead(200, {
      'Content-Type': MIME[path.extname(filePath).toLowerCase()] || 'application/octet-stream',
      'Content-Length': data.length,
    })
    res.end(req.method === 'HEAD' ? undefined : data)
  })
}

// ---------------------------------------------------------------------------

const server = http.createServer((req, res) => {
  let pathname
  try {
    pathname = decodeURIComponent(req.url.split('?')[0])
  } catch (e) {
    res.writeHead(400, { 'Content-Type': 'text/plain; charset=utf-8' })
    return res.end('Bad Request')
  }

  if (pathname.startsWith('/DocSystem')) return proxy(req, res, pathname)
  serveStatic(req, res, pathname)
})

server.on('error', (err) => {
  if (err.code === 'EADDRINUSE') {
    console.error(`❌ 端口 ${PORT} 已被占用。换一个端口再试：PORT=3459 node local-server.cjs`)
    process.exit(1)
  }
  throw err
})

server.listen(PORT, HOST, () => {
  console.log('')
  console.log('  📋 TMF 文件管理系统 —— 本地运行')
  console.log('')
  console.log(`  浏览器打开:  http://localhost:${PORT}`)
  console.log(`  监听地址:    ${HOST}${HOST === '127.0.0.1' ? '（仅本机，局域网访问不到）' : ''}`)
  console.log(`  MxsDoc 上游: ${upstream.origin}`)
  console.log('')
  console.log('  保持本窗口开着。按 Ctrl+C 停止。')
  console.log('')
})
