"""门面：对外 API 与错误类型保持不变，求解实现已迁到可插拔的 `solvers/` 层。

调用方（benchmark_api / grid_api / tools/solve_worker / tools/grid_plan / tests）
继续 `from solomon_solver import options_checked, solve`，行为不变；
想换或加求解器时改 `solvers/`，不必动这个文件，也不必动调用方。
"""
from solvers import DEFAULT_ENGINE, adapter, engine_failures, engines, register
from solvers import capabilities as engine_capabilities
from solvers import options_checked  # 保持同名再导出，调用方无需改动

__all__ = ['DEFAULT_ENGINE', 'adapter', 'engine_capabilities', 'engine_failures', 'engines',
           'options_checked', 'register', 'solve']


def solve(problem, options, wall_deadline=None, publish=None):
    """按 `options['engine']` 调度到对应适配器；未指定时用默认引擎。"""
    from solvers import solve as dispatch
    return dispatch(problem, options, wall_deadline=wall_deadline, publish=publish)
