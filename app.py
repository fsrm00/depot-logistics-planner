"""Unified application entrypoint and compatibility shim for web_api.app_server."""
import json as _json
from pathlib import Path as _Path
import sys as _sys


def _dispatch_frozen_plant_worker() -> None:
    in_path = _Path(_sys.argv[2]).resolve()
    out_path = _Path(_sys.argv[3]).resolve()
    payload = _json.loads(in_path.read_text(encoding='utf-8-sig'))
    import solvers
    result = solvers.solve(payload['snapshot'], payload['options'])
    tmp_path = out_path.with_suffix('.tmp')
    tmp_path.write_text(_json.dumps(result, ensure_ascii=False, allow_nan=False), encoding='utf-8')
    tmp_path.replace(out_path)


if __name__ == '__main__' and len(_sys.argv) == 4 and _sys.argv[1] == '--plant-worker':
    _dispatch_frozen_plant_worker()
    raise SystemExit(0)

from web_api import app_server as _impl  # noqa: E402

_sys.modules['app'] = _impl
if __name__ == '__main__':
    _impl.main()
else:
    _sys.modules[__name__] = _impl
