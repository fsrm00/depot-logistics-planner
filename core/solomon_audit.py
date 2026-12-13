"""Engine-independent float64 audit using original coordinates, never integer arcs."""
from collections import Counter
import math

TOLERANCE = 1e-7


def audit(problem, routes):
    violations = []
    node_ids = problem['node_ids']
    index_by_id = {node_id: index for index, node_id in enumerate(node_ids)}
    depot = node_ids[0]
    fleet = problem['fleet']
    seen = []
    vehicle_ids = []
    normalized = []
    total_distance = 0.0
    if not isinstance(routes, list):
        return dict(valid=False, violations=['routes must be an array'], tolerance=TOLERANCE), [], None
    for route_number, route in enumerate(routes):
        try:
            vehicle_id = route['vehicle_id']
            ordered = route['node_ids']
            if vehicle_id not in fleet['vehicle_ids'] or vehicle_id in vehicle_ids:
                raise ValueError('unknown or repeated vehicle')
            vehicle_ids.append(vehicle_id)
            if not isinstance(ordered, list) or len(ordered) < 3 or ordered[0] != depot or ordered[-1] != depot:
                raise ValueError('route must start/end at depot and serve customers')
            if any(node_id not in index_by_id or node_id == depot for node_id in ordered[1:-1]):
                raise ValueError('unknown node or internal depot')
            customers = [index_by_id[node_id] for node_id in ordered[1:-1]]
            seen.extend(ordered[1:-1])
            load = math.fsum(problem['demands'][index] for index in customers)
            if load > fleet['capacity'] + TOLERANCE:
                violations.append(f'route {route_number}: capacity exceeded')
            initial_load = load
            clock = float(problem['windows'][0][0])
            previous = 0
            distance = 0.0
            stops = []
            for position, node_id in enumerate(ordered):
                index = index_by_id[node_id]
                first = problem['coordinates'][previous]
                second = problem['coordinates'][index]
                travel = math.hypot(float(first['x']) - float(second['x']), float(first['y']) - float(second['y'])) if position else 0.0
                distance += travel
                arrival = clock + travel
                ready, due = problem['windows'][index]
                start = max(arrival, float(ready))
                if start > due + TOLERANCE:
                    violations.append(f'route {route_number}, {node_id}: service-start window violated')
                if index:
                    load -= problem['demands'][index]
                departure = start + float(problem['service'][index])
                stops.append(dict(node_id=node_id, arrival=arrival, service_start=start, departure=departure,
                                  wait=start - arrival, load=load))
                clock, previous = departure, index
            normalized.append(dict(vehicle_id=vehicle_id, node_ids=ordered, initial_load=initial_load,
                                   distance=distance, stops=stops))
            total_distance += distance
        except (KeyError, TypeError, ValueError, IndexError) as error:
            violations.append(f'route {route_number}: {error}')
    counts = Counter(seen)
    missing = [node_id for node_id in node_ids[1:] if counts[node_id] == 0]
    repeated = [node_id for node_id, count in counts.items() if count != 1]
    if missing:
        violations.append('unserved: ' + ','.join(missing))
    if repeated:
        violations.append('customers not visited exactly once: ' + ','.join(repeated))
    if len(routes) > len(fleet['vehicle_ids']):
        violations.append('fleet count exceeded')
    validation = dict(valid=not violations, violations=violations, tolerance=TOLERANCE,
                      method='original-coordinate float64 earliest-service recomputation',
                      load_semantics='remaining delivery load after service; depot starts with route demand')
    objective = dict(used_vehicles=len(normalized), distance=total_distance,
                     distance_unit=problem['units']['distance'])
    return validation, normalized, objective


def equivalent(first, second):
    if isinstance(second, bool):
        return type(first) is bool and first == second
    if isinstance(second, (float, int)):
        try:
            return type(first) in (float, int) and math.isfinite(first) and abs(first - second) <= TOLERANCE
        except OverflowError:
            return False
    if isinstance(second, dict):
        return isinstance(first, dict) and first.keys() == second.keys() and all(equivalent(first[key], value) for key, value in second.items())
    if isinstance(second, list):
        return isinstance(first, list) and len(first) == len(second) and all(equivalent(value, expected) for value, expected in zip(first, second))
    return first == second



def validate_solomon_result(problem, result):
    if not isinstance(result, dict):
        return dict(valid=False, violations=['Result must be an object'], tolerance=TOLERANCE)
    validation, routes, objective = audit(problem, result.get('routes'))
    violations = validation['violations']
    if set(result) != {'version', 'run_id', 'problem_id', 'input_hash', 'mode', 'scene_hash', 'geometry_source', 'attributes_source', 'status', 'engine', 'elapsed_s', 'objective', 'routes', 'unserved', 'independent_validation', 'warnings'}:
        violations.append('unsupported or missing result fields')
    if result.get('version') != problem['version'] or result.get('problem_id') != problem['problem_id'] or result.get('input_hash') != problem['input_hash']:
        violations.append('result input/version identity mismatch')
    if any(result.get(key) != problem.get(key) for key in ('scene_hash', 'geometry_source', 'attributes_source')):
        violations.append('result scene/geometry/attributes identity mismatch')
    if result.get('status') != 'FEASIBLE':
        violations.append('result does not claim an independently auditable feasible solution')
    if result.get('unserved') != []:
        violations.append('unserved must be empty')
    if not equivalent(result.get('objective'), objective) or not equivalent(result.get('routes'), routes):
        violations.append('reported objective/timeline/load differs from independent recomputation')
    recorded = result.get('independent_validation')
    if not isinstance(recorded, dict) or recorded.get('valid') is not True or recorded.get('violations') != [] or recorded.get('tolerance') != TOLERANCE:
        violations.append('invalid recorded validation claim')
    validation['valid'] = not violations
    return validation
