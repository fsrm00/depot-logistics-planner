"""check_region_links.py 短测：拓扑口径 + 反例（≤60s，无浏览器）。

用法：<含 .venv>\\.venv\\Scripts\\python.exe -X utf8 -u tools\\checks_region_links.py --root .
"""
import argparse
import datetime
import json
import subprocess
import sys
from pathlib import Path


def base():
    return {
        "version": "0.1.0",
        "regions": [
            {"id": "A区", "origin_col": 0, "origin_row": 0, "columns": 4, "rows": 4},
            {"id": "B区", "origin_col": 4, "origin_row": 0, "columns": 4, "rows": 4},
        ],
        "links": [
            {"id": "L1", "status": "confirmed",
             "a": {"region_id": "A区", "col": 3, "row": 1}, "b": {"region_id": "B区", "col": 0, "row": 1}},
            {"id": "L2", "status": "pending",
             "a": {"region_id": "A区", "col": 0, "row": 0}, "b": {"region_id": "B区", "col": 3, "row": 3}},
        ],
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, default=Path('.'))
    args = parser.parse_args()
    root = args.root.resolve()
    tool = root / 'tools' / 'check_region_links.py'
    work = root / 'checks' / ('region_links_' + datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')) / '中文 目录'
    work.mkdir(parents=True)
    checks = []

    def record(label, ok, detail=''):
        checks.append(dict(label=label, status='已通过' if ok else '失败', detail=detail))
        print(('已通过  ' if ok else '失败    ') + label + (('  [' + detail + ']') if detail else ''), flush=True)
        if not ok:
            raise AssertionError(label)

    def run(doc, out=None, force=False, bom=True, name='links.json'):
        path = work / name
        text = json.dumps(doc, ensure_ascii=False, indent=2) + '\n'
        path.write_bytes((('\ufeff' if bom else '') + text).encode('utf-8'))
        cmd = [sys.executable, '-X', 'utf8', '-u', str(tool), '--input', str(path)]
        if out:
            cmd += ['--output', str(out)] + (['--force'] if force else [])
        return subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', timeout=30)

    def codes(proc):
        out = proc.stdout or ''
        try:
            report = json.loads(out)
            got = [e['code'] for e in report.get('errors', [])]
        except ValueError:
            got = []
        return got + [line.split(']')[0].strip('[') for line in (proc.stderr or '').splitlines() if line.startswith('[')]

    p = run(base())
    report = json.loads(p.stdout)
    record('合法输入：1 条 confirmed 四邻接 + 1 条 pending 保留 → ok，exit 0',
           p.returncode == 0 and report['ok'] is True and report['summary']['confirmed'] == 1
           and report['summary']['pending'] == 1 and report['summary']['confirmed_adjacent'] == 1,
           'confirmed=%d pending=%d' % (report['summary']['confirmed'], report['summary']['pending']))
    record('口径写清：scope=topology_only，明确不核验通行格',
           report['scope'] == 'topology_only' and 'not_checked' in report['passable_cells'],
           '%s / %s' % (report['scope'], report['passable_cells']))
    record('投影正确：confirmed 两端全局格为 (3,1)/(4,1)，distance_cells=1',
           report['links'][0]['a']['global_cell'] == [3, 1] and report['links'][0]['b']['global_cell'] == [4, 1]
           and report['links'][0]['distance_cells'] == 1,
           'a=%s b=%s' % (report['links'][0]['a']['global_cell'], report['links'][0]['b']['global_cell']))
    record('中文 id / 中文+空格路径 / BOM 输入保真',
           report['regions'][0]['id'] == 'A区' and report['links'][0]['a']['region_id'] == 'A区', 'A区/B区')

    def expect(label, code, mutate, **kwargs):
        doc = base(); mutate(doc)
        proc = run(doc, **kwargs)
        record(label, proc.returncode == 1 and code in codes(proc), 'codes=%s' % codes(proc))

    def diagonal(d):
        d['links'][0]['a'] = {"region_id": "A区", "col": 3, "row": 3}
        d['links'][0]['b'] = {"region_id": "B区", "col": 0, "row": 0}
    expect('对角（distance=2）confirmed → LINK_NOT_ADJACENT', 'LINK_NOT_ADJACENT', diagonal)

    def same_region(d):
        d['links'][0]['b'] = {"region_id": "A区", "col": 2, "row": 1}
    expect('两端同区 → SAME_REGION_LINK（不是跨区连接）', 'SAME_REGION_LINK', same_region)

    def unknown_region(d):
        d['links'][0]['b']['region_id'] = 'C区'
    expect('引用未知区域 → UNKNOWN_REGION', 'UNKNOWN_REGION', unknown_region)

    def local_oob(d):
        d['links'][0]['b']['col'] = 4
    expect('局部格越界（B区 col=4，宽 4）→ LINK_LOCAL_OUT_OF_BOUNDS', 'LINK_LOCAL_OUT_OF_BOUNDS', local_oob)

    def dup_region(d):
        d['regions'][1]['id'] = 'A区'
    expect('区域 id 重复 → DUPLICATE_REGION_ID', 'DUPLICATE_REGION_ID', dup_region)

    def dup_link(d):
        d['links'][1]['id'] = 'L1'
    expect('连接 id 重复 → DUPLICATE_LINK_ID', 'DUPLICATE_LINK_ID', dup_link)

    def overlap(d):
        d['regions'][1]['origin_col'] = 3
    expect('区域矩形重叠 → REGION_OVERLAP', 'REGION_OVERLAP', overlap)

    def bad_status(d):
        d['links'][0]['status'] = 'draft'
    expect('状态非 confirmed/pending → LINK_STATUS', 'LINK_STATUS', bad_status)

    def corner(d):
        d['regions'][1] = {"id": "B区", "origin_col": 4, "origin_row": 4, "columns": 4, "rows": 4}
        d['links'][0]['a'] = {"region_id": "A区", "col": 3, "row": 3}
        d['links'][0]['b'] = {"region_id": "B区", "col": 0, "row": 0}
    expect('仅角接触的两区 → 无四邻接端点（LINK_NOT_ADJACENT）', 'LINK_NOT_ADJACENT', corner)

    def links_false(d):
        d['links'] = False
    expect('links=false 不再被当成空数组 → LINKS_TYPE', 'LINKS_TYPE', links_false)

    def links_missing(d):
        d.pop('links')
    expect('links 缺失 → LINKS_MISSING（合同要求显式给出）', 'LINKS_MISSING', links_missing)

    def region_id_list(d):
        d['links'][0]['b']['region_id'] = []
    doc = base(); region_id_list(doc)
    proc = run(doc)
    record('endpoint.region_id=[] → 干净报 LINK_ENDPOINT_REGION_ID（无裸 TypeError traceback）',
           proc.returncode == 1 and 'LINK_ENDPOINT_REGION_ID' in codes(proc) and 'Traceback' not in (proc.stderr or ''),
           'codes=%s traceback=%s' % (codes(proc), 'Traceback' in (proc.stderr or '')))

    def dup_same_order(d):
        d['links'].append({"id": "L1b", "status": "confirmed",
                           "a": {"region_id": "A区", "col": 3, "row": 1}, "b": {"region_id": "B区", "col": 0, "row": 1}})
    expect('不同 id、同一对全局端点（同序）confirmed → DUPLICATE_CONFIRMED_ENDPOINTS', 'DUPLICATE_CONFIRMED_ENDPOINTS', dup_same_order)

    def dup_swapped(d):
        d['links'].append({"id": "L1c", "status": "confirmed",
                           "a": {"region_id": "B区", "col": 0, "row": 1}, "b": {"region_id": "A区", "col": 3, "row": 1}})
    expect('交换 a/b 的同一对端点 confirmed → 同样拒绝', 'DUPLICATE_CONFIRMED_ENDPOINTS', dup_swapped)

    dup_pending = base()
    dup_pending['links'].append({"id": "L2b", "status": "pending",
                                 "a": {"region_id": "A区", "col": 0, "row": 0}, "b": {"region_id": "B区", "col": 3, "row": 3}})
    pdup = run(dup_pending, name='pending重复.json')
    rdup = json.loads(pdup.stdout)
    record('pending 重复只观察：同对端点两条 pending 仍保留、不报错（pending=2）',
           pdup.returncode == 0 and rdup['ok'] and rdup['summary']['pending'] == 2
           and rdup['summary']['confirmed'] == 1,
           'pending=%d confirmed=%d' % (rdup['summary']['pending'], rdup['summary']['confirmed']))

    empty = base(); empty['links'] = []
    pe = run(empty, name='空links.json')
    re_ = json.loads(pe.stdout)
    record('links=[] 合法但明确“未证明任何跨区连接”（NO_LINKS 警告）',
           pe.returncode == 0 and re_['ok'] and any(w['code'] == 'NO_LINKS' for w in re_['warnings']),
           'warnings=%s' % [w['code'] for w in re_['warnings']])

    neg = {"version": "0.1.0",
           "regions": [{"id": "N1", "origin_col": -5, "origin_row": -3, "columns": 2, "rows": 2},
                       {"id": "N2", "origin_col": -3, "origin_row": -3, "columns": 2, "rows": 2}],
           "links": [{"id": "LN", "status": "confirmed",
                      "a": {"region_id": "N1", "col": 1, "row": 0}, "b": {"region_id": "N2", "col": 0, "row": 0}}]}
    pneg = run(neg, name='负原点.json')
    rneg = json.loads(pneg.stdout)
    record('负原点（全局格可负）：-5/-3 与 -3/-3 相邻 → ok',
           pneg.returncode == 0 and rneg['ok'] and rneg['links'][0]['a']['global_cell'] == [-4, -3],
           'a_global=%s' % rneg['links'][0]['a']['global_cell'])

    out = work / '报告.json'
    p1 = run(base(), out=out)
    before = out.read_bytes()
    p2 = run(base(), out=out)
    record('--output 写报告；已存在且无 --force → OUTPUT_EXISTS 且不覆盖',
           p1.returncode == 0 and out.exists() and p2.returncode == 1 and 'OUTPUT_EXISTS' in codes(p2)
           and out.read_bytes() == before, 'bytes=%d' % len(before))
    p3 = run(base(), out=out, force=True)
    record('--force 覆盖报告成功', p3.returncode == 0 and json.loads(out.read_text(encoding='utf-8'))['ok'] is True, 'ok')

    passed = len([c for c in checks if c['status'] == '已通过'])
    print(json.dumps(dict(passed=passed, total=len(checks), workdir=str(work)), ensure_ascii=False))
    sys.exit(0 if passed == len(checks) else 1)


if __name__ == '__main__':
    main()
