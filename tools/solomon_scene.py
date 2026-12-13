"""Initial C101 import produces drawing commands, never a completed project dict."""
from copy import deepcopy
from decimal import Decimal
import json

from benchmark_scene import UNITS, digest
from domain import new_project
from tools.solomon_c101 import SOURCE, EXPECTED_SHA256, parse_instance, sha256


def drawing_import():
    raw = SOURCE.read_bytes()
    metadata_bytes = SOURCE.with_name('source.json').read_bytes()
    metadata = json.loads(metadata_bytes.decode('utf-8-sig'))
    if sha256(raw) != EXPECTED_SHA256 or metadata.get('sha256') != EXPECTED_SHA256:
        raise ValueError('Initial import source SHA256 mismatch')
    parsed = parse_instance(raw)
    nodes = parsed['nodes']
    mapping = dict(version='grid-to-abstract-v1', origin_x=min(node['coordinates']['x'] for node in nodes),
                   origin_y=max(node['coordinates']['y'] for node in nodes), offset_col=3, offset_row=3, cells_per_unit=1, y_axis='up')
    incoming = []
    for node in nodes:
        column = Decimal(str(node['coordinates']['x'])) - Decimal(str(mapping['origin_x'])) + 3
        row = Decimal(str(mapping['origin_y'])) - Decimal(str(node['coordinates']['y'])) + 3
        if column != column.to_integral_value() or row != row.to_integral_value():
            raise ValueError('Import mapping is not lossless on this integer grid')
        attributes = {key: node[key] for key in ('source_node_id', 'role', 'demand', 'ready_time', 'due_time', 'service_time')}
        incoming.append(dict(id=node['id'], text=f"{node['source_node_id']} {'仓库' if node['role']=='depot' else '客户'}", anchor=dict(col=int(column), row=int(row)), attributes=attributes))
    fleet = dict(vehicle_count=parsed['vehicle_count'], capacity=parsed['capacity'], homogeneous=True)
    baseline = dict(nodes=[dict(id=node['id'], **item['attributes'], coordinates={key:float(value) for key,value in node['coordinates'].items()}) for node, item in zip(nodes, incoming)],
                    fleet=fleet, units=UNITS)
    scene = dict(version='0.1.0', mode='solomon_vrptw', instance_id='C101', mapping=mapping, units=deepcopy(UNITS), fleet=fleet, nodes=[],
                 provenance=dict(source_sha256=EXPECTED_SHA256, source=metadata, original_columns=[dict(id=node['id'], columns=node['raw_columns']) for node in nodes],
                                 purpose='Initial import and benchmark comparison only; not compilation authority'),
                 import_baseline_hash=digest(baseline))
    columns = max(node['anchor']['col'] for node in incoming) + 4
    rows = max(node['anchor']['row'] for node in incoming) + 4
    project = new_project('Solomon C101 r3 绘图场景（抽象单位）', columns, rows)
    commands = [dict(type='paint_terrain', payload=dict(cells=[dict(col=column, row=row) for row in range(rows) for column in range(columns)], terrain_id='T_GROUND', outside_zone_policy='reject')),
                dict(type='configure_solomon_scene', payload=dict(scene=scene)),
                dict(type='add_solomon_nodes', payload=dict(nodes=incoming))]
    return project, commands, raw, metadata_bytes, parsed
