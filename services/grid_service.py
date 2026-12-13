"""Separate saved-grid API and bounded candidate collection; no factory/Euclidean aliasing."""
from copy import deepcopy

from services.benchmark_service import BenchmarkWorkspace
from core.benchmark_scene import digest, scene_reference
from core.grid_routing import (VERSION, MAX_TOTAL_PATH_CELLS, MAX_PATH_JSON_BYTES, GridError,
                          compile_problem, fields, require, shortest_path)
from core.grid_validation import validate_result
from services.solomon_solver_service import engine_capabilities, engines, options_checked
from core.solver_diagnostics import SolverFailure


def capabilities():
    return dict(version=VERSION, mode='grid_vrptw', implemented=True, engines=engines(), max_time_limit_s=20,
                engine_capabilities=engine_capabilities(),
                adjacency=4, shortest_path='BFS', max_nodes=101, max_cells=250000, asynchronous=False,
                passable_kinds=['ground','aisle'], blocked_kinds=['wall','obstacle','outside'],
                constraints=['single_depot','homogeneous_fleet','capacity','exactly_once','service_start_windows',
                             'waiting','service_duration','depot_return_deadline','saved_grid_paths'],
                unsupported=['diagonal','physical_speed','vehicle_width','collision','congestion','one_way','shared_tools'],
                limitations=[dict(id='grid.'+item, item=item, reason='网格路由未实现该约束',
                                  evidence='grid_api.capabilities.unsupported') for item in
                             ('diagonal','physical_speed','vehicle_width','collision','congestion','one_way','shared_tools')],
                unsupported_policy='reject', exhaustive=False, physical_interpretation=None,
                view=dict(endpoint='/api/grid/view', method='POST', version=VERSION, source='solved_run_snapshot', read_only=True),
                full_paths=dict(default=False, compile_option='include_paths', max_total_cells=MAX_TOTAL_PATH_CELLS,
                                max_json_bytes=MAX_PATH_JSON_BYTES, byte_encoding='canonical UTF-8 JSON paths value'))


class GridWorkspace(BenchmarkWorkspace):
    def __init__(self):
        super().__init__()
        self._run_views = {}

    @staticmethod
    def solution_set(result):
        return dict(version=VERSION, solution_set_id='set-'+digest([result['input_hash'],result['run_id']])[:24],
                    problem_id=result['problem_id'], input_hash=result['input_hash'], scene_hash=result['scene_hash'],
                    exhaustive=False, candidates=[deepcopy(result)] if result['status'] == 'FEASIBLE' else [], status=result['status'])

    def _remember_result(self, problem, result):
        require(isinstance(result, dict) and all(result.get(key) == problem.get(key) for key in
                ('version','mode','problem_id','input_hash','scene_hash')), '结果与原Snapshot身份/版本不匹配')
        require(problem.get('version') == VERSION and isinstance(result.get('run_id'), str) and bool(result['run_id']), '无效结果版本或run_id')
        view = dict(version=VERSION, snapshot=deepcopy(problem), result=deepcopy(result), solution_set=self.solution_set(result))
        previous = self._run_views.get(result['run_id'])
        require(previous is None or previous == view, 'run_id已绑定其他不可变结果', 'RUN_ID_CONFLICT', 409)
        self.results[result['run_id']] = deepcopy(result)
        self._run_views[result['run_id']] = view

    def dispatch(self, route, data, project, document_id, saved=False):
        if route == 'capabilities':
            fields(data, ())
            return capabilities()
        if route == 'compile':
            fields(data, ('version','document_id','base_revision','scene_hash'), ('include_paths',))
            require(data['version'] == VERSION, '未支持版本')
            require(data['document_id'] == document_id and type(data['base_revision']) is int and data['base_revision'] == project['layout']['revision'],
                    '当前文档/版本冲突', 'REVISION_CONFLICT', 409)
            require(saved, '请先保存/重开当前画板', 'REVISION_CONFLICT', 409)
            require(data['scene_hash'] == scene_reference(project)['scene_hash'], '保存场景hash冲突', 'SCENE_HASH_MISMATCH', 409)
            problem = compile_problem(project, include_paths=data.get('include_paths', False))
            self.problems[problem['problem_id']] = problem
            return deepcopy(problem)
        if route == 'view':
            fields(data, ('run_id',), ('version',))
            require(data.get('version', VERSION) == VERSION, '未支持view版本', 'UNSUPPORTED_VERSION')
            require(isinstance(data['run_id'], str) and data['run_id'] in self._run_views, '未知运行；view缓存仅当前服务有效', 'UNKNOWN_RUN', 404)
            return deepcopy(self._run_views[data['run_id']])
        if route in ('result', 'solution_set'):
            fields(data, ('run_id',))
            require(isinstance(data['run_id'], str) and data['run_id'] in self.results, '未知运行；缓存仅当前服务有效', 'UNKNOWN_RUN', 404)
            result = deepcopy(self.results[data['run_id']])
            if route == 'result':
                return result
            return self.solution_set(result)
        require(route in ('solve','validate','path'), '未知grid端点')
        required = ('version','problem_id','input_hash')
        fields(data, (*required, 'options') if route == 'solve' else (*required,'result') if route == 'validate' else (*required,'from_node_id','to_node_id'))
        require(data['version'] == VERSION, '未支持版本')
        require(isinstance(data['problem_id'], str) and data['problem_id'] in self.problems, '未知问题；请先编译', 'UNKNOWN_PROBLEM', 404)
        problem = self.problems[data['problem_id']]
        require(data['input_hash'] == problem['input_hash'], '输入hash冲突', 'SCENE_HASH_MISMATCH', 409)
        if route == 'validate':
            return validate_result(problem, data['result'])
        if route == 'path':
            return shortest_path(problem, data['from_node_id'], data['to_node_id'])
        try:
            options = options_checked(data['options'])
            require(options['time_limit_s'] <= 20, '首版grid总求解预算最多20秒')
            result = self.run(problem, options)
        except GridError:
            raise
        except SolverFailure as failure:
            # 求解侧失败按自己的码返回（500），不要压成「字段不合法」的 400：
            # 那会把真实执行异常和坏输入混为一谈，事后也无法定位。
            raise GridError(failure.code, str(failure), status=failure.status,
                            details=failure.details) from failure
        except ValueError as error:
            raise GridError('INVALID_GRID_INPUT', str(error)) from error
        if result['status'] == 'FEASIBLE':
            require(validate_result(problem, result)['valid'], '父进程独立验算未通过')
        self._remember_result(problem, result)
        return deepcopy(result)
