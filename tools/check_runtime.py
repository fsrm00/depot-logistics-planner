"""Project interpreter selection and bounded, recorded child processes."""
import datetime
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import time
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]


def output_root():
    """检查产物根目录；`DSH_CHECKS_ROOT` 可把它指向沙箱内可写的目录。

    默认仍是项目内 `checks/`，所以未设置该变量时行为与历史一致。
    受限 Windows 沙箱只允许写入工作区下**新建**的目录，已存在的 `checks/`
    会被拒绝，此时把本变量指向一个新建目录即可完成复验；产物随后由外部
    会话复制回 `checks/` 归档。
    """
    override = os.environ.get('DSH_CHECKS_ROOT')
    return Path(override) if override else ROOT / 'checks'


def run_root(name):
    """某类检查在 `output_root()` 下的运行目录。"""
    return output_root() / name


def project_python():
    python = ROOT / '.venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    if not python.is_file():
        raise RuntimeError('当前工作树缺少 .venv；请用明确的 CPython 执行 tools/prepare_environment.py')
    return python


def source_fingerprints():
    names = ['tools/unified_flow.py', 'tools/foundation_copy.py', 'tests/test_unified.py',
             'run_store.py', 'map_library.py', 'library_api.py', 'ui/library.js', 'ui/parameters.js',
             'ui/parameters.html', 'ui/parameters.css', 'local_data.py','production_data.py','tests/test_production_data.py','ui/completion-review.html','ui/completion-review.js','ui/completion-review.css','grid_routing.py','grid_validation.py','grid_api.py','tools/grid_plan.py','tools/grid_checks.py','tools/grid_fixtures.py','tests/test_grid.py','tools/transit_checks.py','tools/usability_checks.py','ui/workflow.js','ui/scene-editor.html','ui/plan-viewer.html','ui/plan-viewer.js','ui/plan-viewer.css','tools/workflow_checks.py','tools/ui_checks_plan.py','tools/ui_checks_ds.py','tools/ui_checks_biz.py','tools/ui_editability_checks.py','benchmark_scene.py','tools/scene_checks.py','app.py', 'business.py', 'benchmark_api.py', 'solomon_problem.py', 'solomon_solver.py', 'solomon_validation.py', 'solvers/__init__.py', 'solvers/ortools_adapter.py', 'tools/checks_solver_modular.py',
             'plan_projection.py','solver_diagnostics.py','tests/test_projection.py','tools/project_plan.py','tools/visualization_checks.py','tools/visualization_fixtures.py',
             'tools/solomon_c101.py', 'tools/solomon_checks.py', 'tools/solve_worker.py', 'requirements-solver.lock.txt',
             'tools/business_checks.py', 'tools/business_example.py', 'tests/test_business.py',
             'domain/__init__.py', 'commands/__init__.py', 'storage/__init__.py',
             'ui/index.html', 'ui/app.js', 'ui/style.css', 'ui/grid-viewer.html', 'ui/grid-viewer.css', 'ui/grid-viewer.js',
             'tools/grid_browser_checks.py', 'tools/import_map_draft.py', 'tools/checks_import_map_draft.py',
             'skills/warehouse-map-import/SKILL.md', 'skills/warehouse-map-import/references/map-draft.md',
             'skills/warehouse-map-import/references/cad-mapping.md',
             'skills/warehouse-map-import/scripts/cad_inventory.scr',
             'skills/warehouse-map-import/scripts/cad_inventory.py',
             'skills/warehouse-map-import/scripts/cad_dxf_inventory.py', 'tools/checks_cad_geometry.py',
             'skills/warehouse-map-import/scripts/export_dxf.scr',
             'skills/warehouse-map-import/scripts/requirements-cad.txt',
             'skills/warehouse-map-import/scripts/standard_to_map_draft.py',
             'skills/warehouse-map-import/scripts/clean_standard_drawing.py',
             'skills/warehouse-map-import/scripts/cad_map.py', 'tools/checks_cad_mapping.py',
             'tools/run_checks.py', 'tools/ui_checks.py',
             'tools/check_runtime.py', 'tools/environment_checks.py', 'tools/prepare_environment.py',
             'requirements-dev.lock.txt', '启动场地绘制.cmd']
    names.extend(['ui/completion-calendar.html','ui/completion-calendar.js','ui/completion-calendar.css','ui/production-extras.js','ui/vehicle-progress.js','ui/vehicle-progress.css'])
    names.extend(['cad_workbench.py','ui/cad-workbench.html','ui/cad-workbench.js','ui/cad-workbench.css','tools/checks_cad_workbench.py'])
    names.extend(['cad_source.py','tools/cad_source_extract.py','tools/cad_choose_file.py','ui/cad-simple.js','tools/checks_dwg_workflow.py'])
    names.extend(['cad_layers.py','ui/cad-layers.js','tools/checks_cad_layers.py'])
    names.extend(['cad_fitting.py','cad_native.py','tools/import_fitting_layers.py'])
    names.extend(['cad_terrain.py','tools/rasterize_cad_reference.py','tests/test_cad_terrain.py'])
    names.append('cad_corridor.py')
    names.extend(['cad_agent_repair.py','tools/apply_cad_agent_repair.py','tests/test_cad_agent_repair.py'])
    names.extend(['cad_script_pipeline.py','ui/cad-output-repair.js','tests/test_cad_pipeline.py'])
    names.extend(['cad_raw_overlay.py','tests/test_cad_raw_overlay.py'])
    names.extend(['plant_problem.py', 'plant_validation.py', 'plant_consolidation.py',
                  'plant_consolidation_validation.py', 'solvers/cpsat_adapter.py', 'plant_api.py',
                  'delivery_input/synthetic.py', 'tests/test_plant_consolidation.py',
                  'tests/test_plant_map_overlay.py', 'ui/plant-viewer.js', 'ui/plant-viewer.html',
                  'ui/plant-viewer.css'])
    names.append('tools/checks_consolidation_sample.py')
    names.extend(['daily_planning.py', 'delivery_api.py', 'ui/daily-plan.html',
                  'ui/daily-plan.js', 'ui/daily-plan.css', 'tests/test_daily_planning.py',
                  'tools/checks_daily_plan.py'])
    names.extend(['portal_api.py', 'tests/test_portal_api.py', 'tests/test_portal_integration.py', 'tools/checks_portal.py',
                  'ui/portal.html', 'ui/portal.css', 'ui/portal-common.js',
                  'ui/portal-home.js', 'ui/portal-nav.js', 'ui/domain-page.js',
                  'ui/foundation.html', 'ui/production.html', 'ui/logistics.html'])
    names.extend(['plant_preflight.py', 'plant_map_overlay.py', 'tests/test_plant_preflight.py'])
    return {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
            for name in names if (ROOT / name).is_file()}


def run_recorded(name, command, timeout, directory=None, extra_env=None, cancel_event=None):
    if timeout <= 0:
        raise ValueError('timeout 必须大于 0')
    logs = directory or output_root()
    logs.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    stem = f'{name}_{stamp}_{uuid4().hex[:6]}'
    log_path = logs / f'{stem}.log'
    result_path = logs / f'{stem}_result.json'
    started = time.perf_counter()
    result = dict(command=[str(value) for value in command], cwd=str(ROOT), pid=None,
                  start=datetime.datetime.now().astimezone().isoformat(), timeout_seconds=timeout,
                  timed_out=False, exit_code=None, log=str(log_path), source_sha256=source_fingerprints())
    temporary = ROOT / '.cache' / 'tmp'
    try:
        temporary.mkdir(parents=True, exist_ok=True)
        probe = temporary / '.write_probe'
        probe.write_text('x', encoding='utf-8')
        probe.unlink()
    except OSError:
        # 受限 Windows 沙箱只允许写工作区下新建的目录；项目内已有 .cache 会被拒绝。
        # 退回外层 TEMP，否则子进程拿到的 TEMP 指向不可写目录。
        fallback = os.environ.get('TEMP') or os.environ.get('TMP')
        temporary = Path(fallback) / 'dsh-checks' / uuid4().hex[:8] if fallback else ROOT / '.cache' / 'tmp'
        try:
            temporary.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    environment = dict(os.environ, PYTHONUTF8='1', PYTHONUNBUFFERED='1', TEMP=str(temporary),
                       TMP=str(temporary), PIP_CACHE_DIR=str(ROOT / '.cache' / 'pip'))
    environment.update(extra_env or {})
    process = None
    with log_path.open('wb') as log:
        try:
            options = dict(creationflags=subprocess.CREATE_NO_WINDOW) if os.name == 'nt' else dict(start_new_session=True)
            process = subprocess.Popen(result['command'], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                                       env=environment, **options)
            result['pid'] = process.pid
            print(f'{name}: PID {process.pid}; timeout {timeout}s; log {log_path}', flush=True)
            try:
                if cancel_event is None:
                    process.wait(timeout=timeout)
                else:
                    deadline=time.monotonic()+timeout
                    while process.poll() is None:
                        if cancel_event.is_set():
                            result['cancelled']=True
                            raise subprocess.TimeoutExpired(command,timeout)
                        remaining=deadline-time.monotonic()
                        if remaining<=0:
                            raise subprocess.TimeoutExpired(command,timeout)
                        try:
                            process.wait(timeout=min(.25,remaining))
                        except subprocess.TimeoutExpired:
                            pass
            except subprocess.TimeoutExpired:
                result['timed_out'] = not result.get('cancelled',False)
                diagnostic = dict(result, elapsed_seconds=round(time.perf_counter() - started, 3))
                (logs / f'{stem}_timeout.json').write_text(json.dumps(diagnostic, ensure_ascii=False, indent=2), encoding='utf-8')
                try:
                    if os.name == 'nt':
                        cleanup = subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                                                 timeout=10, stdout=log, stderr=subprocess.STDOUT)
                        result['cleanup_exit_code'] = cleanup.returncode
                    else:
                        os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired) as error:
                    result['cleanup_error'] = str(error)
            result['exit_code'] = process.poll()
        except OSError as error:
            result['startup_error'] = f'{type(error).__name__}: {error}'
            log.write((result['startup_error'] + '\n').encode('utf-8'))
        finally:
            result.update(end=datetime.datetime.now().astimezone().isoformat(),
                          elapsed_seconds=round(time.perf_counter() - started, 3))
            result['status'] = '已取消' if result.get('cancelled') else '超时' if result['timed_out'] else ('已通过' if result['exit_code'] == 0 else '失败')
            result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(log_path.read_text(encoding='utf-8-sig', errors='replace')[-12000:], flush=True)
    print(json.dumps(dict(result, result_path=str(result_path)), ensure_ascii=False), flush=True)
    return result


def succeeded(result):
    return result['exit_code'] == 0 and not result['timed_out'] and not result.get('cancelled',False)
