"""Private bounded solver child for both Solomon benchmark and plant_transport CP-SAT."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import traceback

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _run_plant_worker(in_arg: str, out_arg: str) -> int:
    in_path = Path(in_arg).resolve()
    out_path = Path(out_arg).resolve()
    payload = json.loads(in_path.read_text(encoding='utf-8-sig'))
    import solvers
    result = solvers.solve(payload['snapshot'], payload['options'])
    tmp_path = out_path.with_suffix('.tmp')
    tmp_path.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False), encoding='utf-8')
    tmp_path.replace(out_path)
    return 0


def _run_solomon_worker(db_arg: str, key: str, deadline_arg: str) -> int:
    from solomon_solver import solve

    def deny_original_data(event, arguments):
        if event == 'open' and isinstance(arguments[0], (str, bytes)):
            name = str(arguments[0]).replace('\\', '/').lower()
            if name.endswith(('/c101_vroom.txt', '/benchmark_case.json')):
                raise PermissionError('Solver must use the saved drawing scene, not source text/case')

    sys.addaudithook(deny_original_data)
    from local_data import LocalStore
    store = LocalStore(ROOT, Path(db_arg).parent)

    def publish(result):
        store.put_document('worker_results', key, result)

    request = store.get_document('run_inputs', key)
    result = solve(request['problem'], request['options'], wall_deadline=float(deadline_arg), publish=publish)
    result['engine']['search']['source_data_access'] = 'original C101 text and benchmark_case reads denied by worker audit hook'
    publish(result)
    return 0


if __name__ == '__main__':
    try:
        if len(sys.argv) == 4 and sys.argv[1] == '--plant':
            raise SystemExit(_run_plant_worker(sys.argv[2], sys.argv[3]))
        if len(sys.argv) == 4:
            raise SystemExit(_run_solomon_worker(sys.argv[1], sys.argv[2], sys.argv[3]))
        sys.stderr.write('Usage: solve_worker.py (--plant <in.json> <out.json> | <db_path> <run_key> <deadline>)\n')
        raise SystemExit(2)
    except SystemExit:
        raise
    except Exception as exc:  # pragma: no cover
        traceback.print_exc()
        sys.stderr.write(f'SOLVE_WORKER_ERROR: {type(exc).__name__}: {exc}\n')
        raise SystemExit(1)
