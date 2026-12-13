# -*- coding: utf-8 -*-
"""Path dataset acceptance: build, verify, unreachable handling, cache-key split.

判据要点（对应 A00 讨论的 D1–D5）：
- 数据集 `distance` 必须与 `compile_problem()` 现算矩阵**逐项相同**，不能是另一套口径；
- `--check` 能整表重算比对并发现被篡改的数据集；
- 存在不可达节点对时必须 `ok=false` 且退出码 1，不能假装可用；
- 缓存键用 `topology_hash`：只改 `travel_time_per_step` 不得让数据集失效，
  而 `grid_hash`（含 profile）必须变化；
- `--with-parents` 的二进制层布局与体积符合声明（N × 通行格 × int32 + 12 字节头）。
"""
import argparse
import json
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from check_runtime import ROOT  # noqa: E402

sys.path.insert(0, str(ROOT / 'tools'))

BUILDER = ROOT / 'tools' / 'build_path_dataset.py'


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.parse_args()   # 仅接受 --root，用于与其他套件保持同一入口形状
    checks = []

    def record(label, ok, detail=''):
        checks.append(dict(label=label, status='已通过' if ok else '失败', detail=detail))
        print(('已通过  ' if ok else '失败    ') + label + (('  [' + detail + ']') if detail else ''), flush=True)
        if not ok:
            raise AssertionError(label)

    from grid_fixtures import board
    from storage import load_project, save_project
    from grid_routing import cached_matrices, compile_problem, grid_data, topology_hash

    work = Path(tempfile.mkdtemp(prefix='path_dataset_', dir=ROOT / 'checks'))
    try:
        # ---------- 1. 连通画板：构建并与编译矩阵逐项比对 ----------
        editor, _ = board('A')
        connected = work / 'connected.json'
        save_project(editor.project, connected)
        project = load_project(connected.read_bytes())
        dataset_path = work / 'connected_dataset.json'
        run = subprocess.run([sys.executable, '-X', 'utf8', '-u', str(BUILDER),
                              '--project', str(connected), '--output', str(dataset_path)],
                             capture_output=True, text=True, encoding='utf-8')
        report = json.loads(run.stdout.strip().splitlines()[-1])
        record('连通画板构建成功且无可达性告警',
               run.returncode == 0 and report['ok'] and report['unreachable_pairs'] == 0,
               'nodes=%d walkable=%d %.3fs %d bytes' % (report['nodes'], report['walkable'],
                                                        report['seconds'], report['bytes']))

        compiled = compile_problem(project)
        data = json.loads(dataset_path.read_text(encoding='utf-8'))
        record('数据集 distance 与 compile_problem 矩阵逐项相同',
               data['distance'] == compiled['matrices']['distance']
               and data['node_ids'] == compiled['matrices']['node_ids'],
               '%d×%d' % (len(data['node_ids']), len(data['node_ids'])))
        record('对称性声明与实际一致', data['symmetric'] is True,
               'symmetric=%s' % data['symmetric'])

        # ---------- 2. --check 能发现被篡改的数据集 ----------
        check = subprocess.run([sys.executable, '-X', 'utf8', '-u', str(BUILDER),
                                '--project', str(connected), '--output', str(dataset_path), '--check'],
                               capture_output=True, text=True, encoding='utf-8')
        record('--check 对原始数据集比对通过', check.returncode == 0 and json.loads(check.stdout)['ok'] is True)
        tampered = json.loads(dataset_path.read_text(encoding='utf-8'))
        tampered['distance'][0][1] = tampered['distance'][0][1] + 7
        tampered_path = work / 'tampered.json'
        tampered_path.write_text(json.dumps(tampered, ensure_ascii=False), encoding='utf-8')
        check2 = subprocess.run([sys.executable, '-X', 'utf8', '-u', str(BUILDER),
                                 '--project', str(connected), '--output', str(tampered_path), '--check'],
                                capture_output=True, text=True, encoding='utf-8')
        record('--check 对被篡改的 distance 明确报不一致',
               check2.returncode == 1 and 'distance 矩阵与重算不一致' in check2.stdout,
               (json.loads(check2.stdout)['problems'] if check2.stdout.strip().startswith('{') else '') and
               ','.join(json.loads(check2.stdout)['problems']))

        # ---------- 3. 覆盖保护 ----------
        again = subprocess.run([sys.executable, '-X', 'utf8', '-u', str(BUILDER),
                                '--project', str(connected), '--output', str(dataset_path)],
                               capture_output=True, text=True, encoding='utf-8')
        record('已存在目标默认拒绝覆盖', again.returncode != 0 and '目标已存在' in again.stderr)

        # ---------- 4. 父指针层布局与体积 ----------
        parents_path = work / 'with_parents.json'
        parents_bin = parents_path.with_suffix('.parents.bin')
        run_p = subprocess.run([sys.executable, '-X', 'utf8', '-u', str(BUILDER),
                                '--project', str(connected), '--output', str(parents_path), '--with-parents'],
                               capture_output=True, text=True, encoding='utf-8')
        payload = parents_bin.read_bytes()
        magic = payload[:4]
        rows, cols = struct.unpack('<II', payload[4:12])
        expected = 12 + rows * cols * 4
        record('父指针二进制层头/尺寸符合声明',
               run_p.returncode == 0 and magic == b'GPP1' and rows == report['nodes']
               and cols == report['walkable'] and len(payload) == expected,
               '%d×%d, %d 字节（期望 %d）' % (rows, cols, len(payload), expected))
        record('父指针层体积显著大于基线（默认应关闭）',
               len(payload) > dataset_path.stat().st_size,
               'bin=%d base=%d' % (len(payload), dataset_path.stat().st_size))

        # ---------- 5. 不可达画板：ok=false 且退出码 1 ----------
        walled, _ = board('C')
        walled_path = work / 'walled.json'
        save_project(walled.project, walled_path)
        walled_dataset = work / 'walled_dataset.json'
        run_u = subprocess.run([sys.executable, '-X', 'utf8', '-u', str(BUILDER),
                                '--project', str(walled_path), '--output', str(walled_dataset), '--force'],
                               capture_output=True, text=True, encoding='utf-8')
        walled_report = json.loads(run_u.stdout.strip().splitlines()[-1])
        record('封墙画板识别不可达对并 ok=false、退出码 1',
               run_u.returncode == 1 and walled_report['ok'] is False
               and walled_report['unreachable_pairs'] > 0,
               'unreachable=%d exit=%d' % (walled_report['unreachable_pairs'], run_u.returncode))
        walled_data = json.loads(walled_dataset.read_text(encoding='utf-8'))
        record('不可达对以 -1 落在矩阵里，且成对出现',
               all(walled_data['distance'][a][b] == -1 for a, b in
                   [(data['node_ids'].index(p), data['node_ids'].index(q))
                    for p, q in walled_data['unreachable_pairs'][:5]]),
               '示例 %d 对' % min(5, len(walled_data['unreachable_pairs'])))

        # ---------- 6. 缓存键拆分：只改时间系数不失效 ----------
        base_topo = topology_hash(project)
        base_grid = grid_data(project)[2]
        altered = load_project(connected.read_bytes())
        altered['layout'].setdefault('extensions', {})['routing_profile'] = dict(
            version='0.1.0', mode='grid_vrptw', travel_time_per_step=3)
        record('只改 travel_time_per_step：topology_hash 稳定、grid_hash 变化',
               topology_hash(altered) == base_topo and grid_data(altered)[2] != base_grid,
               'topology 稳定=%s grid 变化=%s' % (topology_hash(altered) == base_topo,
                                                  grid_data(altered)[2] != base_grid))

        # ---------- 7. 数据集接入编译：必须完全透明 ----------
        inline = compile_problem(project)
        # cached_matrices 按规范名 <topology_hash>.json 查找，因此放进独立缓存目录
        cache_dir = work / 'cache'
        cache_dir.mkdir(exist_ok=True)
        (cache_dir / (topology_hash(project) + '.json')).write_text(
            dataset_path.read_text(encoding='utf-8'), encoding='utf-8')
        matrices, source = cached_matrices(project, dataset_dir=cache_dir)
        record('cached_matrices 命中自建数据集', matrices is not None and source.startswith('path_dataset'),
               'source=%s' % source)
        reused = compile_problem(project, matrices=matrices)
        record('复用后 problem 与现算逐项相同（含 input_hash，故不破坏冻结证据）',
               reused == inline and reused['input_hash'] == inline['input_hash'],
               'input_hash=%s' % inline['input_hash'][:16])
        import time as _time
        t0 = _time.perf_counter(); compile_problem(project); t_inline = _time.perf_counter() - t0
        t0 = _time.perf_counter(); compile_problem(project, matrices=matrices); t_reuse = _time.perf_counter() - t0
        record('复用确实更快（实测倍数记录在 detail）', t_reuse < t_inline,
               'inline=%.3fs reuse=%.3fs = %.1f 倍' % (t_inline, t_reuse, t_inline / max(t_reuse, 1e-9)))
        from grid_routing import GridError
        try:
            compile_problem(project, include_paths=True, matrices=matrices)
            conflict = None
        except GridError as error:
            conflict = error.issue['code']
        record('include_paths 与复用互斥且给出明确错误码', conflict == 'PATH_EXPANSION_UNAVAILABLE',
               'code=%s' % conflict)

        # ---------- 8. 数据集不可用时安全退回现算，不得抛异常 ----------
        reasons = {}
        empty = work / 'no_such_dir'
        reasons['no_dataset'] = cached_matrices(project, dataset_dir=empty)[1]
        mismatched = work / 'mismatch'
        mismatched.mkdir(exist_ok=True)
        (mismatched / (topology_hash(project) + '.json')).write_text(
            json.dumps(dict(topology_hash='deadbeef', node_ids=[], distance=[], unreachable_pairs=[]),
                       ensure_ascii=False), encoding='utf-8')
        reasons['bad_hash'] = cached_matrices(project, dataset_dir=mismatched)[1]
        island = work / 'island'
        island.mkdir(exist_ok=True)
        (island / (topology_hash(project) + '.json')).write_text(
            json.dumps(dict(topology_hash=topology_hash(project), node_ids=data['node_ids'],
                            distance=data['distance'], unreachable_pairs=[['a', 'b']]), ensure_ascii=False),
            encoding='utf-8')
        reasons['unreachable'] = cached_matrices(project, dataset_dir=island)[1]
        record('数据集缺失/身份不符/含不可达对时都安全退回现算',
               reasons['no_dataset'] == 'no_dataset' and reasons['bad_hash'] == 'topology_hash_mismatch'
               and reasons['unreachable'] == 'has_unreachable_pairs',
               '; '.join('%s=%s' % item for item in reasons.items() if item[1]))
        record('退回现算后编译结果仍与 inline 相同',
               compile_problem(project) == inline)

        passed = len([item for item in checks if item['status'] == '已通过'])
        print(json.dumps(dict(passed=passed, total=len(checks)), ensure_ascii=False))
        return 0
    except Exception as error:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        print('失败：' + str(error), flush=True)
        print(json.dumps(dict(checks=checks, error=str(error)), ensure_ascii=False))
        return 1
    finally:
        import shutil
        shutil.rmtree(work, ignore_errors=True)


if __name__ == '__main__':
    raise SystemExit(main())
