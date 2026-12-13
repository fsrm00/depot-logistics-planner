import unittest

from benchmark_scene import digest
from domain import new_project
from tools.transport_pilot import plan


class TransportHandoffTests(unittest.TestCase):
    def setUp(self):
        self.project = new_project('合成双区', 4, 4)
        self.layout = self.project['layout']
        self.layout.update(
            extensions={'transport_pilot_fixture': 'synthetic'},
            annotations=[dict(id=name, text=name, anchor=dict(col=col, row=0))
                         for name, col in [('A', 0), ('B', 3)]],
            cells=[dict(col=col, row=row, terrain_id='T_GROUND', zone_id=None)
                   for row in range(4) for col in range(4)])
        self.job = dict(scenario_kind='synthetic', date='2026-11-09', job_id='job', vehicle_id='forklift',
                        pickup_id='A', delivery_id='B', load_kg=100, capacity_kg=2000, step_seconds=1,
                        load_seconds=0, unload_seconds=0, release_s=0, due_s=120, two_way_confirmed=True)
        self.handoff = dict(
            version='0.1.0',
            regions=[dict(id=name, origin_col=col, origin_row=0, columns=2, rows=3)
                     for name, col in [('west', 0), ('east', 2)]],
            links=[dict(id=name, status=status, a=dict(region_id='west', col=1, row=row),
                        b=dict(region_id='east', col=0, row=row))
                   for name, status, row in [('north', 'pending', 0), ('south', 'confirmed', 2)]])
        self.bind_layout()

    def bind_layout(self):
        self.handoff['layout_ref'] = dict(layout_id=self.layout['id'], revision=self.layout['revision'],
                                          layout_hash=digest(self.layout))

    def test_only_confirmed_crossing_is_usable(self):
        self.assertEqual(plan(self.project, self.job)['distance_m'], 3)
        result = plan(self.project, self.job, self.handoff)
        self.assertEqual(result['distance_m'], 7)
        self.assertEqual(result['crossings_used'], ['south'])
        route = result['route']
        crossings = [(a, b) for a, b in zip(route, route[1:]) if (a['col'] < 2) != (b['col'] < 2)]
        self.assertEqual(crossings, [({'col': 1, 'row': 2}, {'col': 2, 'row': 2})])
        self.handoff['links'][1]['status'] = 'pending'
        # A fully walkable but unassigned fourth row cannot bypass the seam.
        self.assertEqual(plan(self.project, self.job, self.handoff)['reason'], 'NO_CONFIRMED_CROSSING')

    def test_confirmed_link_with_blocked_end_is_invalid(self):
        self.layout['cells'][10]['terrain_id'] = 'T_WALL'
        with self.assertRaisesRegex(ValueError, '与当前保存画板不匹配'):
            plan(self.project, self.job, self.handoff)
        self.bind_layout()
        with self.assertRaisesRegex(ValueError, '端点不可通行'):
            plan(self.project, self.job, self.handoff)

    def test_handoff_must_fit_board(self):
        self.handoff['regions'][1]['columns'] = 3
        with self.assertRaisesRegex(ValueError, '超出画板'):
            plan(self.project, self.job, self.handoff)
