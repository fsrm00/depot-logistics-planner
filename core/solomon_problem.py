"""Compile self-contained saved drawing scenes; no source text or case file reads."""
from copy import deepcopy
import math

from core.benchmark_scene import canonical, digest, scene_reference, semantic_input, validate_scene_layout
from core.business_model import layout_reference
from core.storage_codec import load_project

VERSION = '0.1.0'


class BenchmarkError(ValueError):
    pass


def ensure(condition, message):
    if not condition:
        raise BenchmarkError(message)


def fields(value, required, optional=()):
    ensure(isinstance(value, dict), 'Expected JSON object')
    ensure(set(required) <= value.keys() <= set(required) | set(optional), 'Missing or unsupported fields')


def compile_problem(project):
    try:
        load_project(canonical(project))
        layout = project['layout']
        ensure(layout.get('extensions', {}).get('routing_profile', {}).get('mode') != 'grid_vrptw', 'Grid routing profile selected; use /api/grid/compile, not the Euclidean benchmark compiler')
        scene = validate_scene_layout(layout, complete=True)
        semantic = semantic_input(layout)
        nodes = semantic['nodes']
        node_ids = [node['id'] for node in nodes]
        coordinates = [node['coordinates'] for node in nodes]
        distances = [[math.hypot(first['x'] - second['x'], first['y'] - second['y']) for second in coordinates] for first in coordinates]
        profile = dict(single_depot=True, homogeneous_fleet=True, split_demands=False,
                       customers_served_exactly_once=True, waiting_allowed=True,
                       time_window_event='service_start', service_time_included=True,
                       route_start_and_end=node_ids[0], depot_return_deadline=nodes[0]['due_time'],
                       objective_order=['min_used_vehicles', 'min_total_euclidean_distance'])
        reference = scene_reference(project)
        problem = dict(version=VERSION, mode='solomon_vrptw', instance_id=scene['instance_id'],
                       scene_payload=deepcopy(project), scene_hash=reference['scene_hash'], scene_ref=reference,
                       geometry_source='layout.annotations[].anchor -> layout.extensions.solomon_scene.mapping inverse',
                       attributes_source='layout.extensions.solomon_scene.nodes/fleet/units',
                       benchmark_variant='matches_import_baseline' if digest(semantic) == scene['import_baseline_hash'] else 'edited_scene',
                       source_sha256=scene['provenance']['source_sha256'], layout_ref=layout_reference(project),
                       node_ids=node_ids, coordinates=coordinates,
                       demands=[node['demand'] for node in nodes], windows=[[node['ready_time'], node['due_time']] for node in nodes],
                       service=[node['service_time'] for node in nodes],
                       fleet=dict(vehicle_ids=[f'C101:V{index + 1:03d}' for index in range(scene['fleet']['vehicle_count'])],
                                  capacity=scene['fleet']['capacity'], homogeneous=True),
                       units=deepcopy(scene['units']), display_mapping=deepcopy(scene['mapping']),
                       matrices=dict(node_ids=node_ids, dtype='float64', metric='euclidean_scene_coordinates',
                                     distance_unit=scene['units']['distance'], travel_time_unit=scene['units']['time'],
                                     travel_time_per_distance=1.0, rounding='none_per_arc', distance=distances, travel_time=deepcopy(distances)),
                       hard_constraints=profile, objectives=profile['objective_order'])
        problem['input_hash'] = digest(problem)
        problem['problem_id'] = 'scene-' + problem['input_hash'][:24]
        return problem
    except BenchmarkError:
        raise
    except Exception as error:
        raise BenchmarkError('Invalid drawing scene: ' + str(error)) from error


def validate_problem(problem):
    try:
        ensure(isinstance(problem, dict) and 'scene_payload' in problem, 'Snapshot needs a self-contained drawing scene')
        expected = compile_problem(problem['scene_payload'])
        ensure(canonical(problem) == canonical(expected), 'ProblemSnapshot differs from its drawing scene/hash')
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError) as error:
        raise BenchmarkError('Invalid ProblemSnapshot: ' + str(error)) from error
    return problem
