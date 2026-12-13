"""Grid route tests; all inputs are explicitly C101-derived, never benchmark scores."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from grid_routing import GridError, check_full_paths, compile_problem, profile_checked, shortest_path, validate_problem
from tools.grid_fixtures import PAIR, board


class GridTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.editor, _ = board()
        cls.problem = compile_problem(cls.editor.project)

    def test_mode_units_pair_and_saved_grid_hash(self):
        problem = self.problem
        self.assertEqual(problem['mode'], 'grid_vrptw')
        self.assertEqual(problem['units']['distance'], 'grid_step')
        path = shortest_path(problem, *PAIR)
        self.assertEqual(path['steps'], 20)
        self.assertEqual(len(path['cells']), 21)
        self.assertEqual(path['travel_time'], 20)
        self.assertEqual(len(problem['node_ids']),101)

    def test_profile_validation_unknowns_and_nonfinite(self):
        for value in (float('nan'),float('inf'),0,-1,True,None,10**1000):
            with self.assertRaises(GridError):
                profile_checked(dict(version='0.1.0',mode='grid_vrptw',travel_time_per_step=value))
        self.assertEqual(profile_checked(dict(version='0.1.0',mode='grid_vrptw'))['travel_time_per_step'],1)
        with self.assertRaises(GridError): profile_checked(dict(version='0.1.0',mode='grid_vrptw',speed=2))

    def test_configure_history_lock_and_atomic_rejection(self):
        editor,_ = board()
        original = deepcopy(editor.project)
        command = dict(type='configure_routing_profile',base_revision=editor.layout['revision'],payload=dict(profile=dict(version='0.1.0',mode='grid_vrptw',travel_time_per_step=0.5)))
        self.assertFalse(editor.apply_command(command,locked=['annotations'])['applied'])
        self.assertEqual(original,editor.project)
        self.assertTrue(editor.apply_command(command)['applied'])
        self.assertEqual(editor.layout['extensions']['routing_profile']['travel_time_per_step'],0.5)
        editor.history()
        self.assertEqual(editor.layout['extensions']['routing_profile']['travel_time_per_step'],1)
        editor.history(True)
        self.assertEqual(editor.layout['extensions']['routing_profile']['travel_time_per_step'],0.5)
        command['base_revision'] -= 1
        self.assertEqual(editor.apply_command(command)['issues'][0]['code'],'REVISION_CONFLICT')

    def test_modified_matrix_refused(self):
        modified = deepcopy(self.problem)
        modified['matrices']['distance'][0][1] += 1
        with self.assertRaises(GridError): validate_problem(modified)

    def test_full_path_export_small_synthetic_and_default_compatibility(self):
        project = deepcopy(self.editor.project)
        project['name'] = 'SYNTHETIC coincident anchors; not a benchmark score'
        for annotation in project['layout']['annotations']:
            annotation['anchor'] = dict(col=43,row=38)
        full = compile_problem(project, include_paths=True)
        self.assertEqual(check_full_paths(full['paths'],101)['total_path_cells'],10201)
        self.assertEqual(full['paths'][0][1],[dict(col=43,row=38)])
        self.assertEqual(validate_problem(full), full)
        compact = compile_problem(self.editor.project)
        self.assertNotIn('paths', compact)
        self.assertEqual(compact['input_hash'], self.problem['input_hash'])

    def test_path_total_and_bytes_exact_limits(self):
        cell = dict(col=1,row=2)
        paths = [[[cell],[cell]],[[cell],[cell]]]
        size = check_full_paths(paths,2)
        with patch('grid_routing.MAX_TOTAL_PATH_CELLS',4), patch('grid_routing.MAX_PATH_JSON_BYTES',size['paths_json_bytes']):
            self.assertEqual(check_full_paths(paths,2),size)
        for dimension,constant,limit in [('total_path_cells','MAX_TOTAL_PATH_CELLS',3),('paths_json_bytes','MAX_PATH_JSON_BYTES',size['paths_json_bytes']-1)]:
            with self.subTest(dimension=dimension), patch('grid_routing.'+constant,limit), self.assertRaises(GridError) as caught:
                check_full_paths(paths,2)
            self.assertEqual(caught.exception.status,413)
            self.assertEqual(caught.exception.issue['details']['dimension'],dimension)

    def test_oversize_compile_rejects_before_cell_materialization(self):
        with patch('grid_routing.MAX_TOTAL_PATH_CELLS',1), patch('grid_routing.reconstruct',side_effect=AssertionError('must reject before allocating paths')), self.assertRaises(GridError) as caught:
            compile_problem(self.editor.project,include_paths=True)
        self.assertEqual(caught.exception.issue['code'],'PATH_LIMIT_EXCEEDED')
        self.assertEqual(caught.exception.status,413)
        problem = deepcopy(self.problem)
        problem['paths'] = [[[dict(col=1,row=2)] for _ in range(101)] for _ in range(101)]
        with patch('grid_routing.MAX_TOTAL_PATH_CELLS',1), patch('grid_routing.compile_problem',side_effect=AssertionError('oversize input must be checked first')), self.assertRaises(GridError):
            validate_problem(problem)

    def test_view_returns_pinned_copies_without_recompiling(self):
        from grid_api import GridWorkspace
        workspace = GridWorkspace()
        original = dict(version='0.1.0', snapshot=dict(scene_hash='synthetic-original',scene_payload=dict(name='旧方案')),
                        result=dict(run_id='synthetic-view',status='NO_SOLUTION_FOUND'),
                        solution_set=dict(candidates=[],exhaustive=False))
        workspace._run_views['synthetic-view'] = deepcopy(original)
        with patch('grid_api.compile_problem',side_effect=AssertionError('view must not compile')), patch.object(workspace,'run',side_effect=AssertionError('view must not solve')):
            returned = workspace.dispatch('view',dict(run_id='synthetic-view'),dict(name='现在画板'),None)
        returned['snapshot']['scene_payload']['name'] = '篡改'
        self.assertEqual(workspace.dispatch('view',dict(run_id='synthetic-view'),{},None),original)
        with self.assertRaises(GridError) as caught: workspace.dispatch('view',dict(run_id='missing'),{},None)
        self.assertEqual(caught.exception.status,404)
        self.assertEqual(workspace.dispatch('view',dict(version='0.1.0',run_id='synthetic-view'),{},None),original)
        with self.assertRaises(GridError) as caught: workspace.dispatch('view',dict(version='0.2.0',run_id='synthetic-view'),{},None)
        self.assertEqual(caught.exception.issue['code'],'UNSUPPORTED_VERSION')

    def test_run_identity_cannot_be_rebound(self):
        from grid_api import GridWorkspace
        workspace = GridWorkspace()
        problem = dict(version='0.1.0',mode='grid_vrptw',problem_id='synthetic',input_hash='synthetic-input',scene_hash='synthetic-scene')
        result = dict(problem,run_id='synthetic-pinned',status='NO_SOLUTION_FOUND',routes=[])
        workspace._remember_result(problem,result)
        expected = workspace.dispatch('view',dict(run_id=result['run_id']),{},None)
        workspace._remember_result(problem,result)
        changed = deepcopy(result);changed['warnings']=['synthetic changed data']
        with self.assertRaises(GridError) as caught: workspace._remember_result(problem,changed)
        self.assertEqual(caught.exception.issue['code'],'RUN_ID_CONFLICT')
        self.assertEqual(caught.exception.status,409)
        result['routes'].append('caller mutation')
        problem['scene_hash']='caller mutation'
        self.assertEqual(workspace.dispatch('view',dict(run_id='synthetic-pinned'),{},None),expected)

    def test_aisle_zones_and_explicit_time_factor(self):
        editor,_ = board()
        for kind,payload in [
            ('paint_terrain',dict(terrain_id='T_AISLE',cells=[dict(col=43,row=38)])),
            ('upsert_zone',dict(zone=dict(id='Z_GRID',name='不阻断分区',category='test',color='#123456'))),
            ('assign_zone',dict(zone_id='Z_GRID',cells=[dict(col=43,row=38)])),
            ('configure_routing_profile',dict(profile=dict(version='0.1.0',mode='grid_vrptw',travel_time_per_step=0.5))),
        ]:
            self.assertTrue(editor.apply_command(dict(type=kind,base_revision=editor.layout['revision'],payload=payload))['applied'])
        with patch('math.hypot',side_effect=AssertionError('grid must not use Euclidean arcs')):
            problem = compile_problem(editor.project)
            path = shortest_path(problem,*PAIR)
        self.assertEqual(path['steps'],20)
        self.assertEqual(path['travel_time'],10)
        self.assertEqual(problem['windows'],self.problem['windows'])
        self.assertEqual(problem['demands'],self.problem['demands'])

    def test_grid_path_audit_never_uses_hypot(self):
        from grid_validation import audit
        route = dict(vehicle_id=self.problem['fleet']['vehicle_ids'][0],node_ids=[PAIR[0],PAIR[1],PAIR[0]])
        with patch('math.hypot',side_effect=AssertionError('independent grid audit must not use hypot')):
            validation,normalized,_ = audit(self.problem,[route])
        self.assertFalse(validation['valid'])
        self.assertTrue(any('unserved:' in value for value in validation['violations']))
        self.assertEqual(normalized[0]['legs'][0]['steps'],20)
        self.assertEqual(normalized[0]['legs'][0]['cells'][0],dict(col=43,row=38))

    def test_wall_detour_cut_and_gap(self):
        blocked,_ = board('B')
        problem = compile_problem(blocked.project)
        self.assertGreater(shortest_path(problem,*PAIR)['steps'],shortest_path(self.problem,*PAIR)['steps'])
        self.assertNotEqual(problem['routing']['grid_hash'],self.problem['routing']['grid_hash'])
        closed,_ = board('C')
        with self.assertRaises(GridError) as caught: compile_problem(closed.project)
        self.assertEqual(caught.exception.issue['code'],'UNREACHABLE_NODES')
        receipt = closed.apply_command(dict(type='paint_terrain',base_revision=closed.layout['revision'],payload=dict(terrain_id='T_GROUND',cells=[dict(col=44,row=48)])))
        self.assertTrue(receipt['applied'])
        self.assertEqual(shortest_path(compile_problem(closed.project),*PAIR)['steps'],20)

    def test_missing_ground_and_blocked_access(self):
        for terrain,code in [('T_OUTSIDE','MISSING_GROUND'),('T_WALL','MISSING_GROUND')]:
            modified = deepcopy(self.editor.project)
            for cell in modified['layout']['cells']: cell['terrain_id']=terrain
            with self.assertRaises(GridError) as caught: compile_problem(modified)
            self.assertEqual(caught.exception.issue['code'],code)
        modified = deepcopy(self.editor.project)
        depot = next(node['anchor'] for node in modified['layout']['annotations'] if node['id']==PAIR[0])
        next(cell for cell in modified['layout']['cells'] if cell['col']==depot['col'] and cell['row']==depot['row'])['terrain_id']='T_OBSTACLE'
        with self.assertRaises(GridError) as caught: compile_problem(modified)
        self.assertEqual(caught.exception.issue['code'],'NODE_ACCESS_BLOCKED')
