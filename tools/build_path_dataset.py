# -*- coding: utf-8 -*-
"""Build a persisted node-to-node shortest-path dataset from a saved board.

为什么需要它
------------
`grid_routing.compile_problem()` 每次编译都对每个节点锚点跑一遍 BFS 现算距离矩阵，
路径只存符号引用。求解前若反复编译（改画板、换时间系数、重开方案），这些 BFS 会重复执行。
本脚本把「拓扑决定的」部分算一次、落盘复用：

- 只依赖 **topology_hash**（网格尺寸/地形/通行格/邻接/路径模型），
  不含 `travel_time_per_step`——只改时间系数不会让数据集失效，
  时间在读取时由 `distance × per_step` 派生。
- 默认只存 `distance`（整数格步）+ 可达性；`--with-parents` 才额外产出
  二进制父指针层（每源点一棵 BFS 树），用于批量重建路径。

用法
----
    python -X utf8 tools/build_path_dataset.py --project projects/xxx.json
    python -X utf8 tools/build_path_dataset.py --project xxx.json --check
    python -X utf8 tools/build_path_dataset.py --project xxx.json --with-parents

退出码：0 成功；1 失败（含不可达节点对、数据集不一致）。
"""
import argparse
import datetime
import hashlib
import json
import struct
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from check_runtime import ROOT  # noqa: E402

DATASET_VERSION = 'path-dataset/1'
GENERATOR = 'tools/build_path_dataset.py'
PARENTS_MAGIC = b'GPP1'          # grid parent pointers v1


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def digest(value):
    return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()


def dataset_dir():
    return ROOT / 'runtime' / 'path_datasets'


def load_nodes(project):
    """取节点与锚点：与 compile_problem 用同一来源，避免两套口径。"""
    from benchmark_scene import validate_scene_layout
    layout = project['layout']
    scene = validate_scene_layout(layout, complete=True)
    nodes = sorted(scene['nodes'], key=lambda node: node['source_node_id'])
    geometry = {note['id']: note for note in layout['annotations']}
    ids = [node['id'] for node in nodes]
    anchors = []
    for node_id in ids:
        require(node_id in geometry, '节点缺少画板锚点：' + node_id)
        anchors.append(dict(geometry[node_id]['anchor']))
    return ids, anchors


def require(condition, message):
    if not condition:
        raise SystemExit('[PATH_DATASET] ' + message)


def build(project, with_parents=False):
    from grid_routing import bfs, grid_data, topology_identity, topology_hash
    profile, _, grid_hash = grid_data(project)
    identity, walkable = topology_identity(project)
    topo = topology_hash(project)
    ids, anchors = load_nodes(project)
    for node_id, anchor in zip(ids, anchors):
        require((anchor['col'], anchor['row']) in walkable,
                f'节点接入格不通行：{node_id} @ {anchor["col"]},{anchor["row"]}')
    cells = sorted(walkable)
    index = {cell: position for position, cell in enumerate(cells)}
    started = time.perf_counter()
    distance, parents, unreachable = [], [], []
    for source_index, anchor in enumerate(anchors):
        distances, parent_map = bfs(walkable, (anchor['col'], anchor['row']))
        row = []
        for target_index, target in enumerate(anchors):
            steps = distances.get((target['col'], target['row']))
            if steps is None:
                unreachable.append([ids[source_index], ids[target_index]])
                row.append(-1)
            else:
                row.append(steps)
        distance.append(row)
        if with_parents:
            parents.append([index[parent_map[cell]] if parent_map[cell] is not None else -1 for cell in cells])
    elapsed = round(time.perf_counter() - started, 4)
    symmetric = all(distance[i][j] == distance[j][i] for i in range(len(ids)) for j in range(len(ids)))
    dataset = dict(
        version=DATASET_VERSION,
        topology_hash=topo,
        grid_hash=grid_hash,          # 仅供追溯；缓存键用 topology_hash
        node_ids=ids,
        anchors=anchors,
        walkable_cells=len(cells),
        node_count=len(ids),
        symmetric=symmetric,
        distance=distance,
        unreachable_pairs=unreachable,
        reachable_pairs=len(ids) * len(ids) - len(unreachable),
        build=dict(seconds=elapsed, at=datetime.datetime.now().astimezone().isoformat(),
                   generator=GENERATOR, with_parents=with_parents,
                   profile_at_build=profile,
                   time_derivation='travel_time = distance * travel_time_per_step（读取时派生，不落盘）'),
    )
    return dataset, parents, cells


def write_dataset(dataset, parents, target, force=False):
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and not force:
        raise SystemExit(f'[PATH_DATASET] 目标已存在，如需覆盖请加 --force：{target}')
    staging = target.with_suffix(target.suffix + '.tmp')
    staging.write_text(json.dumps(dataset, ensure_ascii=False, separators=(',', ':')) + '\n', encoding='utf-8')
    staging.replace(target)
    binary = None
    if parents is not None:
        binary = target.with_suffix('.parents.bin')
        header = PARENTS_MAGIC + struct.pack('<II', len(parents), len(parents[0]) if parents else 0)
        body = b''.join(struct.pack('<%di' % len(row), *row) for row in parents)
        binary_staging = binary.with_suffix('.tmp')
        binary_staging.write_bytes(header + body)
        binary_staging.replace(binary)
    return target, binary


def summarise(dataset, target, binary=None):
    text = target.stat().st_size
    if binary is not None and binary.is_file():
        text += binary.stat().st_size
    return dict(
        nodes=dataset['node_count'], walkable=dataset['walkable_cells'],
        reachable_pairs=dataset['reachable_pairs'], unreachable_pairs=len(dataset['unreachable_pairs']),
        symmetric=dataset['symmetric'], seconds=dataset['build']['seconds'],
        bytes=text, topology_hash=dataset['topology_hash'][:16], output=str(target),
        parents=str(binary) if binary is not None else None,
    )


def verify(dataset, project):
    """独立重算抽查：整表重算一遍并逐项比对（数据集必须与当前画板一致）。"""
    rebuilt, _, _ = build(project, with_parents=False)
    problems = []
    if rebuilt['topology_hash'] != dataset['topology_hash']:
        problems.append('topology_hash 不一致')
    if rebuilt['node_ids'] != dataset['node_ids']:
        problems.append('node_ids 不一致')
    if rebuilt['distance'] != dataset['distance']:
        problems.append('distance 矩阵与重算不一致')
    if rebuilt['unreachable_pairs'] != dataset['unreachable_pairs']:
        problems.append('不可达对与重算不一致')
    return problems


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', type=Path, required=True, help='已保存的画板项目 JSON')
    parser.add_argument('--output', type=Path, help='数据集输出路径（默认 runtime/path_datasets/<topology_hash>.json）')
    parser.add_argument('--force', action='store_true', help='覆盖已存在的数据集')
    parser.add_argument('--with-parents', action='store_true', help='额外产出二进制父指针层（体积更大）')
    parser.add_argument('--check', action='store_true', help='读取已有数据集并整表重算比对，不写文件')
    args = parser.parse_args()

    from storage import load_project
    raw = args.project.read_bytes()
    project = load_project(raw)
    from grid_routing import topology_hash
    topo = topology_hash(project)
    target = args.output or (dataset_dir() / (topo + '.json'))

    if args.check:
        require(target.is_file(), f'数据集不存在：{target}')
        dataset = json.loads(target.read_text(encoding='utf-8'))
        problems = verify(dataset, project)
        print(json.dumps(dict(ok=not problems, problems=problems, checked=str(target),
                              node_count=dataset.get('node_count')), ensure_ascii=False))
        return 0 if not problems else 1

    dataset, parents, _ = build(project, with_parents=args.with_parents)
    written, binary = write_dataset(dataset, parents if args.with_parents else None, target, args.force)
    blocked = len(dataset['unreachable_pairs'])
    report = summarise(dataset, written, binary)
    # ok 必须与退出码一致：有不可达对时数据集虽已写出，但不能当可用结果。
    report['ok'] = blocked == 0
    report['unreachable_pairs'] = blocked
    print(json.dumps(report, ensure_ascii=False))
    if blocked:
        print('[PATH_DATASET] 警告：存在 %d 对不可达节点，求解前必须先处理'
              % blocked, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
