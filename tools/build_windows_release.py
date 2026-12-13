"""Build frozen Windows EXE (--onedir) + unified single-EXE Setup Installer.

Outputs under releases/<release_name>/:
  1. 架修物流规划系统_安装包_<version>.exe   (Single-file GUI Windows installer bundling:
                                               - 架修物流规划系统.exe + _internal/
                                               - vc_redist.x64.exe auto-installer
                                               - map-only seed_data/logistics.sqlite3
                                               - 操作手册.md)
  2. 架修物流规划系统/                         (Unpacked portable EXE directory)
  3. manifest.json                            (SHA-256 checksums + build provenance)
"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.seed_maps_only import create_map_only_seed  # noqa: E402

APP_NAME = '架修物流规划系统'
DEFAULT_VERSION = 'v2026.12.13'
CSC_CANDIDATES = (
    Path(r'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe'),
    Path(r'C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe'),
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def find_csc() -> Path:
    for cand in CSC_CANDIDATES:
        if cand.is_file():
            return cand
    raise FileNotFoundError('未找到 .NET Framework 4.x 编译器 csc.exe')


def collect_pyinstaller_cmd(pyinstaller_exe: Path, dist_dir: Path, work_dir: Path, spec_dir: Path) -> list[str]:
    sep = ';' if os.name == 'nt' else ':'
    data_pairs = [
        (ROOT / 'ui', 'ui'),
        (ROOT / 'delivery_input' / 'template_rules.json', 'delivery_input'),
        (ROOT / 'cad_profiles', 'cad_profiles'),
        (ROOT / 'skills' / 'warehouse-map-import' / 'scripts', 'skills/warehouse-map-import/scripts'),
        (ROOT / 'examples' / '20米仓库.json', 'examples'),
    ]
    hidden_imports = [
        'solvers',
        'solvers.cpsat_adapter',
        'solvers.greedy_baseline',
        'persistence.local_store',
        'persistence.map_repo',
        'persistence.run_repo',
        'persistence.production_repo',
        'web_api.app_server',
        'web_api.delivery_routes',
        'web_api.library_routes',
        'services.daily_planning_service',
        'services.delivery_compiler',
        'services.delivery_demo',
        'services.delivery_workspace_service',
        'services.plant_map_overlay_service',
        'services.plant_preflight_service',
        'services.plant_workspace_service',
        'services.portal_service',
        'services.production_data_service',
        'services.benchmark_service',
        'services.cad_workbench_service',
        'services.grid_service',
        'services.plan_projection_service',
        'services.solomon_solver_service',
        'cad_core.bridge',
        'cad_core.dxf_extract',
        'cad_core.fitting',
        'cad_core.layers',
        'cad_core.map_draft_codec',
        'cad_core.native',
        'cad_core.overlay_raster',
        'cad_core.raw_overlay',
        'cad_core.script_pipeline',
        'cad_core.source_jobs',
        'cad_core.terrain',
        'delivery_input.bom_parser',
        'delivery_input.compiler',
        'delivery_input.mapping',
        'delivery_input.plan_parser',
        'delivery_input.preprocessor',
        'delivery_input.synthetic',
        'delivery_input.xlsx',
        'ortools.sat.python.cp_model',
        'ortools.util.python.sorted_interval_list',
        'ezdxf',
        'shapely',
        'jsonschema',
    ]
    excludes = [
        'PySide6', 'PyQt5', 'PyQt6', 'playwright', 'ruff',
        'tkinter', '_tkinter', 'matplotlib', 'scipy', 'IPython',
    ]
    cmd = [
        str(pyinstaller_exe),
        '--noconfirm',
        '--clean',
        '--onedir',
        '--console',
        '--name', APP_NAME,
        '--distpath', str(dist_dir),
        '--workpath', str(work_dir),
        '--specpath', str(spec_dir),
        '--paths', str(ROOT),
        '--collect-all', 'ortools',
        '--collect-all', 'numpy',
        '--collect-all', 'shapely',
        '--collect-submodules', 'core',
        '--collect-submodules', 'persistence',
        '--collect-submodules', 'cad_core',
        '--collect-submodules', 'services',
        '--collect-submodules', 'web_api',
        '--collect-submodules', 'delivery_input',
        '--collect-submodules', 'solvers',
    ]
    for src, dst in data_pairs:
        if src.exists():
            cmd.extend(['--add-data', f'{src}{sep}{dst}'])
    for mod in hidden_imports:
        cmd.extend(['--hidden-import', mod])
    for ex in excludes:
        cmd.extend(['--exclude-module', ex])
    cmd.append(str(ROOT / 'app.py'))
    return cmd


def compile_setup_stub(stub_exe: Path) -> None:
    csc = find_csc()
    cs_src = ROOT / 'tools' / 'installer' / 'SetupStub.cs'
    cmd = [
        str(csc),
        '/nologo',
        '/target:winexe',
        '/optimize+',
        '/platform:x64',
        '/r:System.dll',
        '/r:System.Drawing.dll',
        '/r:System.Windows.Forms.dll',
        '/r:System.IO.Compression.dll',
        '/r:System.IO.Compression.FileSystem.dll',
        f'/out:{stub_exe}',
        str(cs_src),
    ]
    subprocess.run(cmd, check=True, cwd=str(ROOT))


def build_installer_exe(stub_exe: Path, app_dir: Path, vc_redist: Path, out_installer: Path) -> dict:
    payload_zip = out_installer.with_suffix('.payload.zip')
    if payload_zip.exists():
        payload_zip.unlink()
    file_count = 0
    with zipfile.ZipFile(payload_zip, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in sorted(app_dir.rglob('*')):
            if not p.is_file() or '__pycache__' in p.parts:
                continue
            rel = p.relative_to(app_dir).as_posix()
            zf.write(p, f'app/{rel}')
            file_count += 1
        if vc_redist.is_file():
            zf.write(vc_redist, 'redist/vc_redist.x64.exe')
            file_count += 1

    # Self-extracting PE + ZIP payload + 20-byte TYZ1 footer (<zip_offset:Q><zip_length:Q>TYZ1)
    stub_bytes = stub_exe.read_bytes()
    zip_offset = len(stub_bytes)
    zip_length = payload_zip.stat().st_size
    with out_installer.open('wb') as out_f:
        out_f.write(stub_bytes)
        with payload_zip.open('rb') as z_in:
            shutil.copyfileobj(z_in, out_f, length=4 * 1024 * 1024)
        out_f.write(struct.pack('<QQ4s', zip_offset, zip_length, b'TYZ1'))
    payload_zip.unlink(missing_ok=True)
    return {
        'installer_exe': str(out_installer),
        'installer_bytes': out_installer.stat().st_size,
        'installer_sha256': sha256_file(out_installer),
        'embedded_files': file_count,
        'vc_redist_bundled': vc_redist.is_file(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description='构建架修物流规划系统 Windows EXE 与一体化安装包')
    parser.add_argument('--version', default=DEFAULT_VERSION)
    parser.add_argument('--build-venv', type=Path, default=ROOT / '.cache' / 'build_venv')
    parser.add_argument('--vc-redist', type=Path, default=ROOT / '.cache' / 'redist' / 'vc_redist.x64.exe')
    parser.add_argument('--source-db', type=Path, default=ROOT / 'data' / 'logistics.sqlite3')
    parser.add_argument('--output-root', type=Path, default=ROOT / 'releases')
    args = parser.parse_args()

    pyinstaller_exe = args.build_venv / 'Scripts' / 'pyinstaller.exe'
    if not pyinstaller_exe.is_file():
        raise FileNotFoundError(f'缺少构建环境 PyInstaller：{pyinstaller_exe}')
    if not args.vc_redist.is_file():
        raise FileNotFoundError(f'缺少 VC++ 运行库安装包：{args.vc_redist}')

    release_dir = (args.output_root / f'{APP_NAME}_{args.version}').resolve()
    if release_dir.exists():
        shutil.rmtree(release_dir)
    release_dir.mkdir(parents=True, exist_ok=True)

    build_tmp = ROOT / '.cache' / 'pyinstaller_build'
    if build_tmp.exists():
        shutil.rmtree(build_tmp)
    build_tmp.mkdir(parents=True, exist_ok=True)

    print('[1/4] 正在使用 PyInstaller 打包主程序 EXE (--onedir)…', flush=True)
    py_cmd = collect_pyinstaller_cmd(
        pyinstaller_exe,
        dist_dir=release_dir,
        work_dir=build_tmp / 'work',
        spec_dir=build_tmp / 'spec',
    )
    subprocess.run(py_cmd, check=True, cwd=str(ROOT))
    app_dir = release_dir / APP_NAME
    app_exe = app_dir / f'{APP_NAME}.exe'
    if not app_exe.is_file():
        raise RuntimeError(f'PyInstaller 未生成预期可执行文件：{app_exe}')

    print('[2/4] 正在生成“仅含地图数据”的纯净初始种子库…', flush=True)
    seed_summary = create_map_only_seed(
        args.source_db,
        app_dir / 'seed_data',
        env_mode='trial',
        dataset_label='示范架修车间',
    )
    manual_src = ROOT / 'docs' / '开发文档、说明书' / '操作手册.md'
    if manual_src.is_file():
        shutil.copy2(manual_src, app_dir / '操作手册.md')

    print('[3/4] 正在编译 Windows 一体化图形安装向导并合成单文件安装包 EXE…', flush=True)
    stub_exe = build_tmp / 'SetupStub.exe'
    compile_setup_stub(stub_exe)
    installer_exe = release_dir / f'{APP_NAME}_安装包_{args.version}.exe'
    installer_info = build_installer_exe(stub_exe, app_dir, args.vc_redist, installer_exe)

    print('[4/4] 正在写入构建清单 manifest.json…', flush=True)
    git_head = ''
    try:
        git_head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=str(ROOT), text=True).strip()
    except Exception:
        pass
    manifest = {
        'app_name': APP_NAME,
        'version': args.version,
        'built_at': datetime.now().astimezone().isoformat(timespec='seconds'),
        'git_head': git_head,
        'app_exe': f'{APP_NAME}/{APP_NAME}.exe',
        'app_exe_sha256': sha256_file(app_exe),
        'app_dir_total_bytes': sum(p.stat().st_size for p in app_dir.rglob('*') if p.is_file()),
        'seed_migration': seed_summary,
        'installer': installer_info,
    }
    (release_dir / 'manifest.json').write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + '\n',
        encoding='utf-8',
    )
    shutil.rmtree(build_tmp, ignore_errors=True)
    print(json.dumps(manifest, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
