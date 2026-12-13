"""Offline projection using the same pure adapter as HTTP; no solver invocation."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def main():
    from plan_projection import build_projection

    parser=argparse.ArgumentParser()
    parser.add_argument('--snapshot',type=Path,required=True)
    parser.add_argument('--result',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    def read(path):
        return json.loads(path.read_text(encoding='utf-8-sig'),parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
    projection=build_projection(read(args.snapshot),read(args.result))
    args.output.parent.mkdir(parents=True,exist_ok=True)
    temporary=None
    try:
        with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=args.output.parent,delete=False,suffix='.tmp') as stream:
            temporary=Path(stream.name)
            json.dump(projection,stream,ensure_ascii=False,indent=2,allow_nan=False)
            stream.write('\n');stream.flush();os.fsync(stream.fileno())
        os.link(temporary,args.output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    print(json.dumps(dict(output=str(args.output.resolve()),identity=projection['identity']),ensure_ascii=False),flush=True)
    return 0


if __name__=='__main__':
    raise SystemExit(main())
