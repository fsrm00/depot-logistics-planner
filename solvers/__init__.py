"""可插拔求解器层：注册表 + 统一调度。

为什么要这一层
--------------
原来 `solomon_solver.solve()` 里直接 `import ortools`，引擎名写死 `ortools_routing`，
想换/加求解器只能改这个文件。用户明确要求「模块化求解器，后面单独设计优化模型」，
所以把「求解」收敛成一个窄接口：

    适配器模块必须提供
        NAME                     引擎名（与 options.engine 对应）
        capabilities()           本适配器自己声明的能力（只转述，不补默认值）
        solve(problem, options, wall_deadline=None, publish=None) -> result

注册与调度都在这里；`solomon_solver` 退化为门面，公开 API 与错误类型保持不变。
内置适配器按需惰性导入，因此没装 OR-Tools 的环境也能导入本模块与读取注册表。
"""
from importlib import import_module

from solomon_problem import ensure, fields

DEFAULT_ENGINE = 'ortools_routing'
_BUILTIN = {
    DEFAULT_ENGINE: 'solvers.ortools_adapter',
    'ortools_cpsat': 'solvers.cpsat_adapter',
}
_registry = {}
_failures = {}


def register(name, module):
    """注册一个适配器模块；同名重复注册会覆盖（供测试或上层替换引擎）。"""
    ensure(isinstance(name, str) and bool(name), 'Engine name must be a non-empty string')
    for attribute in ('NAME', 'capabilities', 'solve'):
        ensure(hasattr(module, attribute), 'Engine adapter missing %s: %s' % (attribute, name))
    ensure(module.NAME == name, 'Engine adapter NAME mismatch: %s != %s' % (module.NAME, name))
    _registry[name] = module
    _failures.pop(name, None)
    return module


def adapter(name=None):
    """取适配器模块；内置适配器首次使用时惰性导入，导入失败保留原因便于定位。"""
    name = name or DEFAULT_ENGINE
    if name not in _registry:
        target = _BUILTIN.get(name)
        ensure(target is not None, 'Unsupported engine: %s (available: %s)'
               % (name, ', '.join(engines()) or 'none'))
        try:
            register(name, import_module(target))
        except ImportError as error:
            _failures[name] = str(error)
            raise
    return _registry[name]


def engines():
    """已注册 + 内置的引擎名，排序后返回（供 capabilities 与错误信息使用）。"""
    return sorted(set(_registry) | set(_BUILTIN))


def engine_failures():
    """已知导入失败的引擎与原因；没试过导入的引擎不在此列。"""
    return dict(_failures)


def capabilities():
    """各引擎自述的汇总；只转述，导入失败的记为 available=false 并附原因。"""
    report = {}
    for name in engines():
        try:
            report[name] = dict(available=True, **(adapter(name).capabilities() or {}))
        except ImportError as error:
            report[name] = dict(available=False, reason=str(error))
    return report


def options_checked(options):
    """通用选项校验：引擎必须已注册，其余取舍范围按引擎口径校验。"""
    import math
    ensure(isinstance(options, dict), 'Expected JSON object')
    engine = options.get('engine', DEFAULT_ENGINE)
    available = engines()
    ensure(engine in available,
           'Unsupported engine: %s (available: %s)' % (engine, ', '.join(available)))
    if engine == 'ortools_cpsat':
        fields(options, (), ('engine', 'time_limit_s', 'seed', 'scale', 'use_greedy_hint', 'num_workers', 'diagnostics_root'))
        result = dict(engine='ortools_cpsat', time_limit_s=20, seed=0, scale=None, use_greedy_hint=True, num_workers=1, diagnostics_root=None)
        result.update(options)
        ensure(type(result['time_limit_s']) in (int, float) and math.isfinite(result['time_limit_s'])
               and 0.1 <= result['time_limit_s'] <= 60, 'time_limit_s must be 0.1..60')
        if result['scale'] is not None:
            ensure(type(result['scale']) is int and 1 <= result['scale'] <= 1000,
                   'scale must be integer 1..1000 or None')
        ensure(type(result['seed']) is int and result['seed'] >= 0, 'seed must be non-negative integer')
        ensure(type(result['use_greedy_hint']) is bool, 'use_greedy_hint must be bool')
        ensure(type(result['num_workers']) is int and 1 <= result['num_workers'] <= 16, 'num_workers must be 1..16')
        if result['diagnostics_root'] is not None:
            ensure(isinstance(result['diagnostics_root'], str) and bool(result['diagnostics_root']),
                   'diagnostics_root must be non-empty string or None')
        return result
    fields(options, (), ('engine', 'time_limit_s', 'seed', 'scale'))
    result = dict(engine=DEFAULT_ENGINE, time_limit_s=20, seed=0, scale=1000)
    result.update(options)
    ensure(type(result['time_limit_s']) in (int, float) and math.isfinite(result['time_limit_s'])
           and 1 <= result['time_limit_s'] <= 60, 'time_limit_s must be 1..60')
    ensure(type(result['scale']) is int and 100 <= result['scale'] <= 100000,
           'scale must be integer 100..100000')
    ensure(type(result['seed']) is int and result['seed'] == 0,
           'Routing adapter only supports seed=0 (no randomized seed guarantee)')
    return result


def solve(problem, options, wall_deadline=None, publish=None):
    """按 options.engine 调度；未指定则用默认引擎。"""
    checked = options_checked(options)
    return adapter(checked['engine']).solve(problem, checked, wall_deadline=wall_deadline, publish=publish)
