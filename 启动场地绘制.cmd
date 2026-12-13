@echo off
chcp 65001 >nul
title 物流规划系统 - 本地服务
cd /d "%~dp0"
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo 当前工作树缺少开发环境。请使用明确的 CPython 运行 tools\prepare_environment.py。
  if "%~1"=="" pause
  exit /b 1
)
"%~dp0.venv\Scripts\python.exe" -X utf8 -u app.py %*
set "APP_EXIT=%ERRORLEVEL%"
if not "%APP_EXIT%"=="0" (
  if "%~1"=="" pause
)
exit /b %APP_EXIT%
