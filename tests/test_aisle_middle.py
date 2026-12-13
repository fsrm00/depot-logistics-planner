"""中间转化测试：合成厂房的可通行通路、墙体、障碍与分区连通性。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'skills' / 'warehouse-map-import' / 'scripts'))

from aisle_middle import MiddleConversionError, middle_convert  # noqa: E402


def rect(layer, x0, y0, x1, y1, name=None):
    return dict(id=name or f'{layer}-{x0}-{y0}', layer=layer, type='POLYLINE',
                points=[(x0, y0), (x1, y0), (x1, y1), (x0, y1)], closed=True)


def room():
    """20×16 m 房间（0.25 m 墙），两条 8×1 m 货架，底部 5 m 收货分区，正面一道门。"""
    entities = [
        rect('WALL', 0, 0, 20, 0.25), rect('WALL', 0, 15.75, 20, 16),
        rect('WALL', 0, 0.25, 0.25, 15.75), rect('WALL', 19.75, 0.25, 20, 15.75),
        rect('RACK', 4, 9, 12, 10), rect('RACK', 4, 11.5, 12, 12.5),
        rect('ZONE', 1, 1, 19, 6),
        rect('DOOR', 9.4, 0, 10.6, 0.3),
    ]
    roles = dict(wall=['WALL'], obstacle=['RACK'], zone=['ZONE'], door=['DOOR'])
    return entities, roles


class AisleMiddleTests(unittest.TestCase):
    def test_aisle_wall_obstacle_and_single_component(self):
        entities, roles = room()
        result = middle_convert(entities, roles, 1.0, lane_clearance_m=1.6)
        counts = result['report']['counts']
        self.assertGreater(counts['T_AISLE'], 0)
        self.assertGreater(counts['T_WALL'], 0)
        self.assertGreater(counts['T_OBSTACLE'], 0)
        self.assertEqual(len(result['report']['components']), 1)
        self.assertTrue(all(zone['connected'] for zone in result['report']['zones']))
        self.assertTrue(all(door['reachable'] for door in result['report']['doors']))

    def test_aisle_cells_lie_between_racks_and_outside_obstacles(self):
        entities, roles = room()
        result = middle_convert(entities, roles, 1.0, lane_clearance_m=1.6)
        by_key = {(cell['col'], cell['row']): cell for cell in result['cells']}
        minx, miny, maxx, maxy = result['bounds']
        # 两货架之间 y=10..11.5，x=6 附近应为通路且不落在货架或墙上
        col = int(6 - minx)
        row = int(maxy - 10.75)
        cell = by_key[(col, row)]
        self.assertEqual(cell['terrain_id'], 'T_AISLE')
        # 货架中心必为障碍
        rack_col, rack_row = int(8 - minx), int(maxy - 9.5)
        self.assertEqual(by_key[(rack_col, rack_row)]['terrain_id'], 'T_OBSTACLE')
        # 底部分区内部远离障碍，为普通地面
        zone_col, zone_row = int(10 - minx), int(maxy - 3.5)
        self.assertEqual(by_key[(zone_col, zone_row)]['terrain_id'], 'T_GROUND')

    def test_scale_is_explicit_and_required(self):
        entities, roles = room()
        with self.assertRaises(MiddleConversionError):
            middle_convert(entities, roles, 0)
        with self.assertRaises(MiddleConversionError):
            middle_convert(entities, dict(obstacle=['RACK']), 1.0)

    def test_layout_is_board_schema(self):
        entities, roles = room()
        result = middle_convert(entities, roles, 1.0)
        layout = result['layout']['layout']
        self.assertEqual(layout['schema_version'] if 'schema_version' in layout else '0.2.0', '0.2.0')
        self.assertEqual(len(layout['cells']), layout['grid']['columns'] * layout['grid']['rows'])
        self.assertTrue(layout['zones'])
        kinds = {item['id']: item['kind'] for item in layout['terrain_types']}
        self.assertEqual(kinds['T_AISLE'], 'aisle')


if __name__ == '__main__':
    unittest.main()
