"""Immutable read-only projections and queries over saved r3 plan JSON."""
from copy import deepcopy
import hashlib
import json
import math
import re

from core.benchmark_scene import UNITS, coordinates, scene_reference, validate_scene_layout
from core.business_model import layout_reference
from core.domain_model import LayoutError
from core.vrptw_validation import audit, equivalent
from core.storage_codec import load_project

VERSION = '0.1.0'
SAFE_ID = re.compile(r'[A-Za-z0-9:._-]{1,160}\Z')
SNAPSHOT_KEYS = {'version', 'mode', 'instance_id', 'scene_payload', 'scene_hash', 'scene_ref', 'geometry_source',
                 'attributes_source', 'benchmark_variant', 'source_sha256', 'layout_ref', 'node_ids', 'coordinates',
                 'demands', 'windows', 'service', 'fleet', 'units', 'display_mapping', 'matrices', 'hard_constraints',
                 'objectives', 'input_hash', 'problem_id'}
RESULT_KEYS = {'version', 'run_id', 'problem_id', 'input_hash', 'mode', 'scene_hash', 'geometry_source', 'attributes_source',
               'status', 'engine', 'elapsed_s', 'objective', 'routes', 'unserved', 'independent_validation', 'warnings'}


class ProjectionError(ValueError):
    def __init__(self, message, code='INVALID_PROJECTION_INPUT', path='', status=400):
        super().__init__(message)
        self.issue = dict(code=code, message=message, path=path)
        self.status = status


def require(condition, message, code='INVALID_PROJECTION_INPUT', path='', status=400):
    if not condition:
        raise ProjectionError(message, code, path, status)


def finite(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def json_value(value, depth=0):
    require(depth <= 80, 'JSON nesting limit exceeded')
    if isinstance(value, dict):
        require(all(isinstance(key, str) for key in value), 'JSON keys must be strings')
        for item in value.values():
            json_value(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            json_value(item, depth + 1)
    else:
        require(value is None or isinstance(value, (str, bool)) or finite(value), 'Non-finite or non-JSON value')


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()


def identifier(prefix, *parts):
    return prefix + '.' + digest(parts)


def fields(value, required, optional=()):
    require(isinstance(value, dict) and set(required) <= value.keys() <= set(required) | set(optional), 'Missing or unsupported request fields')


def reference(document, pointer):
    return dict(document=document, pointer=pointer)


def checked_snapshot(snapshot):
    fields(snapshot, SNAPSHOT_KEYS, ('data_kind',))
    require(snapshot['version'] == VERSION and snapshot['mode'] == 'solomon_vrptw', 'Unsupported Snapshot version/mode', 'UNSUPPORTED_VERSION')
    core = {key: value for key, value in snapshot.items() if key not in ('input_hash', 'problem_id')}
    require(digest(core) == snapshot['input_hash'], 'Snapshot input_hash mismatch', 'IDENTITY_MISMATCH', 'snapshot.input_hash')
    require(snapshot['units'] == UNITS, 'Only the declared abstract Solomon units are supported', 'UNIT_MISMATCH', 'snapshot.units')
    project = snapshot['scene_payload']
    load_project(canonical(project))
    scene = validate_scene_layout(project['layout'])
    require(snapshot['scene_ref'] == scene_reference(project) and snapshot['scene_hash'] == snapshot['scene_ref']['scene_hash'] and
            snapshot['layout_ref'] == layout_reference(project), 'Snapshot scene reference mismatch', 'IDENTITY_MISMATCH', 'snapshot.scene_hash')
    nodes = sorted(scene['nodes'], key=lambda node: node['source_node_id'])
    ids = snapshot['node_ids']
    require(1 < len(ids) <= 101 and len(ids) == len(set(ids)) and all(isinstance(value, str) and SAFE_ID.fullmatch(value) for value in ids), 'Invalid or duplicate node IDs')
    require(ids == [node['id'] for node in nodes] and nodes[0]['role'] == 'depot', 'Snapshot nodes differ from scene')
    geometry = {item['id']: item for item in project['layout']['annotations']}
    expected_coordinates = [coordinates(geometry[node_id]['anchor'], scene['mapping']) for node_id in ids]
    require(equivalent(snapshot['coordinates'], expected_coordinates) and snapshot['demands'] == [node['demand'] for node in nodes] and
            snapshot['windows'] == [[node['ready_time'], node['due_time']] for node in nodes] and snapshot['service'] == [node['service_time'] for node in nodes], 'Snapshot attributes/geometry differ from saved scene')
    require(snapshot['display_mapping'] == scene['mapping'] and snapshot['units'] == scene['units'], 'Scene mapping/units mismatch')
    require(snapshot['source_sha256'] == scene['provenance']['source_sha256'], 'Source provenance mismatch')
    fleet = snapshot['fleet']
    require(fleet == dict(vehicle_ids=[f'C101:V{index + 1:03d}' for index in range(scene['fleet']['vehicle_count'])],
                          capacity=scene['fleet']['capacity'], homogeneous=True), 'Fleet differs from scene')
    matrices = snapshot['matrices']
    require(matrices['node_ids'] == ids and matrices['dtype'] == 'float64' and matrices['rounding'] == 'none_per_arc' and
            matrices['travel_time_per_distance'] == 1.0 and matrices['metric'] == 'euclidean_scene_coordinates', 'Unsupported matrix model')
    expected = [[math.hypot(first['x'] - second['x'], first['y'] - second['y']) for second in expected_coordinates] for first in expected_coordinates]
    require(equivalent(matrices['distance'], expected) and equivalent(matrices['travel_time'], expected), 'Matrix differs from saved scene coordinates')
    profile = dict(single_depot=True, homogeneous_fleet=True, split_demands=False, customers_served_exactly_once=True,
                   waiting_allowed=True, time_window_event='service_start', service_time_included=True,
                   route_start_and_end=ids[0], depot_return_deadline=snapshot['windows'][0][1],
                   objective_order=['min_used_vehicles','min_total_euclidean_distance'])
    require(snapshot['hard_constraints'] == profile and snapshot['objectives'] == profile['objective_order'], 'Unsupported schedule constraints/objectives')


def build_projection(snapshot, result):
    """Validate source consistency and derive a copy; never solve or modify sources."""
    try:
        json_value(snapshot)
        json_value(result)
        snapshot, result = deepcopy(snapshot), deepcopy(result)
        checked_snapshot(snapshot)
        fields(result, RESULT_KEYS)
        for key in ('version', 'problem_id', 'input_hash', 'scene_hash', 'mode', 'geometry_source', 'attributes_source'):
            require(result[key] == snapshot[key], 'Result ' + key + ' does not match Snapshot', 'IDENTITY_MISMATCH', 'result.' + key)
        require(isinstance(result['run_id'], str) and SAFE_ID.fullmatch(result['run_id']), 'Invalid run_id')
        require(result['status'] in ('FEASIBLE', 'NO_SOLUTION_FOUND'), 'Unsupported result status')
        require(finite(result['elapsed_s']) and result['elapsed_s'] >= 0 and isinstance(result['engine'], dict), 'Invalid solver metadata')
        require(isinstance(result['routes'], list) and isinstance(result['unserved'], list) and isinstance(result['independent_validation'], dict), 'Invalid result collections')
        if result['status'] == 'FEASIBLE':
            verified, normalized, objective = audit(snapshot, result['routes'])
            require(verified['valid'] and equivalent(normalized, result['routes']) and equivalent(objective, result['objective']) and not result['unserved'],
                    'Saved route/timeline/load/objective is inconsistent; adapter will not repair it')
        else:
            require(not result['routes'] and result['objective'] is None, 'NO_SOLUTION_FOUND must not contain fabricated routes')
        identity = dict(run_id=result['run_id'], problem_id=result['problem_id'], input_hash=result['input_hash'], scene_hash=result['scene_hash'],
                        source_snapshot_hash=digest(snapshot), source_result_hash=digest(result), hash_format='canonical-json-v1')
        schedule_id = identifier('schedule', VERSION, identity, 'derived_earliest')
        identity.update(schedule_id=schedule_id, projection_id=identifier('proj', VERSION, schedule_id))
        recorded = result['independent_validation']
        require(type(recorded.get('valid')) is bool and isinstance(recorded.get('violations'), list), 'Invalid recorded validation')
        renderable = result['status'] == 'FEASIBLE' and recorded['valid'] and not recorded['violations']
        search = result['engine'].get('search', {})
        require(isinstance(search, dict), 'engine.search must be an object')
        termination = search.get('termination_reason', '')
        require(isinstance(termination, str), 'termination_reason must be text')
        truncated = any(value in termination.lower() for value in ('cutoff', 'timeout', 'timed_out'))
        projection = dict(version=VERSION, identity=identity, units=deepcopy(snapshot['units']),
                          plan_clock=dict(kind='abstract', unit=snapshot['units']['time'], origin='C101:T0', calendar_anchor=None, timezone=None),
                          schedule_basis='derived_earliest', motion_model='euclidean_illustrative', travel_time_model='euclidean_abstract',
                          data_kind=snapshot.get('data_kind', 'r3_saved_plan'), status=result['status'], renderable=bool(renderable), search_truncated=truncated,
                          validation=dict(recorded=deepcopy(recorded), adapter_consistency=dict(valid=True, violations=[]), scope='saved abstract r3 route consistency; not physical execution'),
                          routes=[], stops=[], legs=[], events=[], tasks=[], nodes=[], resources=[], unserved=[],
                          sources=dict(snapshot=snapshot, result=result),
                          search_metadata=dict(engine=deepcopy(result['engine']), api_elapsed_s=result['elapsed_s'], trace_available=False,
                                               recorded_at_utc=None, solver_started_at_utc=None, solver_finished_at_utc=None,
                                               clock_note='Attempt elapsed and API elapsed have different origins; no iteration trace is synthesized'))
        node_index = {node_id: index for index, node_id in enumerate(snapshot['node_ids'])}
        annotations = {node['id']: node for node in snapshot['scene_payload']['layout']['annotations']}
        for node_id, index in node_index.items():
            annotation = annotations[node_id]
            projection['nodes'].append(dict(id=node_id, text=annotation['text'], coordinates=deepcopy(snapshot['coordinates'][index]),
                                           anchor=deepcopy(annotation['anchor']), demand=snapshot['demands'][index], window=snapshot['windows'][index],
                                           service=snapshot['service'][index], visit_ids=[],
                                           source_refs=[reference('snapshot', f'/coordinates/{index}'), reference('snapshot', f'/demands/{index}')]))
        for route_index, route in enumerate(result['routes']):
            vehicle_id = route['vehicle_id']
            route_id = identifier('route', result['run_id'], vehicle_id)
            stops = route['stops']
            projected_route = dict(id=route_id, vehicle_id=vehicle_id, stop_ids=[], leg_ids=[], initial_load=route['initial_load'], distance=route['distance'],
                                   start_t=stops[0]['arrival'], end_t=stops[-1]['departure'], source_refs=[reference('result', f'/routes/{route_index}')])
            projection['routes'].append(projected_route)
            sequence = 0

            def event(kind, temporal_kind, start, end, stop_id=None, leg_id=None, task_id=None, node_id=None, source_refs=None):
                nonlocal sequence
                event_id = identifier('event', schedule_id, vehicle_id, sequence, kind)
                projection['events'].append(dict(id=event_id, event_id=event_id, kind=kind, temporal_kind=temporal_kind,
                                                 resource_id=vehicle_id, route_id=route_id, stop_id=stop_id, leg_id=leg_id, task_id=task_id,
                                                 node_id=node_id, t_start=start, t_end=end, duration=end-start, causal_seq=sequence,
                                                 source_refs=source_refs or []))
                sequence += 1

            for visit_index, stop in enumerate(stops):
                stop_id = identifier('stop', result['run_id'], vehicle_id, visit_index)
                node_id = stop['node_id']
                task_id = identifier('task', snapshot['scene_ref']['project_id'], vehicle_id, visit_index, node_id) if node_id != snapshot['node_ids'][0] else None
                refs = [reference('result', f'/routes/{route_index}/stops/{visit_index}')]
                before_load = stops[visit_index - 1]['load'] if visit_index else route['initial_load']
                projected_stop = dict(id=stop_id, route_id=route_id, vehicle_id=vehicle_id, visit_index=visit_index, node_id=node_id, task_id=task_id,
                                      arrival=stop['arrival'], service_start=stop['service_start'], departure=stop['departure'], wait=stop['wait'],
                                      load_before=before_load, load_after=stop['load'],
                                      travel_from_prev=stop['arrival']-stops[visit_index-1]['departure'] if visit_index else None,
                                      travel_from_prev_reason=None if visit_index else 'initial_stop_no_incoming_leg',
                                      window=deepcopy(snapshot['windows'][node_index[node_id]]), source_refs=refs)
                if visit_index:
                    previous = projection['stops'][-1]
                    leg_id = identifier('leg', result['run_id'], vehicle_id, visit_index-1)
                    leg = dict(id=leg_id, route_id=route_id, vehicle_id=vehicle_id, leg_index=visit_index-1,
                               from_stop_id=previous['id'], to_stop_id=stop_id, from_node_id=previous['node_id'], to_node_id=node_id,
                               task_id=task_id, t_start=previous['departure'], t_end=stop['arrival'], duration=projected_stop['travel_from_prev'],
                               distance=snapshot['matrices']['distance'][node_index[previous['node_id']]][node_index[node_id]],
                               load=before_load, source_refs=[reference('result', f'/routes/{route_index}/stops/{visit_index-1}/departure'), *refs])
                    projection['legs'].append(leg)
                    projected_route['leg_ids'].append(leg_id)
                    event('travel', 'interval' if leg['duration'] > 0 else 'instant', leg['t_start'], leg['t_end'], leg_id=leg_id, task_id=task_id, source_refs=leg['source_refs'])
                projection['stops'].append(projected_stop)
                projected_route['stop_ids'].append(stop_id)
                projection['nodes'][node_index[node_id]]['visit_ids'].append(stop_id)
                if task_id:
                    projection['tasks'].append(dict(id=task_id, kind='derived_customer_visit', label='派生客户访问', node_id=node_id,
                                                   stop_id=stop_id, vehicle_id=vehicle_id, original_task_id=None,
                                                   source='derived_from_customer_visit', source_refs=refs))
                event('arrival', 'instant', stop['arrival'], stop['arrival'], stop_id=stop_id, task_id=task_id, node_id=node_id, source_refs=refs)
                event('wait', 'interval' if stop['wait'] > 0 else 'instant', stop['arrival'], stop['service_start'], stop_id=stop_id, task_id=task_id, node_id=node_id, source_refs=refs)
                event('service_start', 'instant', stop['service_start'], stop['service_start'], stop_id=stop_id, task_id=task_id, node_id=node_id, source_refs=refs)
                event('service', 'interval' if stop['departure'] > stop['service_start'] else 'instant', stop['service_start'], stop['departure'], stop_id=stop_id, task_id=task_id, node_id=node_id, source_refs=refs)
                event('service_end', 'instant', stop['departure'], stop['departure'], stop_id=stop_id, task_id=task_id, node_id=node_id, source_refs=refs)
                event('departure', 'instant', stop['departure'], stop['departure'], stop_id=stop_id, task_id=task_id, node_id=node_id, source_refs=refs)
        projection['events'].sort(key=lambda item: (item['t_start'], item['resource_id'], item['causal_seq'], item['id']))
        for index, vehicle_id in enumerate(snapshot['fleet']['vehicle_ids']):
            projection['resources'].append(dict(id=vehicle_id, vehicle_id=vehicle_id, kind='model_vehicle_slot', physical_vehicle_id=None,
                                               route_ids=[route['id'] for route in projection['routes'] if route['vehicle_id'] == vehicle_id],
                                               source_refs=[reference('snapshot', f'/fleet/vehicle_ids/{index}')]))
        for node_id in result['unserved']:
            require(node_id in node_index, 'Unknown unserved node')
            projection['unserved'].append(dict(id=node_id, node_id=node_id, source_refs=[reference('result', '/unserved')]))
        routes = projection['routes']
        projection['summary'] = dict(used_vehicles=len(routes) if routes else None, distance=result['objective']['distance'] if result['objective'] else None,
                                     total_travel=sum(leg['duration'] for leg in projection['legs']) if routes else None,
                                     total_wait=sum(stop['wait'] for stop in projection['stops']) if routes else None,
                                     total_service=sum(stop['departure']-stop['service_start'] for stop in projection['stops']) if routes else None,
                                     completion_t=max(route['end_t'] for route in routes) if routes else None,
                                     plan_duration=max(route['end_t'] for route in routes)-min(route['start_t'] for route in routes) if routes else None,
                                     total_route_duration=sum(route['end_t']-route['start_t'] for route in routes) if routes else None,
                                     unserved_count=len(projection['unserved']))
        return deepcopy(projection)
    except ProjectionError:
        raise
    except (LayoutError, KeyError, TypeError, ValueError, IndexError, OverflowError, RecursionError) as error:
        raise ProjectionError('Invalid saved plan shape: ' + str(error)) from error


def _find(projection, collection, element_id):
    for item in projection[collection]:
        if item['id'] == element_id:
            return item
    raise ProjectionError('Unknown element', 'UNKNOWN_ELEMENT', collection, 404)


def state_at(projection, t, unit, spatial_mode='discrete'):
    require(finite(t), 't must be finite', 'INVALID_TIME', 't')
    require(unit == projection['plan_clock']['unit'], 'Query time unit mismatch', 'UNIT_MISMATCH', 'unit')
    require(spatial_mode in ('discrete', 'illustrative_linear'), 'Unsupported spatial_mode')
    start = min((route['start_t'] for route in projection['routes']), default=0)
    end = projection['summary']['completion_t']
    response = dict(identity=deepcopy(projection['identity']), plan_clock=deepcopy(projection['plan_clock']), t_requested=t,
                    t_draw=max(start, min(t, end)) if end is not None else None, before_plan=t < start,
                    after_plan=end is not None and t >= end, spatial_mode=spatial_mode, resources=[], instant_events=[],
                    warnings=['示意插值 / 非实测路径 / 非道路 / 未验证无碰撞'] if spatial_mode == 'illustrative_linear' else [])
    if not projection['renderable']:
        response['unavailable_reason'] = 'No validated renderable plan'
        return response
    response['instant_events'] = deepcopy([event for event in projection['events'] if event['temporal_kind'] == 'instant' and event['t_start'] == t])
    stops = {stop['id']: stop for stop in projection['stops']}
    legs = {leg['id']: leg for leg in projection['legs']}
    nodes = {node['id']: node for node in projection['nodes']}
    for resource in projection['resources']:
        item = dict(resource_id=resource['id'], vehicle_id=resource['vehicle_id'], phase='UNASSIGNED', route_id=None, stop_id=None, leg_id=None,
                    node_id=None, position=None, position_source='unknown',
                    load=dict(current=None, before_service=None, after_service=None, unit=projection['units']['demand'], unknown_reason='unassigned_model_slot'),
                    active_event_ids=[], instant_event_ids=[event['id'] for event in response['instant_events'] if event['resource_id'] == resource['id']])
        if resource['route_ids']:
            route = _find(projection, 'routes', resource['route_ids'][0])
            item['route_id'] = route['id']
            active = [event for event in projection['events'] if event['resource_id'] == resource['id'] and event['temporal_kind'] == 'interval' and event['t_start'] <= t < event['t_end']]
            require(len(active) <= 1, 'Overlapping resource intervals')
            if t < route['start_t']:
                item['phase'] = 'NOT_STARTED'
                stop = stops[route['stop_ids'][0]]
                item.update(stop_id=stop['id'], node_id=stop['node_id'], position=deepcopy(nodes[stop['node_id']]['coordinates']), position_source='planned_initial_stop')
                item['load']['unknown_reason'] = 'before_plan'
            elif t >= route['end_t']:
                stop = stops[route['stop_ids'][-1]]
                item.update(phase='COMPLETED', stop_id=stop['id'], node_id=stop['node_id'], position=deepcopy(nodes[stop['node_id']]['coordinates']), position_source='discrete_stop')
                item['load'].update(current=stop['load_after'], unknown_reason=None)
            elif active:
                event = active[0]
                item.update(phase=event['kind'].upper(), active_event_ids=[event['id']], stop_id=event['stop_id'], leg_id=event['leg_id'], node_id=event['node_id'])
                if event['kind'] == 'travel':
                    leg = legs[event['leg_id']]
                    item['load'].update(current=leg['load'], unknown_reason=None)
                    if spatial_mode == 'illustrative_linear':
                        first, second = nodes[leg['from_node_id']]['coordinates'], nodes[leg['to_node_id']]['coordinates']
                        alpha = (t-leg['t_start'])/leg['duration']
                        item.update(position={axis:first[axis]+alpha*(second[axis]-first[axis]) for axis in ('x','y')}, position_source='illustrative_interpolation')
                else:
                    stop = stops[event['stop_id']]
                    item.update(position=deepcopy(nodes[stop['node_id']]['coordinates']), position_source='discrete_stop')
                    item['load'].update(before_service=stop['load_before'], after_service=stop['load_after'],
                                        current=None if event['kind']=='service' else stop['load_before'],
                                        unknown_reason='service_internal_load_profile_not_modelled' if event['kind']=='service' else None)
            else:
                item['phase'] = 'UNKNOWN'
                item['load']['unknown_reason'] = 'unmodelled_schedule_gap'
        response['resources'].append(item)
    return deepcopy(response)


def inspect_element(projection, kind, element_id):
    collections = dict(route='routes', stop='stops', leg='legs', instant='events', task='tasks', node='nodes', resource='resources', unserved='unserved')
    require(isinstance(kind, str) and kind in collections, 'Unknown element kind')
    item = _find(projection, collections[kind], element_id)
    require(kind != 'instant' or item['temporal_kind'] == 'instant', 'Element is not an instant')
    values = []
    for ref in item.get('source_refs', []):
        value = projection['sources'][ref['document']]
        for part in ref['pointer'].lstrip('/').split('/'):
            part = part.replace('~1','/').replace('~0','~')
            value = value[int(part)] if isinstance(value, list) else value[part]
        values.append(dict(ref, value=deepcopy(value)))
    return deepcopy(dict(identity=projection['identity'], kind=kind, element=item, source_values=values))


def events_query(projection, resource_id=None, task_id=None, kinds=None, time_range=None, unit=None, offset=0, limit=1000):
    require(type(offset) is int and offset >= 0 and type(limit) is int and 1 <= limit <= 5000, 'Invalid pagination')
    require(unit is None or unit == projection['plan_clock']['unit'], 'Query time unit mismatch', 'UNIT_MISMATCH')
    if resource_id is not None:
        _find(projection,'resources',resource_id)
    if task_id is not None:
        _find(projection,'tasks',task_id)
    require(kinds is None or isinstance(kinds,list) and all(kind in ('travel','wait','service','arrival','service_start','service_end','departure') for kind in kinds), 'Invalid event kinds')
    if time_range is not None:
        require(isinstance(time_range,list) and len(time_range)==2 and all(finite(value) for value in time_range) and time_range[0] <= time_range[1], 'Invalid range', 'INVALID_TIME')
        require(unit == projection['plan_clock']['unit'], 'Query time unit mismatch', 'UNIT_MISMATCH')
    items = [event for event in projection['events'] if (resource_id is None or event['resource_id']==resource_id) and
             (task_id is None or event['task_id']==task_id) and (kinds is None or event['kind'] in kinds)]
    if time_range is not None:
        first,last = time_range
        items = [event for event in items if first <= event['t_start'] < last if event['temporal_kind']=='instant'] + [
            event for event in items if event['temporal_kind']=='interval' and first < last and event['t_start'] < last and event['t_end'] > first]
        items.sort(key=lambda event:(event['t_start'],event['resource_id'],event['causal_seq'],event['id']))
    return deepcopy(dict(identity=projection['identity'], total=len(items), offset=offset, items=items[offset:offset+limit]))


def compare_projections(left, right, comparison_kind):
    require(comparison_kind in ('algorithm','scenario'), 'Invalid comparison_kind')
    reasons,overlay_reasons = [],[]
    same_units = left['units'] == right['units']
    if not same_units: reasons.append('UNIT_MISMATCH')
    if not left['renderable'] or not right['renderable']: reasons.append('PLAN_NOT_RENDERABLE')
    conditions = dict(left=deepcopy(left['sources']['result']['engine']),right=deepcopy(right['sources']['result']['engine']))
    if comparison_kind=='algorithm':
        if left['identity']['input_hash'] != right['identity']['input_hash']: reasons.append('INPUT_HASH_MISMATCH')
        for field in ('schedule_basis','travel_time_model'):
            if left[field] != right[field]: reasons.append(field.upper()+'_MISMATCH')
        if left['sources']['snapshot']['hard_constraints'] != right['sources']['snapshot']['hard_constraints']: reasons.append('CONSTRAINT_MISMATCH')
        for field in ('time_limit_s','seed','scale'):
            old,new = conditions['left'].get('options',{}).get(field),conditions['right'].get('options',{}).get(field)
            if old is None or new is None: reasons.append(field.upper()+'_UNKNOWN')
            elif old != new: reasons.append(field.upper()+'_MISMATCH')
    if left['identity']['scene_hash'] != right['identity']['scene_hash']: overlay_reasons.append('SCENE_HASH_MISMATCH')
    if not same_units: overlay_reasons.append('UNIT_MISMATCH')
    if not left['renderable'] or not right['renderable']: overlay_reasons.append('PLAN_NOT_RENDERABLE')
    changes = []
    first,second = left['sources']['snapshot'],right['sources']['snapshot']
    first_nodes,second_nodes = {node['id']:node for node in left['nodes']},{node['id']:node for node in right['nodes']}
    for node_id in sorted(first_nodes.keys() | second_nodes.keys()):
        for field in ('coordinates','demand','window','service'):
            old,new = first_nodes.get(node_id,{}).get(field),second_nodes.get(node_id,{}).get(field)
            if old != new: changes.append(dict(node_id=node_id,field=field,left=old,right=new))
    for field in ('fleet','display_mapping','hard_constraints','objectives'):
        if first[field] != second[field]: changes.append(dict(field=field,left=deepcopy(first[field]),right=deepcopy(second[field])))
    deltas = {field:right['summary'][field]-left['summary'][field] if same_units and finite(left['summary'][field]) and finite(right['summary'][field]) else None
              for field in ('used_vehicles','distance','total_travel','total_wait','total_service','completion_t')}
    return deepcopy(dict(left_identity=left['identity'],right_identity=right['identity'],comparison_kind=comparison_kind,
                         comparable=not reasons,reasons=reasons,overlay_allowed=not overlay_reasons,overlay_reasons=overlay_reasons,
                         input_differences=changes,conditions=conditions,deltas=deltas))


class ProjectionStore:
    def __init__(self):
        self._projections = {}

    def dispatch(self, route, data):
        fields(data, ('version',), ('snapshot','result','projection_id','t','unit','spatial_mode','kind','id','resource_id','task_id','kinds','range','offset','limit',
                                  'left_projection_id','right_projection_id','comparison_kind'))
        require(data['version']==VERSION,'Unsupported projection version','UNSUPPORTED_VERSION')
        payload = {key:value for key,value in data.items() if key!='version'}
        if route=='load':
            fields(payload,('snapshot','result'))
            projection = build_projection(payload['snapshot'],payload['result'])
            key = projection['identity']['projection_id']
            require(key in self._projections or len(self._projections)<16,'Projection cache is full','CACHE_FULL',status=409)
            self._projections[key] = projection
            return deepcopy(projection)
        if route=='compare':
            fields(payload,('left_projection_id','right_projection_id','comparison_kind'))
            return compare_projections(self.get(payload['left_projection_id']),self.get(payload['right_projection_id']),payload['comparison_kind'])
        required,optional = {'projection':(('projection_id',),()),'state':(('projection_id','t','unit'),('spatial_mode',)),
                             'inspect':(('projection_id','kind','id'),()),'events':(('projection_id',),('resource_id','task_id','kinds','range','unit','offset','limit'))}.get(route,(None,None))
        require(required is not None,'Unknown visualization endpoint')
        fields(payload,required,optional)
        projection = self.get(payload['projection_id'])
        if route=='projection': return projection
        if route=='state': return state_at(projection,payload['t'],payload['unit'],payload.get('spatial_mode','discrete'))
        if route=='inspect': return inspect_element(projection,payload['kind'],payload['id'])
        return events_query(projection,payload.get('resource_id'),payload.get('task_id'),payload.get('kinds'),payload.get('range'),payload.get('unit'),payload.get('offset',0),payload.get('limit',1000))

    def get(self, key):
        require(isinstance(key,str) and key in self._projections,'Unknown projection','UNKNOWN_PROJECTION',status=404)
        return deepcopy(self._projections[key])
