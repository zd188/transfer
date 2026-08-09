@echo off
chcp 65001 >nul
rem TMF 开发服务启动器（Windows）—— 双击运行，保持窗口开着
cd /d %~dp0

where node >nul 2>nul
if errorlevel 1 (
  echo [错误] 未找到 Node.js，请先到 https://nodejs.org 安装 LTS 版本。
  pause
  exit /b 1
)

if not exist docsys.local.json (
  echo [错误] 缺少 docsys.local.json
  echo 请复制 docsys.local.json.example 为 docsys.local.json，并填入真实的 MxsDoc 域名。
  pause
  exit /b 1
)

if not exist node_modules (
  echo 首次运行，正在安装依赖...
  call npm install || (echo [错误] 依赖安装失败 & pause & exit /b 1)
)

echo 正在启动，浏览器打开 http://localhost:3458
echo （关闭本窗口即停止服务）
call npm run dev
pause
