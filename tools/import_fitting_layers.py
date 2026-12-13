"""Turn a cleaned layer selection into a loadable system drawing."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cad_workbench import raw_json
from storage import load_project


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--mode', choices=('native','reference'), default='native',
                        help='native 生成可编辑对象草稿；reference 仅生成矢量参考底图')
    args = parser.parse_args()
    packet = json.loads(args.input.read_text(encoding='utf-8-sig'))
    if args.mode == 'native':
        from cad_native import build_native_project
        project, report = build_native_project(packet)
    else:
        from cad_fitting import build_fitting_project
        project = build_fitting_project(packet)
        report = None
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('xb') as stream:
        stream.write(raw_json(project))
    assert load_project(args.output.read_bytes()) == project
    if report is not None:
        report_path = args.output.with_name(args.output.stem+'-转换报告.json')
        with report_path.open('xb') as stream:
            stream.write(raw_json(report))
    print(json.dumps(dict(output=str(args.output.resolve()),
                         grid=project['layout']['grid'],
                         mode=args.mode, cells=len(project['layout']['cells']),
                         annotations=len(project['layout']['annotations']),
                         layers=[dict(id=g['id'],paths=len(g['paths']),points=len(g['points']))
                                 for g in project['layout']['extensions']['drawing_geometry']['fitting_layers']]),
                     ensure_ascii=False))


if __name__ == '__main__':
    main()
