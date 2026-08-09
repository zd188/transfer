@echo off
chcp 65001 >nul
rem TMF 本地运行器（Windows）—— 双击即可，无需 npm install，无需联网
cd /d %~dp0

where node >nul 2>nul
if errorlevel 1 (
  echo [错误] 未找到 Node.js。
  echo 请先安装 Node.js LTS 版本，然后重新双击本文件。
  pause
  exit /b 1
)

if not exist docsys.local.json (
  echo [错误] 缺少 docsys.local.json
  echo.
  echo 请把 docsys.local.json.example 复制一份，改名为 docsys.local.json，
  echo 用记事本打开，把里面的域名换成公司 MxsDoc 的真实域名。
  echo.
  pause
  exit /b 1
)

if not exist dist\index.html (
  echo [错误] 缺少 dist\index.html
  echo.
  echo dist 是构建产物。请确认拷贝过来的文件夹里包含 dist 文件夹。
  echo.
  pause
  exit /b 1
)

node local-server.cjs
pause
