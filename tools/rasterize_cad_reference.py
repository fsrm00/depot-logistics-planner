"""将 CAD 参考线按配置直接转成系统五类地形格；默认从空白地形开始。"""
import argparse
import hashlib
import json
from pathlib import Path
import sys
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cad_terrain import inventory, rasterize_reference
from storage import encode, load_project


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--rules', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--inventory', action='store_true', help='只列出可选择的参考组及原 CAD 图层')
    args = parser.parse_args()
    raw = args.input.read_bytes()
    data = json.loads(raw.decode('utf-8-sig'))
    if data.get('format') == 'CadFittingLayers':
        from cad_fitting import build_fitting_project
        project = build_fitting_project(data)
    else:
        project = load_project(raw)
    if args.inventory:
        print(json.dumps(inventory(project), ensure_ascii=False, indent=2))
        return 0
    if not args.rules or not args.output:
        parser.error('转换需要 --rules 和 --output')
    report_path = args.output.with_name(args.output.stem + '-转换报告.json')
    if args.output.exists() or report_path.exists():
        parser.error('输出项目或转换报告已存在，请指定新文件；不会覆盖')
    config = json.loads(args.rules.read_text(encoding='utf-8-sig'))
    converted, report = rasterize_reference(project, config)
    converted['project_id'] = uuid4().hex
    converted['layout']['id'] = uuid4().hex
    converted['name'] = converted['layout']['name'] = args.output.stem
    report['source_file'] = str(args.input.resolve())
    report['source_file_sha256'] = hashlib.sha256(raw).hexdigest()
    report['rules_file'] = str(args.rules.resolve())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation also protects against concurrent editing sessions.
    with args.output.open('xb') as stream:
        stream.write(encode(converted).encode('utf-8'))
    if load_project(args.output.read_bytes()) != converted:
        raise RuntimeError('项目回读不一致')
    with report_path.open('x', encoding='utf-8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
    print(json.dumps(dict(output=str(args.output.resolve()), report=str(report_path.resolve()),
                          terrain_counts=report['terrain_counts'], base=report['base'],
                          inherited_cells=report['inherited_cell_count']), ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
