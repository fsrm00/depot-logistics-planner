"""import_map_draft.py 短闭环（≤60s）：中文路径 + BOM 输入 → 生成项目 → 回读校验 → 各类拒绝不写盘。

用法：<含 .venv 的根目录>\\.venv\\Scripts\\python.exe -X utf8 -u tools\\checks_import_map_draft.py --root . [--repo-root <master>]
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime
import json
import subprocess
import sys
from pathlib import Path

def sample_map():
    """20x12 的逐格真值；terrain 层必须由互斥矩形表达，故用贪心分解生成 rects。"""
    m = {(c, r): 'T_GROUND' for c in range(1, 19) for r in range(1, 11)}
    for r in range(1, 7):
        m[(5, r)] = 'T_WALL'
    for c in range(6, 11):
        m[(c, 6)] = 'T_WALL'
    for c in range(1, 19):
        m[(c, 8)] = 'T_AISLE'
    for c in range(14, 16):
        for r in range(2, 4):
            m[(c, r)] = 'T_OBSTACLE'
    return m


def rects_for(cells_map, terrain_id):
    """贪心：把同 id 的连通块切成互斥矩形（同层互斥是契约要求，重叠会被拒）。"""
    pending = sorted([p for p, t in cells_map.items() if t == terrain_id], key=lambda p: (p[1], p[0]))
    out = []
    for start in pending:
        if cells_map.get(start) != terrain_id:
            continue
        c0, r0 = start
        c1 = c0
        while cells_map.get((c1 + 1, r0)) == terrain_id:
            c1 += 1
        r1 = r0
        while all(cells_map.get((c, r1 + 1)) == terrain_id for c in range(c0, c1 + 1)):
            r1 += 1
        for c in range(c0, c1 + 1):
            for r in range(r0, r1 + 1):
                del cells_map[(c, r)]
        out.append({"col_start": c0, "row_start": r0, "col_end": c1, "row_end": r1})
    return out


def sample_draft():
    m = sample_map()
    terrain = []
    for terrain_id in ('T_GROUND', 'T_WALL', 'T_OBSTACLE', 'T_AISLE'):
        rects = rects_for(dict(m), terrain_id)
        if rects:
            terrain.append({"terrain_id": terrain_id, "rects": rects})
    return {
        "version": "0.1.0",
        "name": "图纸样例 A 区",
        "source": {"file_name": "样例图纸A.png", "sha256": "a" * 64},
        "calibration": {"basis": "two_point", "meters_per_source_unit": 0.25,
                        "origin": {"x": 0, "y": 0}, "y_axis": "down"},
        "grid": {"columns": 20, "rows": 12},
        "terrain": terrain,
        "zones": [
            {"id": "Z-A", "name": "A 区存储", "category": "storage", "color": "#88BBEE",
             "rects": [{"col_start": 1, "row_start": 1, "col_end": 4, "row_end": 4}]},
            {"id": "Z-B", "name": "B 区暂存", "category": "buffer", "color": "#EEAA88",
             "rects": [{"col_start": 7, "row_start": 8, "col_end": 12, "row_end": 8}]},
        ],
        "locations": [
            {"id": "L-001", "text": "入口", "kind": "door", "anchor": {"col": 2, "row": 9}, "source_ref": "p1"},
            {"id": "L-002", "text": "货位 A-1", "kind": "slot", "anchor": {"col": 2, "row": 2}, "source_ref": "p2"},
            {"id": "L-003", "text": "通道点", "kind": "point", "anchor": {"col": 9, "row": 8}},
        ],
        "unknowns": [{"source_ref": "p9", "reason": "右下角标注模糊，未纳入", "blocking": False}],
    }


def run_cli(args):
    proc = subprocess.run([sys.executable, '-X', 'utf8', '-u', str(args['tool']), '--input', str(args['draft']),
                           '--output', str(args['out']), '--repo-root', str(args['repo'])],
                          capture_output=True, text=True, encoding='utf-8', timeout=30)
    return proc


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, default=Path('.'))
    parser.add_argument('--repo-root', type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    args.repo_root = args.repo_root or root
    tool = root / 'tools' / 'import_map_draft.py'
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    work = root / 'checks' / ('map_draft_' + stamp) / '中文 目录'
    work.mkdir(parents=True)
    checks = []

    def record(label, ok, detail=''):
        checks.append(dict(label=label, status='已通过' if ok else '失败', detail=detail))
        print(('已通过  ' if ok else '失败    ') + label + (('  [' + detail + ']') if detail else ''), flush=True)
        if not ok:
            raise AssertionError(label)

    def write_draft(name, draft, with_bom=True):
        path = work / name
        text = json.dumps(draft, ensure_ascii=False, indent=2) + '\n'
        path.write_bytes(('\ufeff' if with_bom else '').encode('utf-8') + text.encode('utf-8'))
        return path

    out = work / '生成 项目.json'
    draft = sample_draft()
    p = run_cli(dict(tool=tool, draft=write_draft('样例 图纸.json', draft), out=out, repo=args.repo_root))
    record('中文路径 + BOM 输入：成功生成项目并回读通过（exit 0）',
           p.returncode == 0, (p.stdout or p.stderr).replace('\n', ' ')[:120])
    summary = json.loads(p.stdout) if p.returncode == 0 else {}
    record('产物结构：schema 0.2.0、固定五地形、分区/位置/疑点/map_import 齐备',
           summary.get('readback', {}).get('valid') is True and out.exists()
           and summary['readback']['schema_version'] == '0.2.0'
           and summary['readback']['zones'] == 2 and summary['readback']['annotations'] == 3
           and summary['readback']['has_map_import'] is True,
           'cells=%s zones=%s ann=%s' % (summary.get('cells_written'), summary.get('readback', {}).get('zones'),
                                         summary.get('readback', {}).get('annotations')))
    data = json.loads(out.read_text(encoding='utf-8-sig'))
    layout = data['layout']
    cells = {(c['col'], c['row']): c for c in layout['cells']}
    ann = {a['id']: a for a in layout['annotations']}
    record('语义回读：未列格保持场外（不落盘）、地面/墙/通道/障碍覆盖正确、分区格均非场外',
           len(cells) == 180 and (0, 0) not in cells
           and cells[(5, 3)]['terrain_id'] == 'T_WALL' and cells[(1, 8)]['terrain_id'] == 'T_AISLE'
           and cells[(14, 2)]['terrain_id'] == 'T_OBSTACLE' and cells[(2, 2)]['zone_id'] == 'Z-A'
           and model_cells_ok(layout),
           'cells=%d 墙(5,3)=%s 通道(1,8)=%s 障碍(14,2)=%s' %
           (len(cells), cells[(5, 3)]['terrain_id'], cells[(1, 8)]['terrain_id'], cells[(14, 2)]['terrain_id']))
    record('位置仅作 annotations（保留 kind/source_ref），不混入 terrain/cells 语义',
           ann['L-001']['kind'] == 'door' and ann['L-001']['source_ref'] == 'p1'
           and 'L-003' in ann and 'source_ref' not in ann['L-003']
           and ann['L-002']['anchor'] == {'col': 2, 'row': 2},
           'L-001=(%s,%s) kind=%s' % (ann['L-001']['anchor']['col'], ann['L-001']['anchor']['row'], ann['L-001']['kind']))
    record('map_import 记录来源/标定/疑点/统计（unknowns 非阻断留存）',
           layout['extensions']['map_import']['source']['sha256'] == 'a' * 64
           and layout['extensions']['map_import']['calibration']['meters_per_source_unit'] == 0.25
           and len(layout['extensions']['map_import']['unknowns']) == 1
           and layout['extensions']['map_import']['unknowns'][0]['blocking'] is False,
           'unknowns=%d' % len(layout['extensions']['map_import']['unknowns']))

    # 输出已存在 → 拒绝且保留原件
    before = out.read_bytes()
    p2 = run_cli(dict(tool=tool, draft=write_draft('样例 图纸.json', draft), out=out, repo=args.repo_root))
    record('输出已存在：明确失败 OUTPUT_EXISTS 且不覆盖原件',
           p2.returncode == 1 and 'OUTPUT_EXISTS' in p2.stderr and out.read_bytes() == before,
           p2.stderr.strip().splitlines()[0][:70])

    same_target = work / '并发发布 项目.json'
    args_for_both = dict(tool=tool, draft=work / '样例 图纸.json', out=same_target, repo=args.repo_root)
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = list(pool.map(run_cli, (args_for_both, args_for_both)))
    accepted = [json.loads(attempt.stdout) for attempt in attempts if attempt.returncode == 0]
    rejected = [attempt.stderr for attempt in attempts if attempt.returncode == 1]
    record('并发写同一目标：一个发布成功，另一个收到 OUTPUT_EXISTS',
           len(accepted) == len(rejected) == 1 and 'OUTPUT_EXISTS' in rejected[0]
           and json.loads(same_target.read_text(encoding='utf-8-sig'))['project_id'] == accepted[0]['project_id'])

    def expect_reject(label, code, mutate):
        d = sample_draft(); mutate(d)
        path = write_draft('拒绝 %s.json' % code, d)
        target = work / ('拒绝 %s 项目.json' % code)
        proc = run_cli(dict(tool=tool, draft=path, out=target, repo=args.repo_root))
        record(label, proc.returncode == 1 and ('[%s]' % code) in proc.stderr and not target.exists(),
               proc.stderr.strip().splitlines()[0][:80])

    expect_reject('blocking=true 疑点 → BLOCKING_UNKNOWNS，不生成', 'BLOCKING_UNKNOWNS',
                  lambda d: d['unknowns'].append({"source_ref": "p10", "reason": "尺寸未标定", "blocking": True}))

    def loc_on_wall(d):
        d['locations'].append({"id": "L-BAD", "text": "墙里", "kind": "slot", "anchor": {"col": 5, "row": 3}})
    expect_reject('位置落在墙格 → LOCATION_BLOCKED，不生成', 'LOCATION_BLOCKED', loc_on_wall)

    def zone_outside(d):
        d['zones'][0]['rects'] = [{"col_start": 0, "row_start": 0, "col_end": 0, "row_end": 0}]
    expect_reject('分区覆盖场外 → ZONE_ON_OUTSIDE，不生成', 'ZONE_ON_OUTSIDE', zone_outside)

    def overlap(d):
        d['terrain'].append({"terrain_id": "T_AISLE", "rects": [{"col_start": 1, "row_start": 1, "col_end": 2, "row_end": 2}]})
    expect_reject('地形矩形重叠 → TERRAIN_OVERLAP，不生成', 'TERRAIN_OVERLAP', overlap)

    def upaxis(d):
        d['calibration']['y_axis'] = 'up'
    expect_reject('y_axis=up → UNSUPPORTED_Y_AXIS（不做隐式镜像）', 'UNSUPPORTED_Y_AXIS', upaxis)

    def badsha(d):
        d['source']['sha256'] = 'xyz'
    expect_reject('source.sha256 非法 → DRAFT_SOURCE_SHA', 'DRAFT_SOURCE_SHA', badsha)

    passed = len([c for c in checks if c['status'] == '已通过'])
    print(json.dumps(dict(passed=passed, total=len(checks), workdir=str(work)), ensure_ascii=False))
    sys.exit(0 if passed == len(checks) else 1)


def model_cells_ok(layout):
    for cell in layout['cells']:
        if cell['terrain_id'] == 'T_OUTSIDE' and cell['zone_id'] is not None:
            return False
        if cell['terrain_id'] not in ('T_GROUND', 'T_WALL', 'T_OBSTACLE', 'T_AISLE') and cell['zone_id']:
            return False
    return True


if __name__ == '__main__':
    main()
