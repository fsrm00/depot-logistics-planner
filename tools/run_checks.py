"""Unified project-local test entry with actual timeouts and durable reports."""
import argparse
import datetime
import json
from pathlib import Path
import shutil
import sys
import time
from uuid import uuid4

from check_runtime import ROOT, output_root, project_python, run_recorded, succeeded

STATE_LABELS_ZH = {
    'passed': '通过',
    'failed': '失败',
    'skipped': '跳过',
    'timeout': '超时',
    'not_run': '未执行',
}


def main():
    parser = argparse.ArgumentParser()
    choices = parser.add_mutually_exclusive_group()
    choices.add_argument('--ui', action='store_true')
    choices.add_argument('--environment', action='store_true')
    choices.add_argument('--all', action='store_true')
    choices.add_argument('--business', action='store_true')
    choices.add_argument('--solomon', action='store_true')
    choices.add_argument('--solomon-data', action='store_true')
    choices.add_argument('--visualization', action='store_true')
    choices.add_argument('--release', action='store_true')
    choices.add_argument('--lint', action='store_true')
    choices.add_argument('--ui-ds', action='store_true')
    choices.add_argument('--ui-biz', action='store_true')
    choices.add_argument('--ui-editability', action='store_true')
    choices.add_argument('--ui-cad', action='store_true')
    choices.add_argument('--linkage', action='store_true')
    choices.add_argument('--solver-diagnostics', action='store_true')
    choices.add_argument('--diagnostics-cleanup', action='store_true')
    choices.add_argument('--task-reachability', action='store_true')
    choices.add_argument('--capabilities', action='store_true')
    choices.add_argument('--path-dataset', action='store_true')
    choices.add_argument('--solver-modular', action='store_true')
    choices.add_argument('--workflow', action='store_true')
    choices.add_argument('--plan-http', action='store_true')
    choices.add_argument('--usability', action='store_true')
    choices.add_argument('--transit', action='store_true')
    choices.add_argument('--grid', action='store_true')
    choices.add_argument('--grid-ui', action='store_true')
    choices.add_argument('--map-import', action='store_true')
    choices.add_argument('--cad-mapping', action='store_true')
    choices.add_argument('--cad-geometry', action='store_true')
    choices.add_argument('--cad-workbench', action='store_true')
    choices.add_argument('--dwg-workflow', action='store_true')
    choices.add_argument('--cad-layers', action='store_true')
    choices.add_argument('--cad-terrain', action='store_true')
    choices.add_argument('--plant', action='store_true')
    choices.add_argument('--daily-plan', action='store_true')
    choices.add_argument('--unified-flow', action='store_true')
    choices.add_argument('--unified', action='store_true')
    choices.add_argument('--database', action='store_true')
    choices.add_argument('--database-unit', action='store_true')
    choices.add_argument('--portal', action='store_true')
    choices.add_argument('--preflight', action='store_true')
    choices.add_argument('--architecture', action='store_true')
    choices.add_argument('--workbench-release', action='store_true')
    parser.add_argument('--timeout', type=int, default=60)
    parser.add_argument('--browser', choices=['chrome', 'msedge', 'chromium'], default='chrome')
    parser.add_argument('--panel-improvements', action='store_true')
    parser.add_argument('--launcher', action='store_true')
    args = parser.parse_args()
    if args.timeout < 1:
        parser.error('--timeout 必须大于 0')
    try:
        python = str(project_python())
    except RuntimeError as error:
        print(str(error), file=sys.stderr)
        return 1
    scene_run = ROOT / 'examples' / 'solomon' / ('r3-' + datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
    release_suites = [
        'lint',
        'environment',
        'architecture',
        'unit_tests',
        'unified_audit',
        'workbench_release',
    ]
    suites = ['transit'] if args.transit else ['usability'] if args.usability else ['lint'] if args.lint else release_suites if args.release else ['ui_ds'] if args.ui_ds else ['ui_biz'] if args.ui_biz else ['workflow'] if args.workflow else ['plan_http'] if args.plan_http else ['visualization_unit','visualization_http'] if args.visualization else ['scene_A', 'scene_B', 'scene_C', 'scene_browser'] if args.solomon else ['environment', 'domain', 'business', 'ui'] if args.all else [
        'ui' if args.ui else 'solomon_data' if args.solomon_data else 'solomon' if args.solomon else 'business' if args.business else 'environment' if args.environment else 'domain']
    grid_run = ROOT / 'examples/grid' / ('s5-' + datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
    if args.grid:
        suites = ['grid_unit','grid_A','grid_B','grid_C','grid_editor','grid_euclidean','visualization_unit']
    if args.ui_editability:
        suites = ['ui_editability']
    if args.grid_ui:
        suites = ['grid_browser']
    if args.map_import:
        suites = ['map_import']
    if args.cad_mapping:
        suites = ['cad_mapping']
    if args.cad_geometry:
        suites = ['cad_geometry']
    if args.cad_workbench:
        suites = ['cad_workbench']
    if args.dwg_workflow:
        suites = ['dwg_workflow']
    if args.cad_layers:
        suites = ['cad_layers']
    if args.cad_terrain:
        suites = ['cad_terrain']
    if args.plant:
        suites = ['plant_unit', 'delivery_unit', 'plant_sample']
    if args.daily_plan:
        suites = ['daily_plan_unit', 'daily_plan_browser']
    if args.unified_flow:
        suites=['unified_flow']
    if args.unified:
        suites=['unified']
    if args.database:
        suites = ['database_unit', 'daily_plan_unit', 'delivery_api_unit']
    if args.database_unit:
        suites = ['database_unit']
    if args.portal:
        suites = ['portal_unit', 'portal_browser']
    if args.preflight:
        suites = ['preflight_unit', 'plant_api_unit']
    if args.ui_cad:
        suites = ['ui_cad']
    if args.linkage:
        suites = ['linkage']
    if args.solver_diagnostics:
        suites = ['solver_diagnostics']
    if args.diagnostics_cleanup:
        suites = ['diagnostics_cleanup']
    if args.task_reachability:
        suites = ['task_reachability']
    if args.capabilities:
        suites = ['capabilities']
    if args.path_dataset:
        suites = ['path_dataset']
    if args.solver_modular:
        suites = ['solver_modular']
    if args.architecture:
        suites = ['architecture']
    if args.workbench_release:
        suites = ['workbench_release']
    passed = True
    results = []
    pipeline_started = time.monotonic()
    halt_remaining = False
    for suite in suites:
        if halt_remaining:
            results.append({
                'suite': suite,
                'five_state': 'not_run',
                'five_state_label': STATE_LABELS_ZH['not_run'],
                'status': STATE_LABELS_ZH['not_run'],
                'exit_code': None,
                'timed_out': False,
                'elapsed_seconds': 0.0,
                'log': None,
            })
            continue
        if suite == 'architecture':
            arguments = ['-m', 'unittest', 'tests.test_architecture', '-v']
        elif suite == 'unit_tests':
            arguments = ['-m', 'unittest', 'discover', '-s', 'tests', '-v']
        elif suite == 'unified_audit':
            arguments = ['tools/audit_unified_system.py']
        elif suite == 'workbench_release':
            arguments = ['tools/checks_workbench_release.py', '--browser', args.browser]
        elif suite == 'preflight_unit':
            arguments = ['-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_plant_preflight.py', '-v']
        elif suite == 'plant_api_unit':
            arguments = ['-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_plant_api.py', '-v']
        elif suite == 'portal_unit':
            arguments = ['-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_portal*.py', '-v']
        elif suite == 'portal_browser':
            arguments = ['tools/checks_portal.py']
        elif suite == 'unified_flow':
            arguments=['tools/unified_flow.py']
        elif suite == 'unified':
            arguments = ['-m','unittest','discover','-s','tests','-p','test_unified*.py','-v']
        elif suite == 'database_unit':
            arguments = ['-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_production_data.py', '-v']
        elif suite == 'delivery_api_unit':
            arguments = ['-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_delivery_api.py', '-v']
        elif suite == 'daily_plan_unit':
            arguments = ['-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_daily_planning.py', '-v']
        elif suite == 'daily_plan_browser':
            arguments = ['tools/checks_daily_plan.py']
        elif suite == 'plant_sample':
            arguments = ['tools/checks_consolidation_sample.py']
        elif suite in ('plant_unit', 'delivery_unit'):
            arguments = ['-m', 'unittest', 'discover', '-s', 'tests', '-p',
                         'test_plant*.py' if suite == 'plant_unit' else 'test_delivery*.py', '-v']
        elif suite == 'cad_terrain':
            arguments = ['-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_cad*.py', '-v']
        elif suite == 'cad_layers':
            arguments = ['tools/checks_cad_layers.py','--browser',args.browser]
        elif suite == 'dwg_workflow':
            arguments = ['tools/checks_dwg_workflow.py', '--browser', args.browser]
        elif suite == 'cad_workbench':
            arguments = ['tools/checks_cad_workbench.py', '--browser', args.browser]
        elif suite == 'ui_editability':
            arguments = ['tools/ui_editability_checks.py', '--browser', args.browser]
        elif suite == 'grid_unit':
            arguments = ['-m','unittest','discover','-s','tests','-p','test_grid.py','-v']
        elif suite in ('grid_editor','grid_euclidean'):
            arguments = ['-m','unittest','discover','-s','tests','-p','test_editor.py' if suite=='grid_editor' else 'test_solomon.py','-v']
        elif suite == 'grid_browser':
            arguments = ['tools/grid_browser_checks.py','--browser',args.browser]
        elif suite == 'map_import':
            arguments = ['tools/checks_import_map_draft.py','--root',str(ROOT)]
        elif suite == 'cad_mapping':
            stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
            arguments = ['tools/checks_cad_mapping.py', '--output', str(ROOT / 'checks' / ('CAD小样-' + stamp))]
        elif suite == 'cad_geometry':
            stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
            arguments = ['tools/checks_cad_geometry.py', '--output', str(ROOT / 'checks' / ('CAD几何-' + stamp))]
        elif suite.startswith('grid_'):
            arguments = ['tools/grid_checks.py','--group',suite.removeprefix('grid_'),'--run-root',str(grid_run)]
        elif suite == 'transit':
            arguments = ['tools/transit_checks.py','--browser',args.browser]
        elif suite == 'usability':
            arguments = ['tools/usability_checks.py','--browser',args.browser]
        elif suite == 'lint':
            arguments = ['-m','ruff','check','grid_routing.py','grid_validation.py','grid_api.py','tools/grid_plan.py','tools/grid_checks.py','tools/grid_fixtures.py','tools/grid_browser_checks.py','app.py','business.py','benchmark_api.py','benchmark_scene.py','solomon_problem.py','solomon_solver.py','solomon_validation.py','solver_diagnostics.py','tools/ui_editability_checks.py','tools/checks_capabilities.py','tools/checks_task_reachability.py','tools/checks_path_dataset.py','tools/build_path_dataset.py','tools/checks_diagnostics_cleanup.py','tools/checks_solver_diagnostics.py','plan_projection.py','domain','commands','storage','tests','tools/workflow_checks.py','tools/usability_checks.py','tools/transit_checks.py','tools/run_checks.py','tools/check_runtime.py','tools/project_plan.py','tools/visualization_checks.py','tools/visualization_fixtures.py','local_data.py','library_api.py','map_library.py','run_store.py','production_data.py','daily_planning.py','delivery_api.py','plant_api.py','plant_preflight.py','plant_map_overlay.py','portal_api.py','trip_sheets.py','solvers/cpsat_adapter.py','cad_source.py','tools/solve_worker.py','tools/foundation_copy.py']
        elif suite in ('ui_ds','ui_biz'):
            arguments = ['tools/'+('ui_checks_ds.py' if suite=='ui_ds' else 'ui_checks_biz.py'),'--root',str(ROOT),'--browser',args.browser]
        elif suite == 'ui_cad':
            arguments = ['tools/ui_checks_cad_promote.py','--root',str(ROOT),'--browser',args.browser]
        elif suite == 'linkage':
            arguments = ['tools/checks_business_linkage.py','--root',str(ROOT)]
        elif suite == 'solver_diagnostics':
            arguments = ['tools/checks_solver_diagnostics.py','--root',str(ROOT)]
        elif suite == 'diagnostics_cleanup':
            arguments = ['tools/checks_diagnostics_cleanup.py']
        elif suite == 'task_reachability':
            arguments = ['tools/checks_task_reachability.py','--root',str(ROOT)]
        elif suite == 'capabilities':
            arguments = ['tools/checks_capabilities.py','--root',str(ROOT),'--browser',args.browser]
        elif suite == 'path_dataset':
            arguments = ['tools/checks_path_dataset.py','--root',str(ROOT)]
        elif suite == 'solver_modular':
            arguments = ['tools/checks_solver_modular.py','--root',str(ROOT)]
        elif suite == 'workflow':
            arguments = ['tools/workflow_checks.py','--browser',args.browser]
        elif suite == 'plan_http':
            arguments = ['tools/ui_checks_plan.py','--root',str(ROOT),'--browser',args.browser]
        elif suite == 'visualization_unit':
            arguments = ['-m','unittest','discover','-s','tests','-p','test_projection.py','-v']
        elif suite == 'visualization_http':
            arguments = ['tools/visualization_checks.py']
        elif suite == 'domain':
            arguments = ['-m', 'unittest', 'discover', '-s', 'tests', '-v']
        elif suite == 'environment':
            arguments = ['tools/environment_checks.py']
        elif suite == 'business':
            arguments = ['tools/business_checks.py']
        elif suite.startswith('scene_'):
            arguments = ['tools/scene_checks.py', '--group', suite.removeprefix('scene_'), '--run-root', str(scene_run), '--browser', args.browser]
        elif suite == 'solomon_data':
            arguments = ['tools/scene_checks.py', '--group', 'A', '--run-root', str(scene_run), '--data-only']
        else:
            arguments = ['tools/ui_checks.py', '--browser', args.browser]
            if args.panel_improvements:
                arguments.append('--panel-improvements')
            if args.launcher:
                arguments.append('--launcher')
        if suite == 'lint':
            arguments.extend([
                'core', 'persistence', 'cad_core', 'services', 'web_api',
                'cad_workbench.py', 'cad_layers.py', 'cad_source.py',
                'local_data.py', 'library_api.py', 'map_library.py', 'run_store.py',
                'production_data.py', 'daily_planning.py', 'delivery_api.py',
                'plant_api.py', 'plant_preflight.py', 'plant_validation.py',
                'plant_consolidation.py', 'portal_api.py',
                'tools/cad_source_extract.py', 'tools/cad_choose_file.py',
                'tools/checks_dwg_workflow.py', 'tools/checks_cad_workbench.py',
                'tools/checks_cad_layers.py', 'tools/solve_worker.py',
                'tools/foundation_copy.py', 'tools/unified_flow.py',
                'tools/audit_unified_system.py', 'tools/checks_workbench_release.py',
                'tools/import_map_draft.py', 'tools/generate_plant_cases.py',
            ])
        isolation = Path(__file__).resolve().parents[1] / 'checks' / 'database_test_runs' / uuid4().hex
        result = run_recorded(suite, [python, '-X', 'utf8', '-u', *arguments], args.timeout,
                              extra_env={'LOGISTICS_TEST_DATA_ROOT': str(isolation)})
        ok = succeeded(result)
        if ok:
            shutil.rmtree(isolation, ignore_errors=True)
        if result.get('timed_out'):
            five_state = 'timeout'
        elif result.get('cancelled'):
            five_state = 'skipped'
        elif ok:
            five_state = 'passed'
        else:
            five_state = 'failed'
        result['suite'] = suite
        result['five_state'] = five_state
        result['five_state_label'] = STATE_LABELS_ZH[five_state]
        results.append(result)
        passed = ok and passed
        if args.solomon and not passed:
            halt_remaining = True
        if args.release and five_state == 'timeout':
            halt_remaining = True

    counts = {k: sum(1 for r in results if r.get('five_state') == k) for k in STATE_LABELS_ZH}
    summary = {
        'passed': passed and counts['failed'] == 0 and counts['timeout'] == 0 and counts['not_run'] == 0,
        'elapsed_seconds': round(time.monotonic() - pipeline_started, 3),
        'five_state_counts': counts,
        'five_state_counts_zh': {STATE_LABELS_ZH[k]: v for k, v in counts.items()},
        'suites': [
            {
                'suite': r.get('suite'),
                'state': r.get('five_state'),
                'state_zh': r.get('five_state_label'),
                'elapsed_seconds': r.get('elapsed_seconds'),
                'exit_code': r.get('exit_code'),
                'log': r.get('log'),
            }
            for r in results
        ],
    }
    if args.release:
        rel_report = output_root() / 'release_latest.json'
        rel_report.parent.mkdir(parents=True, exist_ok=True)
        rel_report.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(
        'FIVE_STATE_SUMMARY '
        + ' '.join(f"{STATE_LABELS_ZH[k]}({k})={counts[k]}" for k in ('passed', 'failed', 'skipped', 'timeout', 'not_run'))
        + f" total_elapsed={summary['elapsed_seconds']}s",
        flush=True,
    )
    if args.grid:
        grid_run.mkdir(parents=True,exist_ok=True)
        (grid_run/'run_checks.json').write_text(json.dumps(dict(passed=passed,suites=results),ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    if args.solomon or args.solomon_data:
        scene_run.mkdir(parents=True, exist_ok=True)
        (scene_run / 'run_checks.json').write_text(json.dumps(dict(passed=passed, suites=results), ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    return 0 if summary['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
