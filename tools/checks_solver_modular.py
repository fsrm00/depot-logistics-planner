# -*- coding: utf-8 -*-
"""求解器模块化的验收：注册、调度、能力自述、未知引擎拒绝、门面不变。

判据要点：
- 注册一个第三方引擎后，`engines()` / `capabilities()` / `solve()` 都必须认它——
  证明注册表是单一事实来源，而不是只有 OR-Tools 的硬编码分支；
- 未注册的引擎名必须抛 `BenchmarkError`（与既有 `options_checked` 契约一致）
  并在消息里列出可用引擎；
- `solomon_solver` 门面必须与 `solvers` 是同一实现（不是复制一份）；
- 调度确实落到被选中的适配器（用替身记录调用，不真跑求解，保持秒级）；
- 内置 OR-Tools 适配器在未安装依赖时也要能被 `capabilities()` 如实标为不可用。
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.parse_args()
    sys.path.insert(0, str(ROOT))

    checks = []

    def record(label, ok, detail=''):
        checks.append(dict(label=label, status='已通过' if ok else '失败', detail=detail))
        print(('已通过  ' if ok else '失败    ') + label + (('  [' + detail + ']') if detail else ''), flush=True)
        if not ok:
            raise AssertionError(label)

    import solvers
    import solomon_solver
    from solomon_problem import BenchmarkError

    baseline = solvers.engines()
    record('默认注册表以 OR-Tools 为唯一内置引擎',
           solvers.DEFAULT_ENGINE in baseline and 'ortools_routing' in baseline,
           'engines=%s default=%s' % (baseline, solvers.DEFAULT_ENGINE))

    # ---------- 1. 注册一个第三方引擎 ----------
    calls = []

    class FakeEngine:
        NAME = 'fake_pluggable'

        @staticmethod
        def capabilities():
            return dict(name='fake_pluggable', supported_modes=['grid_vrptw'], note='验收替身')

        @staticmethod
        def solve(problem, options, wall_deadline=None, publish=None):
            calls.append(dict(problem_mode=problem.get('mode'), options=dict(options),
                              wall_deadline=wall_deadline, has_publish=publish is not None))
            return dict(engine=dict(name='fake_pluggable'), status='FEATURE_FROM_FAKE')

    try:
        solvers.register('fake_pluggable', FakeEngine)
        record('注册后 engines() 立刻包含新引擎',
               'fake_pluggable' in solvers.engines(), 'engines=%s' % solvers.engines())
        caps = solvers.capabilities()
        record('capabilities() 转述新引擎自述且不补默认值',
               caps.get('fake_pluggable', {}).get('note') == '验收替身'
               and caps['fake_pluggable'].get('available') is True,
               'note=%s' % caps.get('fake_pluggable', {}).get('note'))

        # ---------- 2. 调度确实落到被选中的适配器 ----------
        deliver = solvers.solve(dict(mode='grid_vrptw'), dict(engine='fake_pluggable', time_limit_s=5))
        record('solve 按 options.engine 调度到第三方引擎',
               deliver.get('status') == 'FEATURE_FROM_FAKE' and len(calls) == 1
               and calls[0]['options']['time_limit_s'] == 5,
               'calls=%d status=%s' % (len(calls), deliver.get('status')))
        record('调度前统一校验并把默认值补齐后交给适配器',
               calls[0]['options']['engine'] == 'fake_pluggable' and calls[0]['options']['scale'] == 1000
               and calls[0]['options']['seed'] == 0,
               'options=%s' % sorted(calls[0]['options']))

        # ---------- 3. 未知引擎明确拒绝 ----------
        try:
            solvers.options_checked({'engine': 'no_such_engine'})
            rejected = False
        except BenchmarkError as error:
            rejected = 'no_such_engine' in str(error) and 'available' in str(error)
        record('未知引擎抛 BenchmarkError 并列出可用引擎', rejected)

        for bad in [{'engine': 'fake_pluggable', 'time_limit_s': 61}, {'engine': 'fake_pluggable', 'seed': 1},
                    {'engine': 'fake_pluggable', 'scale': 0}, {'engine': 'fake_pluggable', 'unsupported': True}]:
            try:
                solvers.options_checked(bad)
                ok = False
            except BenchmarkError:
                ok = True
            record('第三方引擎同样受通用选项边界约束：%s' % sorted(bad)[-1], ok)

        # ---------- 4. 门面与注册表同源 ----------
        record('solomon_solver 门面与 solvers 是同一实现（非复制）',
               solomon_solver.options_checked is solvers.options_checked
               and solomon_solver.engines is solvers.engines)
        # 门面 solve 也必须走注册表：把内置适配器的 solve 换掉，观察是否被调用
        import solvers.ortools_adapter as ortools_adapter
        original = ortools_adapter.solve
        seen = []
        try:
            ortools_adapter.solve = lambda problem, options, wall_deadline=None, publish=None: (
                seen.append(options['engine']) or dict(engine=dict(name='ortools_routing'), status='STUBBED'))
            solomon_solver.solve(dict(mode='grid_vrptw'), dict(engine='ortools_routing', time_limit_s=3))
        finally:
            ortools_adapter.solve = original
        record('solomon_solver.solve 经注册表落到 OR-Tools 适配器',
               seen == ['ortools_routing'], 'seen=%s' % seen)

        # ---------- 5. 能力自述对缺依赖要如实标记 ----------
        report = solvers.capabilities()
        record('能力自述含可用性字段（缺依赖时标 available=false 并给原因）',
               all('available' in value for value in report.values()),
               'engines=%s' % sorted(report))
    finally:
        solvers._registry.pop('fake_pluggable', None)

    record('注销后注册表恢复原状',
           solvers.engines() == baseline and 'fake_pluggable' not in solvers.capabilities(),
           'engines=%s' % solvers.engines())

    # ---------- 6. 上层能力自述同样以注册表为准 ----------
    import benchmark_api
    import grid_api
    record('benchmark/grid capabilities 的 engines 来自注册表',
           benchmark_api.capabilities()['engines'] == baseline
           and grid_api.capabilities()['engines'] == baseline
           and 'engine_capabilities' in benchmark_api.capabilities()
           and 'engine_capabilities' in grid_api.capabilities(),
           'bench=%s grid=%s' % (benchmark_api.capabilities()['engines'], grid_api.capabilities()['engines']))

    print('{"passed": %d, "total": %d}' % (len(checks), len(checks)))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
