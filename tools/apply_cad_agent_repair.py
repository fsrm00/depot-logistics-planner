"""Apply a source-bound Agent repair plan to a new editable project file."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cad_agent_repair import apply_repair_plan
from storage import encode, load_project


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    raw = args.input.read_bytes()
    plan_raw = args.plan.read_bytes()
    plan = json.loads(plan_raw.decode('utf-8-sig'))
    report_path = args.output.with_name(args.output.stem + '-Agent修复报告.json')
    if args.output.exists() or report_path.exists():
        parser.error('输出项目或修复报告已存在，请选择新文件名')
    project, report = apply_repair_plan(load_project(raw), plan, hashlib.sha256(raw).hexdigest())
    project['project_id'] = uuid4().hex
    project['layout']['id'] = uuid4().hex
    project['name'] = project['layout']['name'] = args.output.stem
    report.update(source_file=str(args.input.resolve()), plan_file=str(args.plan.resolve()),
                  plan_sha256=hashlib.sha256(plan_raw).hexdigest())
    project['layout']['extensions']['cad_agent_repair'] = report
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('xb') as stream:
        stream.write(encode(project).encode('utf-8'))
    assert load_project(args.output.read_bytes()) == project
    with report_path.open('x', encoding='utf-8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
    print(json.dumps(dict(output=str(args.output.resolve()), report=str(report_path.resolve()),
                          changes=report['changed_cell_count'], unresolved=len(report['unresolved'])), ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
