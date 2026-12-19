"""Build a standalone, zero-Python Windows offline map-data import ZIP bundle.

Designed to be shared internally (USB / intranet / chat) alongside the public
desensitized software release so colleagues without Python or GitHub accounts
can double-click `一键导入地图数据.cmd` to import ONLY the shop-floor map data.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.seed_maps_only import create_map_only_seed  # noqa: E402


IMPORT_CMD_CONTENT = r'''@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
title 车间地图数据一键导入向导

set "BUNDLE_DIR=%~dp0"
set "SRC_DB=%BUNDLE_DIR%seed\logistics.sqlite3"
set "SRC_SHA_FILE=%BUNDLE_DIR%seed\logistics.sqlite3.sha256"
set "SILENT=0"
set "TARGET_DIR="

:parse_args
if "%~1"=="" goto args_done
if /i "%~1"=="--silent" (
  set "SILENT=1"
  shift
  goto parse_args
)
if /i "%~1"=="--dir" (
  set "TARGET_DIR=%~2"
  shift
  shift
  goto parse_args
)
shift
goto parse_args

:args_done
echo ============================================================
echo   车间地图数据一键导入工具（仅导入场地图纸，不含历史业务单据）
echo ============================================================
echo.

if not exist "%SRC_DB%" (
  echo [错误] 找不到地图数据包文件：%SRC_DB%
  echo 请先将整个压缩包完整解压后再双击运行本脚本。
  if "%SILENT%"=="0" pause
  exit /b 1
)

echo [1/4] 正在校验地图数据包完整性 (SHA-256)...
set /p EXPECTED_SHA=<"%SRC_SHA_FILE%"
for /f "usebackq delims=" %%H in (`powershell -NoProfile -Command "(Get-FileHash -Algorithm SHA256 -LiteralPath '%SRC_DB%').Hash.ToLowerInvariant()"`) do set "ACTUAL_SHA=%%H"
if /i not "%ACTUAL_SHA%"=="%EXPECTED_SHA%" (
  echo [错误] 数据包 SHA-256 校验失败，文件可能已损坏！
  echo   预期：%EXPECTED_SHA%
  echo   实际：%ACTUAL_SHA%
  if "%SILENT%"=="0" pause
  exit /b 2
)
echo       校验通过 (%ACTUAL_SHA:~0,16%...)

if not defined TARGET_DIR (
  for %%D in (
    "D:\架修物流规划系统"
    "%LOCALAPPDATA%\Programs\架修物流规划系统"
  ) do (
    if not defined TARGET_DIR if exist "%%~D\*.exe" set "TARGET_DIR=%%~D"
  )
)

if not defined TARGET_DIR (
  for /f "usebackq delims=" %%R in (`powershell -NoProfile -Command "foreach($k in 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\DepotLogisticsPlanner'){ if(Test-Path $k){ (Get-ItemProperty $k).InstallLocation; break } }"`) do (
    if not defined TARGET_DIR if not "%%R"=="" set "TARGET_DIR=%%R"
  )
)

if not defined TARGET_DIR (
  if "%SILENT%"=="1" (
    echo [错误] 静默模式下未指定 --dir 目标安装目录。
    exit /b 3
  )
  echo 未自动检测到软件安装目录。
  set /p TARGET_DIR=请输入软件安装目录（或直接把安装文件夹拖进此窗口后回车）: 
  set "TARGET_DIR=!TARGET_DIR:"=!"
)

if not exist "%TARGET_DIR%" (
  echo [错误] 目标目录不存在：%TARGET_DIR%
  if "%SILENT%"=="0" pause
  exit /b 4
)

echo [2/4] 目标安装目录：%TARGET_DIR%
echo [3/4] 正在检查程序是否正在运行...
for %%P in ("架修物流规划系统.exe") do (
  tasklist /FI "IMAGENAME eq %%~P" 2>nul | find /I "%%~P" >nul
  if !ERRORLEVEL!==0 (
    echo [提示] 检测到 %%~P 正在运行，请先关闭系统黑色服务窗口后再继续导入。
    if "%SILENT%"=="0" pause
    exit /b 5
  )
)

set "DATA_DIR=%TARGET_DIR%\data"
set "DST_DB=%DATA_DIR%\logistics.sqlite3"
if not exist "%DATA_DIR%" mkdir "%DATA_DIR%"

if exist "%DST_DB%" (
  for /f "usebackq delims=" %%T in (`powershell -NoProfile -Command "Get-Date -Format 'yyyyMMdd-HHmmss'"`) do set "STAMP=%%T"
  if not exist "%DATA_DIR%\backups" mkdir "%DATA_DIR%\backups"
  set "BAK_FILE=%DATA_DIR%\backups\before-map-import-!STAMP!.sqlite3"
  echo [提示] 检测到目标目录已有数据库，将先自动备份到：
  echo        !BAK_FILE!
  if "%SILENT%"=="0" (
    set /p CONFIRM=确认覆盖为纯净地图库吗？已有数据已备份（输入 Y 回车确认，其他键取消）: 
    if /i not "!CONFIRM!"=="Y" (
      echo 已取消导入，原数据库未做任何改动。
      pause
      exit /b 0
    )
  )
  copy /y "%DST_DB%" "!BAK_FILE!" >nul
  if errorlevel 1 (
    echo [错误] 备份原数据库失败，已中止导入。
    if "%SILENT%"=="0" pause
    exit /b 6
  )
)

echo [4/4] 正在写入地图数据库到 %DST_DB% ...
copy /y "%SRC_DB%" "%DST_DB%" >nul
if errorlevel 1 (
  echo [错误] 复制数据库失败，请检查目录写入权限。
  if "%SILENT%"=="0" pause
  exit /b 7
)
del /f /q "%DST_DB%-wal" "%DST_DB%-shm" >nul 2>nul

echo.
echo ============================================================
echo   地图数据导入成功！
echo   现在双击桌面快捷方式启动软件，即可在「地图库 / 参数模板」直接选用最新场地图纸。
echo ============================================================
if "%SILENT%"=="0" pause
exit /b 0
'''


README_TXT_CONTENT = '''车间地图数据离线导入包使用说明
============================================================

1. 适用场景
   - 本压缩包仅包含经现场核对的最新场地图纸数据（不含任何历史生产计划、BOM 或测试单据）。
   - 配套公开发布的脱敏版「架修物流规划系统」使用，目标电脑无需安装 Python，无需联网或 GitHub 账号。

2. 导入步骤（3 步完成）
   第 1 步：右键本压缩包，选择「全部解压缩」到本地任意文件夹（不要直接在压缩包内双击）。
   第 2 步：若软件正在运行，请先关闭黑色服务窗口。
   第 3 步：双击运行解压目录内的「一键导入地图数据.cmd」：
            - 脚本会自动校验数据包 SHA-256 完整性；
            - 自动识别软件安装目录（也可手动拖入文件夹）；
            - 如原目录已有数据库，会自动先在 data\\backups\\ 留存一份安全备份后再导入。

3. 导入后检查
   - 双击启动软件，进入「资料库与参数图纸 → 2C 运输参数模板中心」或「1m 场地画板」，即可直接选用预置场地图纸及全部标注点位。
'''


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def build_map_import_zip(source_db: Path, output_zip: Path, *, env_mode: str = 'trial') -> dict:
    output_zip = output_zip.resolve()
    output_zip.parent.mkdir(parents=True, exist_ok=True)
    stage = ROOT / '.cache' / 'map_bundle_stage'
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True, exist_ok=True)
    try:
        seed_dir = stage / 'seed'
        summary = create_map_only_seed(
            source_db,
            seed_dir,
            env_mode=env_mode,
            dataset_label='现场试运行库',
        )
        seed_db = seed_dir / 'logistics.sqlite3'
        db_sha = sha256_file(seed_db)
        (seed_dir / 'logistics.sqlite3.sha256').write_text(db_sha + '\n', encoding='ascii')
        (stage / '一键导入地图数据.cmd').write_bytes(IMPORT_CMD_CONTENT.replace('\n', '\r\n').encode('utf-8'))
        (stage / '导入说明.txt').write_text(README_TXT_CONTENT, encoding='utf-8-sig')

        if output_zip.exists():
            output_zip.unlink()
        with zipfile.ZipFile(output_zip, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            for p in sorted(stage.rglob('*')):
                if p.is_file():
                    zf.write(p, p.relative_to(stage).as_posix())
        return {
            'bundle_zip': str(output_zip),
            'zip_bytes': output_zip.stat().st_size,
            'zip_sha256': sha256_file(output_zip),
            'seed_db_sha256': db_sha,
            'seed_summary': summary,
        }
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description='构建带一键导入脚本的离线纯地图数据压缩包')
    parser.add_argument('--source', type=Path, default=ROOT / 'data' / 'logistics.sqlite3')
    parser.add_argument('--output', type=Path, default=ROOT / 'releases' / '车间地图数据导入包_v2026.12.13.zip')
    parser.add_argument('--env-mode', default='trial', choices=('demo', 'trial', 'production'))
    args = parser.parse_args()
    info = build_map_import_zip(args.source, args.output, env_mode=args.env_mode)
    print(json.dumps(info, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
