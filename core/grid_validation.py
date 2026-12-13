"""Independent saved-grid path, step, capacity, coverage and float-time audit."""
from collections import Counter, deque
from copy import deepcopy
import math

from core.solomon_audit import TOLERANCE, equivalent


def audit(problem, routes):
    violations, normalized, seen, vehicles = [], [], [], []
    total_distance = 0
    try:
        layout = problem['scene_payload']['layout']
        kinds = {terrain['id']: terrain['kind'] for terrain in layout['terrain_types']}
        walkable = {(cell['col'], cell['row']) for cell in layout['cells'] if kinds[cell['terrain_id']] in ('ground', 'aisle')}
        geometry = {node['id']: (node['anchor']['col'], node['anchor']['row']) for node in layout['annotations']}
        ids = problem['node_ids']
        indices = {node_id: index for index, node_id in enumerate(ids)}
        factor = layout['extensions']['routing_profile'].get('travel_time_per_step', 1)
        trees = {}

        def path_between(first, second):
            start, end = geometry[first], geometry[second]
            if start not in trees:
                parents, distances, todo = {start: None}, {start: 0}, deque([start])
                while todo:
                    col, row = todo.popleft()
                    for target in ((col+1,row),(col,row+1),(col-1,row),(col,row-1)):
                        if target in walkable and target not in parents:
                            parents[target] = (col, row)
                            distances[target] = distances[(col, row)] + 1
                            todo.append(target)
                trees[start] = parents, distances
            parents, distances = trees[start]
            if end not in distances:
                raise ValueError('unreachable saved-grid nodes')
            path, target = [], end
            while target is not None:
                path.append(dict(col=target[0], row=target[1]))
                target = parents[target]
            return path[::-1], distances[end]

        if not isinstance(routes, list):
            raise ValueError('routes must be an array')
        for route_number, route in enumerate(routes):
            try:
                vehicle, ordered = route['vehicle_id'], route['node_ids']
                if vehicle not in problem['fleet']['vehicle_ids'] or vehicle in vehicles:
                    raise ValueError('unknown/repeated vehicle')
                vehicles.append(vehicle)
                if not isinstance(ordered, list) or len(ordered) < 3 or ordered[0] != ids[0] or ordered[-1] != ids[0]:
                    raise ValueError('route must start/end at depot')
                if any(node not in indices or node == ids[0] for node in ordered[1:-1]):
                    raise ValueError('unknown node/internal depot')
                seen.extend(ordered[1:-1])
                load = math.fsum(problem['demands'][indices[node]] for node in ordered[1:-1])
                if load > problem['fleet']['capacity'] + TOLERANCE:
                    violations.append(f'route {route_number}: capacity exceeded')
                initial_load = load
                clock = float(problem['windows'][0][0])
                stops, legs, distance = [], [], 0
                supplied = route.get('legs')
                if supplied is not None and (not isinstance(supplied, list) or len(supplied) != len(ordered)-1):
                    raise ValueError('incorrect leg count')
                for visit, node in enumerate(ordered):
                    index = indices[node]
                    travel = 0
                    if visit:
                        previous = ordered[visit-1]
                        path, steps = path_between(previous, node)
                        if supplied is not None:
                            leg = supplied[visit-1]
                            path = leg['cells']
                            if not isinstance(path, list) or not path:
                                raise ValueError('empty leg path')
                            for cell in path:
                                if not isinstance(cell, dict) or set(cell) != {'col','row'} or any(type(cell[axis]) is not int for axis in ('col','row')):
                                    raise ValueError('invalid path cell')
                                if (cell['col'], cell['row']) not in walkable:
                                    raise ValueError('path crosses wall/obstacle/outside')
                            pairs = [(cell['col'], cell['row']) for cell in path]
                            if pairs[0] != geometry[previous] or pairs[-1] != geometry[node]:
                                raise ValueError('path endpoints mismatch')
                            if any(abs(first[0]-second[0])+abs(first[1]-second[1]) != 1 for first,second in zip(pairs,pairs[1:])):
                                raise ValueError('path is not four-neighbour adjacent')
                            if len(path)-1 != steps:
                                raise ValueError('path length differs from independently computed BFS minimum')
                        travel = steps * factor
                        legs.append(dict(from_node_id=previous, to_node_id=node, grid_hash=problem['routing']['grid_hash'],
                                         cells=deepcopy(path), steps=steps, travel_time=travel))
                        distance += steps
                    arrival = clock + travel
                    ready, due = problem['windows'][index]
                    service_start = max(arrival, float(ready))
                    if service_start > due + TOLERANCE:
                        violations.append(f'route {route_number}, {node}: service-start window violated')
                    if index:
                        load -= problem['demands'][index]
                    departure = service_start + problem['service'][index]
                    stops.append(dict(node_id=node, arrival=arrival, service_start=service_start, departure=departure,
                                      wait=service_start-arrival, load=load))
                    clock = departure
                normalized.append(dict(vehicle_id=vehicle, node_ids=deepcopy(ordered), initial_load=initial_load,
                                       distance=distance, stops=stops, legs=legs))
                total_distance += distance
            except (KeyError, TypeError, ValueError, IndexError, OverflowError) as error:
                violations.append(f'route {route_number}: {error}')
        counts = Counter(seen)
        missing = [node for node in ids[1:] if counts[node] == 0]
        repeated = [node for node, count in counts.items() if count != 1]
        if missing:
            violations.append('unserved: ' + ','.join(missing))
        if repeated:
            violations.append('customers not visited exactly once: ' + ','.join(repeated))
        if len(vehicles) > len(problem['fleet']['vehicle_ids']):
            violations.append('fleet count exceeded')
    except (KeyError, TypeError, ValueError, IndexError, OverflowError) as error:
        violations.append('invalid audit input: ' + str(error))
    validation = dict(valid=not violations, violations=violations, tolerance=TOLERANCE,
                      method='independent saved-layout four-neighbour BFS, supplied-cell path audit and float64 earliest-service recomputation',
                      load_semantics='remaining delivery load after service; depot starts with route demand')
    objective = dict(used_vehicles=len(normalized), distance=total_distance, distance_unit='grid_step')
    return validation, normalized, objective


def validate_result(problem, result):
    from core.grid_routing import validate_problem
    from core.benchmark_scene import canonical
    try:
        validate_problem(problem)
        canonical(result)
        if not isinstance(result, dict):
            raise ValueError('Result must be an object')
        validation, normalized, objective = audit(problem, result.get('routes'))
        violations = validation['violations']
        required = {'version','run_id','problem_id','input_hash','mode','scene_hash','geometry_source','attributes_source','status',
                    'engine','elapsed_s','objective','routes','unserved','independent_validation','warnings'}
        if set(result) != required:
            violations.append('missing/unsupported result fields')
        if any(result.get(key) != problem[key] for key in ('version','problem_id','input_hash','mode','scene_hash','geometry_source','attributes_source')):
            violations.append('result identity mismatch')
        if result.get('status') != 'FEASIBLE' or result.get('unserved') != []:
            violations.append('not a complete FEASIBLE result')
        if not equivalent(result.get('routes'), normalized) or not equivalent(result.get('objective'), objective):
            violations.append('reported path/objective/time/load differs from independent recomputation')
        recorded = result.get('independent_validation')
        if not isinstance(recorded, dict) or recorded.get('valid') is not True or recorded.get('violations') != [] or recorded.get('tolerance') != TOLERANCE:
            violations.append('invalid recorded validation claim')
        validation['valid'] = not violations
        return validation
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError) as error:
        return dict(valid=False, violations=['invalid saved-grid snapshot/result: ' + str(error)], tolerance=TOLERANCE)
