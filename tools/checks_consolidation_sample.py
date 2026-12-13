"""Re-solve the retained Depot pilot with and without consolidation, read-only."""
from copy import deepcopy
import hashlib
import json
import sys

from check_runtime import ROOT, run_root

sys.path.insert(0, str(ROOT))
from plant_problem import compile_plant_problem  # noqa: E402
from plant_validation import audit  # noqa: E402
import solvers  # noqa: E402


def main():
    source = ROOT / 'outputs/plant_cases/saved_replays/depot_06car_day11_followup_test.bundle.json'
    original = source.read_bytes()
    bundle = json.loads(original.decode('utf-8-sig'))
    records = {}
    for enabled in (False, True):
        raw = deepcopy(bundle['snapshot'])
        raw['features'] = {**raw.get('features', {}), 'consolidation': enabled}
        snapshot = compile_plant_problem(raw)
        result = solvers.solve(snapshot, {'engine': 'ortools_cpsat', 'time_limit_s': 6, 'num_workers': 1})
        report, _, _ = audit(snapshot, result['actions'], reported_task_events=result['task_events'],
                             reported_objective=result['objective'])
        assert result['status'] in ('FEASIBLE', 'PROVEN_OPTIMAL') and report['valid'], result
        records['consolidated' if enabled else 'unit_load'] = {'snapshot': snapshot, 'result': result}
    before = records['unit_load']['result']['objective']
    after = records['consolidated']['result']['objective']
    assert after['makespan_unload_end'] <= before['makespan_unload_end'] + 1e-7
    assert after['total_distance_m'] < before['total_distance_m']
    assert records['consolidated']['result']['delivery_summary']['trip_count'] == 1
    assert source.read_bytes() == original
    summary = {'source': str(source), 'source_sha256': hashlib.sha256(original).hexdigest(),
               'source_unchanged': True, 'evidence': '保留示范车间底图与两单试点；载荷/装卸时间为原合成参数，非现场验收',
               'before': before, 'after': after,
               'delivery_summary': records['consolidated']['result']['delivery_summary']}
    output = run_root('拼载样例复验-20261207')
    output.mkdir(parents=True, exist_ok=True)
    (output / 'comparison.json').write_text(json.dumps({**summary, 'runs': records}, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
