"""Token-protected synchronous benchmark API; factory compiler remains separate."""
from copy import deepcopy
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

from core.solomon_problem import VERSION, compile_problem, ensure, fields
from services.solomon_solver_service import engine_capabilities, engines, options_checked
from core.vrptw_validation import validate_result
from core.benchmark_scene import scene_reference
from core.solver_diagnostics import (SolverExecutionFailed, SolverFailure, SolverOutputInvalid,
                                summarise, write_attempt)

ROOT = Path(__file__).resolve().parents[1]


def doctor_details(attempt_id, attempt, worker_log, stage='run', extra=None):
    """组装回给调用方的诊断摘要：可定位、脱敏、有上限，且不改求解身份。"""
    details = dict(attempt_id=attempt_id, stage=stage,
                   exit_code=attempt.get('exit_code'), timed_out=attempt.get('timed_out'),
                   pid=attempt.get('pid'), budget_s=attempt.get('budget_s'),
                   stderr_summary=summarise(worker_log))
    if extra:
        details.update(extra)
    return details


def capabilities():
    return dict(version=VERSION, mode='solomon_vrptw', instances=['C101'], implemented=True,
                engines=engines(), max_time_limit_s=60, asynchronous=False,
                engine_capabilities=engine_capabilities(),
                constraints=['single_depot', 'homogeneous_fleet', 'capacity', 'exactly_once', 'service_start_windows',
                             'waiting', 'service_duration', 'depot_return_deadline'],
                unsupported_policy='reject', factory_compiler_implemented=False,
                limitations=[dict(id='benchmark.factory_compiler', item='工厂级编译器',
                                  reason='只实现 C101 专用编译，未实现通用工厂图纸编译',
                                  evidence='benchmark_api.capabilities.factory_compiler_implemented')])


class BenchmarkWorkspace:
    def __init__(self):
        self.problems = {}
        self.results = {}

    def dispatch(self, route, data, project, document_id, saved=False):
        if route == 'solver/capabilities':
            fields(data, ())
            return capabilities()
        if route in ('compile', 'compile_scene'):
            fields(data, ('version', 'document_id', 'base_revision', 'scene_hash'))
            ensure(data['version'] == VERSION, 'Unsupported version')
            ensure(data['document_id'] == document_id and type(data['base_revision']) is int and data['base_revision'] == project['layout']['revision'], 'Layout document/revision conflict')
            ensure(saved, 'Save or reopen the scene before compiling; dirty scene rejected')
            ensure(data['scene_hash'] == scene_reference(project)['scene_hash'], 'Saved scene hash conflict')
            problem = compile_problem(project)
            self.problems[problem['problem_id']] = problem
            return deepcopy(problem)
        if route == 'result':
            fields(data, ('run_id',))
            ensure(isinstance(data['run_id'], str) and data['run_id'] in self.results, 'Unknown run_id')
            return deepcopy(self.results[data['run_id']])
        ensure(route in ('solve', 'validate'), 'Unknown benchmark endpoint')
        fields(data, ('version', 'problem_id', 'input_hash', 'options' if route == 'solve' else 'result'))
        ensure(data['version'] == VERSION, 'Unsupported version')
        ensure(isinstance(data['problem_id'], str) and data['problem_id'] in self.problems, 'Unknown problem_id; compile first')
        problem = self.problems[data['problem_id']]
        ensure(data['input_hash'] == problem['input_hash'], 'input_hash mismatch')
        if route == 'validate':
            return validate_result(problem, data['result'])
        options = options_checked(data['options'])
        result = self.run(problem, options)
        self.results[result['run_id']] = result
        return deepcopy(result)

    def run(self, problem, options):
        import persistence.run_repo as run_store
        if not hasattr(self,'store'):
            from persistence.local_store import LocalStore
            self.store=LocalStore(ROOT)
            self.kind='benchmark'
        return run_store.run(self.store,self.kind,dict(problem=problem,options=options),
                             lambda key:self._compute(problem,options,key))

    def _compute(self, problem, options, attempt_id):
        temporary = ROOT / '.cache' / 'solver'
        temporary.mkdir(parents=True, exist_ok=True)
        started = time.perf_counter()
        attempt = dict(problem_id=problem['problem_id'], input_hash=problem['input_hash'],
                       scene_hash=problem['scene_hash'], mode=problem['mode'], options=options,
                       interpreter=sys.executable, started_at=time.strftime('%Y-%m-%dT%H:%M:%S%z'),
                       budget_s=options['time_limit_s'])
        worker_log = ''
        classification = 'running'
        error = None
        try:
            with tempfile.TemporaryDirectory(prefix='求解_', dir=temporary) as directory:
                deadline = started + options['time_limit_s']
                command = [sys.executable, '-X', 'utf8', '-u', str(ROOT / 'tools' / 'solve_worker.py'), str(self.store.path), attempt_id, str(deadline)]
                attempt['command'] = [str(value) for value in command]
                attempt['cwd'] = str(ROOT)
                timed_out = False
                with (Path(directory) / 'worker.log').open('wb') as log:
                    process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, cwd=ROOT)
                    attempt['pid'] = process.pid
                    try:
                        process.wait(timeout=max(0.001, deadline - time.perf_counter()))
                    except subprocess.TimeoutExpired:
                        timed_out = True
                        if sys.platform == 'win32':
                            subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], timeout=5, stdout=log, stderr=subprocess.STDOUT)
                        else:
                            process.kill()
                        process.wait(timeout=5)
                attempt['timed_out'] = timed_out
                attempt['exit_code'] = process.returncode
                worker_log = (Path(directory) / 'worker.log').read_text(encoding='utf-8-sig', errors='replace')
                # 合法截止且没有产出：正常「没找到解」，不是异常，也不证明不可行。
                has_output=attempt_id in self.store.document_keys('worker_results')
                if timed_out and not has_output:
                    classification = 'timeout_without_incumbent'
                    return dict(version=VERSION, run_id=uuid4().hex, problem_id=problem['problem_id'], input_hash=problem['input_hash'],
                                    mode=problem['mode'], scene_hash=problem['scene_hash'], geometry_source=problem['geometry_source'],
                                    attributes_source=problem['attributes_source'], status='NO_SOLUTION_FOUND', objective=None, routes=[], unserved=problem['node_ids'][1:],
                                    engine=dict(name='ortools_routing', options=options), elapsed_s=time.perf_counter() - started,
                                    independent_validation=dict(valid=False, violations=['Solver wall-clock timeout'], tolerance=1e-7), warnings=['Search timed out, not a proof of infeasibility'])
                if not has_output:
                    # 没有输出且不是我们按预算杀的：worker 真的没跑成（起不来/崩溃）。
                    classification = 'worker_execution_failed'
                    raise SolverExecutionFailed(
                        'Solver worker did not produce a result',
                        details=doctor_details(attempt_id, attempt, worker_log, stage='run'))
                try:
                    result = self.store.get_document('worker_results',attempt_id)
                except (OSError, ValueError) as failure:
                    classification = 'worker_output_unreadable'
                    raise SolverOutputInvalid(
                        'Solver worker output is not readable JSON',
                        details=doctor_details(attempt_id, attempt, worker_log + '\n' + str(failure), stage='readback')) from failure
                if not isinstance(result, dict):
                    classification = 'worker_output_unreadable'
                    raise SolverOutputInvalid('Solver worker output is not an object',
                                              details=doctor_details(attempt_id, attempt, worker_log, stage='readback'))
                if result.get('status') == 'FEASIBLE':
                    validation = validate_result(problem, result)
                    if not validation['valid']:
                        classification = 'independent_validation_failed'
                        raise SolverOutputInvalid(
                            'Independent validation rejected engine output',
                            details=doctor_details(attempt_id, attempt, worker_log, stage='revalidate',
                                                   extra=dict(violations=validation['violations'][:10])))
                    if timed_out or process.returncode != 0:
                        result['engine']['search']['termination_reason'] = 'wall_clock_cutoff_incumbent_retained' if timed_out else 'worker_error_incumbent_retained'
                        result['warnings'].append('Search stopped; returning persisted incumbent after independent parent revalidation. No infeasibility proof.')
                    classification = 'feasible'
                else:
                    # 非 FEASIBLE：只要不是「非预期非零退出」，就是正常搜完/截止没拿到 incumbent。
                    if process.returncode != 0 and not timed_out:
                        classification = 'worker_execution_failed'
                        raise SolverExecutionFailed(
                            'Solver worker exited with an unexpected error',
                            details=doctor_details(attempt_id, attempt, worker_log, stage='run'))
                    classification = 'no_solution_found'
                attempt['status'] = result.get('status')
                result['elapsed_s'] = time.perf_counter() - started
                return result
        except SolverFailure as failure:
            error = failure
            raise
        finally:
            attempt.update(classification=classification,
                           elapsed_s=round(time.perf_counter() - started, 3),
                           ended_at=time.strftime('%Y-%m-%dT%H:%M:%S%z'))
            if error is not None:
                attempt['failure'] = dict(code=getattr(error, 'code', 'SOLVER_EXECUTION_FAILED'),
                                          message=str(error), stage=getattr(error, 'details', {}).get('stage'))
            write_attempt(ROOT, attempt_id, attempt, worker_log)
