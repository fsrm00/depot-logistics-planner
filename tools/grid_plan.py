"""Offline grid compile/solve/validate using exactly the HTTP core logic."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def write_new(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False, suffix='.tmp') as stream:
            temporary = Path(stream.name)
            json.dump(value, stream, ensure_ascii=False, allow_nan=False, indent=2)
            stream.write('\n'); stream.flush(); os.fsync(stream.fileno())
        os.link(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main():
    from grid_routing import compile_problem, validate_problem
    from grid_api import GridWorkspace
    from grid_validation import validate_result
    from solomon_solver import options_checked

    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['compile','solve','validate'])
    parser.add_argument('--input', required=True, type=Path)
    parser.add_argument('--result', type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--time-limit', type=float, default=20)
    parser.add_argument('--include-paths', action='store_true')
    args = parser.parse_args()
    if args.include_paths and args.action != 'compile':
        parser.error('--include-paths is only valid with compile')

    def read(path):
        return json.loads(path.read_text(encoding='utf-8-sig'), parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))

    if args.output.exists():
        raise FileExistsError(args.output)
    value = read(args.input)
    if args.action == 'compile':
        output = compile_problem(value, include_paths=args.include_paths)
    else:
        validate_problem(value)
        if args.action == 'validate':
            if args.result is None:
                parser.error('validate requires --result')
            output = validate_result(value, read(args.result))
        else:
            if not 1 <= args.time_limit <= 20:
                parser.error('grid --time-limit must be 1..20')
            output = GridWorkspace().run(value, options_checked(dict(time_limit_s=args.time_limit)))
    write_new(args.output, output)
    print(json.dumps(dict(output=str(args.output.resolve()), action=args.action, status=output.get('status'), valid=output.get('valid')), ensure_ascii=False), flush=True)
    return 1 if args.action == 'validate' and not output['valid'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
