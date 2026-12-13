"""C101-derived obstacle fixtures constructed only through real Editor commands."""
from copy import deepcopy
import json
from pathlib import Path

from commands import Editor
from domain import new_project

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'examples/solomon/r3-20261104-183926-964590/A_原始绘图场景.json'
WALL_COL = 44
PAIR = ('C101:N000', 'C101:N063')


def import_operations():
    source = json.loads(SOURCE.read_text(encoding='utf-8-sig'))
    original = source['layout']
    scene = deepcopy(original['extensions']['solomon_scene'])
    attributes = {node['id']: node for node in scene['nodes']}
    scene['nodes'] = []
    nodes = [dict(id=node['id'], text=node['text'], anchor=deepcopy(node['anchor']),
                  attributes={key:value for key,value in attributes[node['id']].items() if key != 'id'}) for node in original['annotations']]
    grid = original['grid']
    operations = [
        ('paint_terrain', dict(terrain_id='T_GROUND', cells=[dict(col=col,row=row) for row in range(grid['rows']) for col in range(grid['columns'])])),
        ('configure_solomon_scene', dict(scene=scene)),
        ('add_solomon_nodes', dict(nodes=nodes)),
        ('configure_routing_profile', dict(profile=dict(version='0.1.0',mode='grid_vrptw',travel_time_per_step=1))),
    ]
    return grid, operations


def wall_cells(full=False):
    return [dict(col=WALL_COL,row=row) for row in (range(87) if full else range(30,50))]


def board(group='A'):
    grid, operations = import_operations()
    editor = Editor(new_project('C101派生网格障碍测试（非Solomon成绩）', grid['columns'], grid['rows']))
    receipts = []
    if group != 'A':
        operations.append(('paint_terrain', dict(terrain_id='T_WALL',cells=wall_cells(group=='C'))))
    for kind,payload in operations:
        command = dict(type=kind,payload=payload,base_revision=editor.layout['revision'])
        receipt = editor.apply_command(command)
        assert receipt['applied'] and not receipt['issues'], receipt
        receipts.append(dict(command=command,receipt=receipt))
    return editor, receipts
